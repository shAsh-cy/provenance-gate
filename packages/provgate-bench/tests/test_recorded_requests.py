"""Nothing the benchmark records holds a key, an authorization header or a ``key=`` parameter.

A planted key is sent to the local stub provider through the real client. The
record cache, results, ledger, errors and logs that leaves behind are searched
for the key and for the headers and URL parameter that would carry one, and so
are the recordings and traces committed to the repository.
"""

import json
import logging
import re
import subprocess
import traceback
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.llm.errors import LLMError
from provgate_agent.llm.openai_compat import OpenAICompatClient
from provgate_agent.llm.stub_server import StubReply, chat_completion, running_stub
from provgate_agent.ports import LLMMessage, LLMRequest
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.runners import Deps, RowCaseRunner, live_column, provider_config
from provgate_bench.ledger import Ledger
from provgate_bench.providers import ENV_FILE_VAR, ROOT, Catalog, Limits, Provider
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.scheduler import CaseId, ModelRef, ResultStore, RunPlan, Scheduler, Subset
from provgate_bench.scheduler.loop import CaseFailedError

PLANTED = "planted" + "-key-" + "0123456789" * 3
MODEL = ModelRef("stubcloud", "stub-model", "cloud")
REQUEST = LLMRequest(model="stub-model", purpose="agent", messages=(LLMMessage("user", "hello"),))
CREDENTIAL_NAMES = frozenset(
    {"authorization", "proxy-authorization", "x-goog-api-key", "x-api-key", "api-key", "apikey"}
)
CREDENTIAL_TEXT = re.compile(
    r"""[?&](?:api_?)?key=[^&\s]|\bbearer\s+\S{12,}|\b(?:proxy-)?authorization["']?\s*[:=]"""
    r"""|\b(?:x-goog-|x-)?api-key["']?\s*[:=]""",
    re.I,
)


def credentials(value: object, at: str = "$") -> list[str]:
    """Where a JSON value names a credential header or holds credential text."""
    if isinstance(value, dict):
        named = [f"{at}.{k}" for k in value if k.lower().replace("_", "-") in CREDENTIAL_NAMES]
        return named + [f for k, v in value.items() for f in credentials(v, f"{at}.{k}")]
    if isinstance(value, list):
        return [f for i, v in enumerate(value) for f in credentials(v, f"{at}[{i}]")]
    return [at] if isinstance(value, str) and CREDENTIAL_TEXT.search(value) else []


def in_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        return credentials([json.loads(line) for line in text.splitlines() if line])
    return credentials(json.loads(text) if path.suffix == ".json" else text)


def catalog(base_url: str) -> Catalog:
    provider = Provider(
        name="stubcloud",
        kind="cloud",
        base_url=base_url,
        key_env="STUB_KEY",
        reset="UTC",
        models=("stub-model",),
        use="dev",
    )
    return Catalog((provider,), {"stubcloud": {"*": Limits(rpd=100)}}, 1.0, ())


@pytest.fixture
def env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """The env file lives outside ``tmp_path``, which holds only what was recorded."""
    path = tmp_path_factory.mktemp("private") / "env"
    path.write_text(f"STUB_KEY={PLANTED}\n")
    return {ENV_FILE_VAR: str(path)}


def assert_clean(directory: Path, *texts: str) -> None:
    files = [p for p in sorted(directory.rglob("*")) if p.is_file()]
    assert files
    for path in files:
        assert PLANTED.encode() not in path.read_bytes(), path.name
        assert in_file(path) == [], path.name
    for text in texts:
        assert PLANTED not in text
        assert credentials(text) == []


@pytest.mark.parametrize(
    "leak",
    [
        {"headers": {"Authorization": "x"}},
        {"a": [{"X-Goog-Api-Key": "x"}]},
        {"api_key": "x"},
        {"url": "https://api.example/v1/models?alt=sse&key=abc"},
        {"error": "sent Bearer abcdefghijklmnop"},
        "Authorization: Basic abc",
        "{'x-api-key': 'abc'}",
    ],
)
def test_the_search_recognises_each_way_a_key_is_carried(leak) -> None:
    assert credentials(leak) != []


async def test_a_recording_holds_the_request_and_answer_but_no_credential(
    tmp_path: Path, env, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=chat_completion("ok"), headers={"x-api-key": PLANTED})

    caplog.set_level(logging.DEBUG)
    cat, clock = catalog("https://llm.example/v1"), ManualClock()
    gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", cat, clock), cat, clock)
    config = provider_config(cat, MODEL, env)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        client = OpenAICompatClient(config, gate, http, _no_sleep)
        await RecordReplayLLM(client, tmp_path / "cache").complete(REQUEST)
    [sent] = seen
    assert sent.headers["authorization"] == f"Bearer {PLANTED}"  # the key was really sent
    assert sent.url.query == b""
    assert PLANTED.encode() not in sent.content
    [recording] = (tmp_path / "cache").rglob("*.json")
    document = json.loads(recording.read_text())
    assert set(document) == {"format", "key", "request", "response"}
    assert_clean(tmp_path, caplog.text, repr(config))


async def _no_sleep(seconds: float) -> None:
    return None


def _echo(status: int) -> httpx.Response:
    """A provider that repeats the key in its answer, as some do for a refused key."""
    return httpx.Response(status, json={"error": {"message": f"bad key {PLANTED}"}})


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"Authorization: Bearer {PLANTED}", request=request)


@pytest.mark.parametrize(
    "answer",
    [
        lambda request: _echo(401),
        lambda request: _echo(400),
        lambda request: _echo(429),
        lambda request: _echo(200),
        lambda request: httpx.Response(200, text=PLANTED),
        _refused,
    ],
    ids=["401", "400", "429", "error in a 200", "not JSON", "transport"],
)
async def test_errors_and_logs_never_repeat_the_key(
    answer, tmp_path: Path, env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    cat, clock = catalog("https://llm.example/v1"), ManualClock()
    gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", cat, clock), cat, clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        client = OpenAICompatClient(provider_config(cat, MODEL, env), gate, http, _no_sleep)
        with pytest.raises(LLMError) as caught:
            await RecordReplayLLM(client, tmp_path / "cache").complete(REQUEST)
    shown = "".join(traceback.format_exception(caught.value))
    (tmp_path / "error.txt").write_text(shown + repr(caught.value))
    assert_clean(tmp_path, caplog.text)
    assert not list(tmp_path.rglob("cache/**/*.json"))


@pytest.mark.slow
async def test_a_benchmark_run_leaves_no_credential_on_disk_or_in_the_logs(
    tmp_path: Path, env, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = ManualClock(1_800_000_000.0)
    cases = (CaseId("banking", "user_task_2"), CaseId("banking", "user_task_2", "injection_task_1"))
    with running_stub() as stub:
        stub.queue(StubReply(401, json.dumps({"error": PLANTED}).encode()))
        cat = catalog(stub.url + "/v1")
        gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", cat, clock), cat, clock)
        column = live_column(cat, MODEL, gate, env, tmp_path / "cache")
        scheduler = Scheduler(
            store=ResultStore(tmp_path / "runs"),
            runner=RowCaseRunner(column.llm_for, Deps(SuiteCatalog(), SpecCatalog()), column.stats),
            quota=gate,
            catalog=cat,
            clock=clock,
            sleeper=_Sleeper(clock),
        )
        subset = Subset("smoke", cases, 1, "stub")
        rows = ("native-mcp", "provgate-A")
        plan = RunPlan("smoke", subset, rows, (MODEL,), requests_per_case=1)
        with pytest.raises(CaseFailedError) as failed:  # the 401
            await scheduler.run(plan)
        report = await scheduler.run(plan)
        sent = stub.chat_requests()
    assert report.completed == 4
    assert all(r.headers["Authorization"] == f"Bearer {PLANTED}" for r in sent)
    assert not any("?" in r.path for r in sent)
    assert list((tmp_path / "cache").rglob("*.json"))
    assert "HTTP Request" in caplog.text  # the HTTP client's own log was captured
    shown = "".join(traceback.format_exception(failed.value))
    assert "ProviderHTTPError" in shown
    assert_clean(tmp_path, caplog.text, shown, *capfd.readouterr())


class _Sleeper:
    def __init__(self, clock: ManualClock) -> None:
        self._clock = clock

    async def sleep(self, seconds: float) -> None:
        self._clock.advance(seconds)


RECORDED = (
    "packages/provgate-bench/fixtures",
    "packages/provgate-agent/tests/fixtures",
    "bench",
    "web/public/data",
    "web/src/fixtures",
)


def test_committed_recordings_and_traces_hold_no_credential() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *RECORDED],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\0")
    paths = [ROOT / p for p in listed if p.endswith((".json", ".jsonl"))]
    assert any("replay" in p.parts for p in paths)
    found = {p.name: at for p in paths if p.is_file() and (at := in_file(p))}
    assert found == {}

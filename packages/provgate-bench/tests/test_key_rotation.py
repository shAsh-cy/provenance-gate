"""The quota ledger counts per provider and project, so a rotated key keeps the count."""

import json
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.llm.errors import QuotaExhausted
from provgate_agent.llm.openai_compat import OpenAICompatClient
from provgate_agent.llm.stub_server import chat_completion
from provgate_agent.ports import LLMMessage, LLMRequest
from provgate_bench.integration.runners import provider_config
from provgate_bench.keys_set import main as keys_set
from provgate_bench.ledger import Ledger
from provgate_bench.providers import ENV_FILE_VAR, Catalog, Limits, load_catalog
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.scheduler import ModelRef

MODEL = "gemini-3.5-flash-lite"
DAILY = 3


class Machine:
    """One env file, one ledger file and a provider that accepts every key."""

    def __init__(self, tmp_path: Path, status: int = 200) -> None:
        self.env = {ENV_FILE_VAR: str(tmp_path / "env")}
        self.ledger_path = tmp_path / "ledger.json"
        self.status = status
        self.keys_seen: list[str] = []

    def rotate(self, key: str) -> None:
        assert keys_set(["gemini"], self.env, lambda prompt: key) == 0

    def gate(self, project: str = "") -> LedgerQuotaGate:
        """A new process: the ledger is read from its file again."""
        gemini = load_catalog().provider("gemini").model_copy(update={"project": project})
        self.catalog = Catalog((gemini,), {"gemini": {"*": Limits(rpd=DAILY)}}, 1.0, ())
        clock = ManualClock()
        return LedgerQuotaGate(Ledger(self.ledger_path, self.catalog, clock), self.catalog, clock)

    async def send(self, gate: LedgerQuotaGate, text: str) -> None:
        def answer(request: httpx.Request) -> httpx.Response:
            self.keys_seen.append(request.headers["authorization"].removeprefix("Bearer "))
            return httpx.Response(self.status, json=chat_completion("ok"))

        async def sleep(seconds: float) -> None:
            return None

        config = provider_config(self.catalog, ModelRef("gemini", MODEL, "cloud"), self.env)
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            client = OpenAICompatClient(config, gate, http, sleep)
            message = LLMMessage("user", text)
            await client.complete(LLMRequest(model=MODEL, purpose="agent", messages=(message,)))


async def test_rotating_the_key_does_not_reset_the_count(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.rotate("old-key-value")
    gate = machine.gate()
    await machine.send(gate, "1")
    await machine.send(gate, "2")

    machine.rotate("new-key-value")
    gate = machine.gate()
    assert gate.remaining("gemini", MODEL).requests == DAILY - 2
    await machine.send(gate, "3")
    with pytest.raises(QuotaExhausted):
        await machine.send(gate, "4")
    assert machine.keys_seen == ["old-key-value", "old-key-value", "new-key-value"]

    text = machine.ledger_path.read_text()
    assert "key-value" not in text
    assert list(json.loads(text)["spend"]) == ["gemini"]


async def test_rotating_the_key_does_not_clear_an_exhausted_mark(tmp_path: Path) -> None:
    machine = Machine(tmp_path, status=429)
    machine.rotate("old-key-value")
    with pytest.raises(QuotaExhausted):
        await machine.send(machine.gate(), "1")
    machine.rotate("new-key-value")
    assert machine.gate().remaining("gemini", MODEL).exhausted


async def test_each_project_of_a_provider_has_its_own_count(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.rotate("a-key-value")
    await machine.send(machine.gate("one"), "1")
    assert machine.gate("one").remaining("gemini", MODEL).requests == DAILY - 1
    assert machine.gate("two").remaining("gemini", MODEL).requests == DAILY
    assert list(json.loads(machine.ledger_path.read_text())["spend"]) == ["gemini/one"]


async def test_naming_a_project_carries_the_count_of_the_day_over(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.rotate("a-key-value")
    gate = machine.gate()
    await machine.send(gate, "1")
    await machine.send(gate, "2")
    assert machine.gate("named").remaining("gemini", MODEL).requests == DAILY - 2
    gate = machine.gate("named")
    await machine.send(gate, "3")
    with pytest.raises(QuotaExhausted):
        await machine.send(gate, "4")
    # Counted once: neither a restart nor another name adds the unnamed count again.
    assert machine.gate("named").remaining("gemini", MODEL).requests == 0
    assert machine.gate("other").remaining("gemini", MODEL).requests == DAILY


async def test_naming_a_project_carries_the_exhausted_mark_and_the_last_minute(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path)
    machine.rotate("a-key-value")
    gate = machine.gate()
    await machine.send(gate, "1")
    gate.exhausted("gemini", MODEL)
    machine.gate("named")
    ledger = Ledger(machine.ledger_path, machine.catalog, ManualClock())
    assert ledger.is_exhausted("gemini", MODEL)
    assert ledger.window("gemini", MODEL).requests == 1
    assert ledger.today("gemini", MODEL).requests == 1


async def test_naming_a_project_leaves_earlier_days_where_they_were(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.rotate("a-key-value")
    await machine.send(machine.gate(), "1")
    clock = ManualClock()
    clock.advance(2 * 86_400)
    machine.gate("named")
    ledger = Ledger(machine.ledger_path, machine.catalog, clock)
    assert ledger.today("gemini", MODEL).requests == 0
    ledger.mark_exhausted("gemini", MODEL)
    data = json.loads(machine.ledger_path.read_text())
    assert list(data["spend"]) == ["gemini"]
    assert list(data["exhausted"]) == ["gemini/named"]


async def test_every_section_of_the_ledger_is_kept_per_project(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.rotate("a-key-value")
    gate = machine.gate("one")
    await machine.send(gate, "1")
    gate.exhausted("gemini", MODEL)
    data = json.loads(machine.ledger_path.read_text())
    assert [list(data[k]) for k in ("spend", "recent", "exhausted")] == [["gemini/one"]] * 3
    two = machine.gate("two")
    assert not two.remaining("gemini", MODEL).exhausted
    assert (
        Ledger(machine.ledger_path, machine.catalog, ManualClock()).window("gemini", MODEL).requests
        == 0
    )


async def test_a_carried_count_is_added_to_the_count_of_the_name(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    machine.rotate("a-key-value")
    await machine.send(machine.gate("named"), "1")
    await machine.send(machine.gate(), "2")
    assert machine.gate("named").remaining("gemini", MODEL).requests == DAILY - 2

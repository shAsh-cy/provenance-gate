"""No part of a key is left in what is kept of a provider's answer, or in the error."""

import asyncio
import json
import logging
from base64 import b64encode, urlsafe_b64encode
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate.clock import ManualClock
from provgate_agent.llm.errors import LLMError
from provgate_agent.llm.openai_compat import MAX_ERROR_BYTES, OpenAICompatClient, ProviderConfig
from provgate_agent.ports import LLMMessage, LLMRequest
from provgate_bench.provider_answers import ProviderAnswers
from provgate_bench.scheduler.cases import ModelRef

PART = 8
"""So many characters of a key in a row may not be left."""
MODEL = ModelRef("cloud", "m-1", "cloud")
REQUEST = LLMRequest(model="m-1", purpose="planner", messages=(LLMMessage("user", "hello"),))

keys = st.text(
    "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz0123456789-_.+/", min_size=20, max_size=90
)
places = st.integers(0, 60) | st.integers(MAX_ERROR_BYTES - 200, MAX_ERROR_BYTES + 60)


class NoQuota:
    def allow(self, *_: object) -> bool:
        return True

    def record(self, *_: object) -> None: ...

    def exhausted(self, *_: object) -> None: ...

    def wait(self, *_: object) -> None: ...


class Heard(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def parts(text: str) -> set[str]:
    return {text[i : i + PART] for i in range(len(text) - PART + 1)}


def left(form: str, kept: str) -> set[str]:
    return parts(form) & parts(kept)


def ask(directory: Path, key: str, reply: httpx.Response | Exception) -> tuple[str, str]:
    """What is on disk after one request with ``key``, and what the error and the log say."""

    def answer(request: httpx.Request) -> httpx.Response:
        assert key in request.headers["authorization"]
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            keep = ProviderAnswers(directory, MODEL, ManualClock(1_800_000_000))
            provider = ProviderConfig(
                name="cloud",
                base_url="https://llm.example/v1/",
                model="m-1",
                api_key=lambda: key,
                keep=keep,
            )
            client = OpenAICompatClient(provider, NoQuota(), http, asyncio.sleep)
            with pytest.raises(LLMError) as info:
                await client.complete(REQUEST)
            return f"{info.value} {info.value.args!r} {client.stats}"

    heard = Heard()
    logging.getLogger().addHandler(heard)
    try:
        said = asyncio.run(run())
    finally:
        logging.getLogger().removeHandler(heard)
    kept = "".join(json.loads(p.read_text())["body"] for p in directory.rglob("*.json"))
    return kept, "\n".join([said, *heard.lines])


@given(
    key=keys,
    place=places,
    shape=st.sampled_from(
        ["Bearer {}", "https://llm.example/v1?key={}&alt=sse", '{{"key": "{}"}}']
    ),
    form=st.sampled_from(["plain", "base64", "base64 for links", "escaped"]),
)
def test_no_part_of_a_key_is_left(
    tmp_path_factory: pytest.TempPathFactory, key: str, place: int, shape: str, form: str
) -> None:
    secret = {
        "plain": key,
        "base64": b64encode(key.encode()).decode(),
        "base64 for links": urlsafe_b64encode(key.encode()).decode(),
        "escaped": "".join(f"\\u{ord(c):04x}" for c in key),
    }[form]
    echo = shape.format(secret)
    headers = {"location": echo, "x-request": echo, "retry-after": echo}
    body = " " * place + echo + " " * 9000
    kept, said = ask(
        tmp_path_factory.mktemp("kept"), key, httpx.Response(400, headers=headers, text=body)
    )
    assert place >= MAX_ERROR_BYTES or kept.strip(), "nothing was kept, so this shows nothing"
    assert not left(secret, kept)
    assert not left(secret, said)
    _, said = ask(tmp_path_factory.mktemp("down"), key, httpx.ConnectError(f"no route: {echo}"))
    assert not left(secret, said)


@pytest.mark.parametrize("form", ["shortened", "ending", "percent"])
def test_a_key_the_provider_changed_is_not_left(tmp_path: Path, form: str) -> None:
    key = "made-up/" + "0123456789+abcdefghij" * 2
    echo = {
        "shortened": key[:12] + "****" + key[-4:],
        "ending": "****" + key[-8:],
        "percent": quote(key, safe=""),
    }[form]
    kept, _ = ask(tmp_path, key, httpx.Response(401, text=f"Incorrect API key: {echo}"))
    assert "Incorrect API key" in kept
    assert not left(key, kept)


def test_an_answer_that_cannot_be_written_is_dropped(tmp_path: Path) -> None:
    blocked = tmp_path / "answers"
    blocked.write_text("a file where the directory should be")
    kept, said = ask(blocked, "made-up-key-0123456789", httpx.Response(400, text="bad request"))
    assert kept == ""
    assert "400" in said
    assert blocked.read_text() == "a file where the directory should be"

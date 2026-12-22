"""Splitting a server's stdout into bounded lines."""

from __future__ import annotations

from contextlib import suppress

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.transports._frames import Oversized, frames

LIMIT = 700


class Done(Exception):  # noqa: N818 - ends the scripted stream
    pass


async def read(data: bytes, size: int, limit: int = LIMIT) -> list[bytes | Oversized]:
    chunks = [data[i : i + size] for i in range(0, len(data), size)]

    async def receive() -> bytes:
        if not chunks:
            raise Done
        return chunks.pop(0)

    out: list[bytes | Oversized] = []
    with suppress(Done):
        async for line in frames(receive, limit):
            out.append(line)
    return out


@given(st.lists(st.binary(max_size=30).map(lambda b: b.replace(b"\n", b""))), st.integers(1, 40))
async def test_lines_are_split_wherever_the_chunks_fall(lines: list[bytes], size: int) -> None:
    assert await read(b"".join(line + b"\n" for line in lines), size) == lines


@pytest.mark.parametrize("size", [1, 7, 700, 701, 100000])
@pytest.mark.parametrize(
    ("line", "request_id"),
    [
        (b'{"jsonrpc":"2.0","id":5,"result":{"a":"%s"}}', 5),
        (b'{ "id" : "r-1", "result":{"a":"%s"}}', "r-1"),
        (b'{"result":{"a":"%s"},"id":7}', 7),
        (b'{"result":{"a":"%s"},"id":8,"jsonrpc":"2.0"} ', 8),
        (b'{"result":{"id":9,"a":"%s"}}', None),
        (b"%s", None),
    ],
)
async def test_an_oversized_line_is_reported_once_and_the_next_one_read(
    line: bytes, request_id: object, size: int
) -> None:
    data = b"before\n" + line % (b"x" * 3000) + b"\nafter\n"
    assert await read(data, size) == [b"before", Oversized(request_id), b"after"]


@pytest.mark.parametrize("size", [1, 64, 10000])
async def test_the_limit_is_exact(size: int) -> None:
    fits, over = b"x" * LIMIT, b"x" * (LIMIT + 1)
    assert await read(fits + b"\n" + over + b"\n", size) == [fits, Oversized(None)]

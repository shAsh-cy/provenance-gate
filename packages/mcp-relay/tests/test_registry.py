"""Registry: bounds, deterministic exposed names, collisions and routing."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay import registry as reg
from mcp_relay.errors import RegistryError, UpstreamError
from mcp_relay.types import ToolDef


def td(name):
    return ToolDef(name=name, description="", input_schema={"type": "object"})


def keep(server_id, tools):
    return list(tools)


def test_with_one_server_names_are_kept_and_sorted():
    out = reg.expose({"b": [td("zeta"), td("alpha"), td("c.mid")]})
    assert [(e.name, e.server_id, e.tool.name) for e in out] == [
        ("alpha", "b", "alpha"),
        ("c.mid", "b", "c.mid"),
        ("zeta", "b", "zeta"),
    ]


def test_with_more_servers_every_tool_is_prefixed():
    out = reg.expose({"mail": [td("read"), td("send")], "fs": [td("read")], "web": []})
    assert [e.name for e in out] == ["fs.read", "mail.read", "mail.send"]
    # A server with nothing to show counts: it may show the same name later.
    assert [e.name for e in reg.expose({"fs": [td("read")], "web": []})] == ["fs.read"]


def test_a_tool_named_like_another_servers_tool_keeps_apart():
    out = reg.expose({"a": [td("x"), td("b.x")], "b": [td("x")]})
    assert [(e.name, e.server_id, e.tool.name) for e in out] == [
        ("a.b.x", "a", "b.x"),
        ("a.x", "a", "x"),
        ("b.x", "b", "x"),
    ]


@given(
    st.dictionaries(
        st.sampled_from(["a", "b", "c"]),
        st.lists(st.sampled_from(["r", "w", "a.r", "q"]), unique=True),
    )
)
def test_exposed_names_are_unique_sorted_and_deterministic(lists):
    tools = {sid: [td(n) for n in names] for sid, names in lists.items()}
    out = reg.expose(tools)
    names = [e.name for e in out]
    assert names == sorted(names)
    assert len(set(names)) == len(names)
    assert reg.expose(dict(reversed(list(tools.items())))) == out
    for entry in out:
        assert entry.name == (
            f"{entry.server_id}.{entry.tool.name}" if len(lists) > 1 else entry.tool.name
        )


def test_constructor_validates_ids(fake):
    with pytest.raises(RegistryError):
        reg.UpstreamRegistry([fake("bad id")])
    with pytest.raises(RegistryError):
        reg.UpstreamRegistry([fake("a"), fake("a")])
    with pytest.raises(RegistryError):
        reg.UpstreamRegistry([fake(f"s{i}") for i in range(reg.MAX_SERVERS + 1)])


def test_get_and_server_ids(fake):
    a, b = fake("b"), fake("a")
    r = reg.UpstreamRegistry([a, b])
    assert r.server_ids == ("a", "b")
    assert r.get("b") is a
    with pytest.raises(RegistryError):
        r.get("nope")


async def test_refresh_routes_and_transforms(fake, text):
    r = reg.UpstreamRegistry(
        [fake("mail", read=text("m"), send=text("s")), fake("fs", read=text("f"), hidden=text("h"))]
    )
    assert not r.listed
    assert r.route("read") is None

    def drop_hidden(server_id, tools):
        return [t for t in tools if t.name != "hidden"]

    out = await r.refresh(drop_hidden)
    assert [e.name for e in out] == ["fs.read", "mail.read", "mail.send"]
    assert r.listed
    assert r.route("fs.read") == reg.Route("fs", "read")
    assert r.route("mail.send") == reg.Route("mail", "send")
    assert r.route("send") is None
    assert r.route("fs.hidden") is None
    assert r.tool("mail.send").name == "send"
    assert r.tool("fs.hidden") is None
    assert [e.name for e in r.exposed] == ["fs.read", "mail.read", "mail.send"]


async def test_a_transform_sees_when_its_listing_began(fake, text):
    """Each server's transform sees the time its own listing began, taken before
    the upstream was asked, and nothing outside a transform."""
    ticks = iter([10.0, 20.0])
    seen: dict[str, float | None] = {}

    def record(server_id, tools):
        seen[server_id] = reg.listing_started()
        return list(tools)

    r = reg.UpstreamRegistry([fake("a", x=text("x")), fake("b", y=text("y"))], lambda: next(ticks))
    await r.refresh(record)
    assert sorted(v for v in seen.values() if v is not None) == [10.0, 20.0]
    assert reg.listing_started() is None


async def test_failed_listing_leaves_that_server_out(fake, text):
    broken = fake("broken", x=text("x"))
    broken.list_error = UpstreamError("broken", "Boom")
    r = reg.UpstreamRegistry([broken, fake("ok", y=text("y"))])
    assert [e.name for e in await r.refresh(keep)] == ["ok.y"]


async def test_duplicate_and_excess_tools_per_server_are_dropped(fake, text, monkeypatch):
    monkeypatch.setattr(reg, "MAX_TOOLS_PER_SERVER", 2)
    up = fake("s", a=text("a"), b=text("b"), c=text("c"))
    original = up.list_tools

    async def doubled():
        return [*(await original()), td("a")]

    up.list_tools = doubled
    r = reg.UpstreamRegistry([up])
    assert [e.name for e in await r.refresh(keep)] == ["a", "b"]
    assert [t.name for t in await r.fetch("s")] == ["a", "b"]


async def test_fetch_lists_one_server_without_changing_routes(fake, text):
    r = reg.UpstreamRegistry([fake("s", a=text("a")), fake("t", b=text("b"))])
    await r.refresh(keep)
    assert [t.name for t in await r.fetch("t")] == ["b"]
    assert [e.name for e in r.exposed] == ["s.a", "t.b"]
    with pytest.raises(RegistryError):
        await r.fetch("missing")


class Connecting:
    def __init__(self, server_id, log, fail=False):
        self.server_id, self.log, self.fail = server_id, log, fail

    def identity(self):
        raise NotImplementedError

    async def list_tools(self):
        return []

    async def call_tool(self, name, arguments, meta):
        raise NotImplementedError

    async def connect(self):
        if self.fail:
            raise UpstreamError(self.server_id, "Boom")
        self.log.append(("connect", self.server_id))

    async def aclose(self):
        self.log.append(("close", self.server_id))
        if self.server_id == "a":
            raise RuntimeError("close failed")


async def test_enter_connects_in_order_and_exit_closes_in_reverse():
    log = []
    r = reg.UpstreamRegistry([Connecting("b", log), Connecting("a", log)])
    async with r as entered:
        assert entered is r
    assert log == [("connect", "a"), ("connect", "b"), ("close", "b"), ("close", "a")]


async def test_failed_connect_closes_everything():
    log = []
    r = reg.UpstreamRegistry([Connecting("a", log), Connecting("b", log, fail=True)])
    with pytest.raises(UpstreamError):
        async with r:
            pass
    assert ("close", "a") in log
    assert ("close", "b") in log


async def test_plain_upstreams_need_no_connect(fake):
    up = fake("a")
    async with reg.UpstreamRegistry([up]):
        pass
    assert up.closed

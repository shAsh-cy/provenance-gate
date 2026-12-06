"""Property tests: I10 (upstream labels only restrict), mode B monotonicity and reset."""

import asyncio
import itertools

from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject, ToolCall, ToolResult
from provgate import wire
from provgate.clock import ManualClock
from provgate.codecs.agent_framework import AgentFrameworkCodec
from provgate.codecs.fides import FidesCodec
from provgate.codecs.sep1913 import Sep1913Reader
from provgate.config import GatewayConfig, ToolSpec
from provgate.gateway.contexts import ContextStore
from provgate.gateway.events import EventBus
from provgate.gateway.fakes import RecordingAudit, ScriptedUpstream, build_harness, tool_def
from provgate.gateway.labeljson import label_json
from provgate.gateway.labelling import LabellingStage
from provgate.gateway.modes import ModeA, ModeB
from provgate.gateway.recorder import Recorder
from provgate.gateway.upstream_labels import TOOL_CAP, MetaReader, UpstreamLabels
from provgate.jsonpath import Path
from provgate.labelers.registry import LabelerRegistry
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Integrity, Label
from provgate.secrets.redactor import Redactor
from provgate.testing import label_maps, labels

UPSTREAM = UpstreamLabels(
    [MetaReader(FidesCodec()), MetaReader(AgentFrameworkCodec())], [Sep1913Reader()]
)
_encoders = st.sampled_from([FidesCodec(), AgentFrameworkCodec()])


def _paths(*maps: LabelMap) -> set[Path]:
    return {p for m in maps for p, _ in m.entries}


def _never_relaxes(own: LabelMap, final: LabelMap) -> bool:
    return all(own.label_at(p).flows_to(final.label_at(p)) for p in _paths(own, final))


@given(label_maps(), label_maps(), _encoders)
def test_i10_restrict_never_raises_or_widens(
    own: LabelMap, upstream: LabelMap, codec: object
) -> None:
    meta = codec.encode(upstream)  # type: ignore[attr-defined]
    final = UPSTREAM.restrict(own, ToolResult(content=[], meta=meta))
    assert _never_relaxes(own, final)


class _Pins:
    def __init__(self, pinned: bool) -> None:
        self.pinned = pinned

    def tool_pinned(self, server_id: str, tool: str) -> bool:
        return self.pinned


class _FixedLabeler:
    def __init__(self, labels: LabelMap) -> None:
        self.labels = labels

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        return self.labels


def _stage(own: LabelMap, pinned: bool, trusting: bool) -> LabellingStage:
    config = GatewayConfig.model_validate(
        {
            "servers": [
                {
                    "id": "s",
                    "transport": {"kind": "stdio", "command": "x"},
                    "trust_labels": trusting,
                    "default_tool": {"labeler": "fixed"},
                }
            ]
        }
    )
    clock = ManualClock()
    return LabellingStage(
        registry=LabelerRegistry.compile(config, {"fixed": _FixedLabeler(own)}, _Pins(pinned)),
        pins=_Pins(pinned),
        trusting_servers=frozenset({"s"}) if trusting else frozenset(),
        upstream=UPSTREAM,
        encoders=[FidesCodec()],
        control=ModeB(ContextStore(8, 60.0, clock)),
        recorder=Recorder(RecordingAudit(), EventBus(clock), Redactor([])),
    )


_CALL = ToolCall("s", "t", {}, "ctx", "r")


@given(
    label_maps(),
    label_maps(),
    _encoders,
    st.sampled_from([(True, False), (False, True), (False, False)]),
)
def test_i10_through_stage_unless_pinned_and_trusted(
    own: LabelMap, upstream: LabelMap, codec: object, flags: tuple[bool, bool]
) -> None:
    pinned, trusting = flags
    meta = codec.encode(upstream)  # type: ignore[attr-defined]
    final = _stage(own, pinned, trusting).label(_CALL, ToolResult(content=[], meta=meta))
    assert _never_relaxes(own, final)


@given(label_maps(), label_maps())
def test_pinned_trusted_server_labels_are_authoritative(own: LabelMap, upstream: LabelMap) -> None:
    meta = FidesCodec().encode(upstream)
    final = _stage(own, True, True).label(_CALL, ToolResult(content=[], meta=meta))
    decoded = FidesCodec().decode(meta)
    assert decoded is not None
    assert final == decoded.restrict(TOOL_CAP)


@given(label_maps(), label_maps())
def test_no_upstream_label_reaches_trusted_user(own: LabelMap, upstream: LabelMap) -> None:
    """Only the mode A client speaks for the user, even for a server with ``trust_labels``."""
    meta = FidesCodec().encode(upstream)
    trusting = _stage(own, True, True).label(_CALL, ToolResult(content=[], meta=meta))
    assert all(label.integrity != Integrity.TRUSTED_USER for _, label in trusting)
    for pinned, trusted in ((False, False), (False, True), (True, False)):
        final = _stage(own, pinned, trusted).label(_CALL, ToolResult(content=[], meta=meta))
        ceiling = max(label.integrity for _, label in own)
        assert all(label.integrity <= ceiling for _, label in final)


@given(st.lists(labels, max_size=12))
def test_context_label_is_monotone_until_reset(sequence: list[Label]) -> None:
    store = ContextStore(4, 60.0, ManualClock())
    previous = store.label("c")
    for label in sequence:
        store.observe("c", label)
        current = store.label("c")
        assert previous.flows_to(current)
        assert label.flows_to(current)
        previous = current
    assert store.reset("c") == bool(sequence)
    assert store.label("c") == BOTTOM


@given(st.lists(st.tuples(st.sampled_from("abc"), labels), max_size=12), st.sampled_from("abc"))
def test_reset_clears_exactly_one_context(observed: list[tuple[str, Label]], target: str) -> None:
    store = ContextStore(8, 60.0, ManualClock())
    for context, label in observed:
        store.observe(context, label)
    before = {c: store.label(c) for c in "abc"}
    store.reset(target)
    for context in "abc":
        expected = BOTTOM if context == target else before[context]
        assert store.label(context) == expected


_CONFIG = GatewayConfig.model_validate(
    {
        "servers": [
            {
                "id": "s",
                "transport": {"kind": "stdio", "command": "x"},
                "tools": {
                    "read": {"consequential": False, "result": {"integrity": "trusted_tool"}}
                },
            }
        ]
    }
)


@given(st.lists(label_maps(), min_size=1, max_size=6))
def test_mode_b_control_label_monotone_through_the_chain(results: list[LabelMap]) -> None:
    async def run() -> list[Label]:
        h = build_harness(_CONFIG)
        h.pin("s", [tool_def("read")])
        h.upstream = ScriptedUpstream(
            [ToolResult(content=[], meta=FidesCodec().encode(m)) for m in results]
        )
        for _ in range(len(results) + 1):
            await h.call("s", "read", {"q": "x"})
        return [r.control_label for r in h.policy.requests]

    controls = asyncio.run(run())
    for before, after in itertools.pairwise(controls):
        assert before.flows_to(after)
    for index, upstream in enumerate(results):
        assert upstream.whole_label().flows_to(controls[index + 1])


def test_sep_hint_meta_is_stripped_from_forwarded_result() -> None:
    final_meta: JsonObject = {"annotations": {"openWorldHint": True}}
    stage = _stage(LabelMap.whole(BOTTOM), True, False)

    async def run() -> ToolResult:
        upstream = ScriptedUpstream([ToolResult(content=[], meta=final_meta)])
        return await stage.on_call(_CALL, upstream)

    result = asyncio.run(run())
    assert "annotations" not in result.meta
    decoded = FidesCodec().decode(result.meta)
    assert decoded is not None
    assert decoded.root.integrity.name == "UNTRUSTED"


@given(label_maps(), labels, st.sets(st.sampled_from(["to", "body", "cc"]), min_size=1))
def test_mode_a_root_label_bounds_every_argument(
    sent: LabelMap, pc: Label, names: set[str]
) -> None:
    meta: JsonObject = {**FidesCodec().encode(sent), wire.PC_LABEL: label_json(pc)}
    call = ToolCall(
        server_id="s",
        tool="t",
        arguments=dict.fromkeys(names, "x"),
        context_id="c",
        request_id="r",
        meta=meta,
    )
    decoded = FidesCodec().decode(meta)
    assert decoded is not None
    root = dict(decoded.entries).get((), BOTTOM)
    for arg in ModeA(FidesCodec()).labels_for(call).args:
        assert root.flows_to(arg.label)

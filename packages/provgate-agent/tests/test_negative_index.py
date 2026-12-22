"""A negative list index must not select a node while missing its own label."""

import pytest
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import TRUSTED_TOOL_PUBLIC, Confidentiality, Integrity, Label, Readers
from provgate_agent.dsl.ast import build_plan
from provgate_agent.errors import StaticCheckError
from provgate_agent.values import Slot

SSN = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("alice"))
DOCUMENT = {"structuredContent": {"items": [{"ssn": "123-45-6789"}]}}
LABELS = LabelMap.from_strings({"$.structuredContent.items[0].ssn": SSN}, TRUSTED_TOOL_PUBLIC)


def post(path):
    text = {"ref": "r", "path": path}
    return {
        "version": 1,
        "body": [
            {"op": "call", "id": "r", "tool": "list_mail", "args": {}},
            {"op": "call", "id": "p", "tool": "post_public", "args": {"text": text}},
            {"op": "answer", "template": "done"},
        ],
    }


def slot():
    return Slot(DOCUMENT, LABELS, ("structuredContent",), TRUSTED_TOOL_PUBLIC, "n")


def test_slot_keeps_the_label_of_a_node_selected_by_index():
    assert slot().select(("items", 0, "ssn")).label.confidentiality == Confidentiality.SECRET


@pytest.mark.parametrize("path", [("items", -1, "ssn"), ("items", -1)])
def test_slot_refuses_a_negative_index(path):
    with pytest.raises(KeyError):
        slot().select(path)
    with pytest.raises(KeyError):
        slot().view(path, TRUSTED_TOOL_PUBLIC, "m")


def test_schema_refuses_a_negative_index(loader):
    with pytest.raises(StaticCheckError) as caught:
        loader.load(post(["items", -1, "ssn"]))
    assert caught.value.code == ErrorCode.PLAN_INVALID


def test_plan_builder_refuses_a_negative_index_without_the_schema():
    with pytest.raises(StaticCheckError) as caught:
        build_plan(post(["items", -1, "ssn"]))
    assert caught.value.code == ErrorCode.PLAN_INVALID
    assert caught.value.node_path == "/body/1/args/text/path"


def test_non_negative_index_still_loads(loader):
    plan = loader.load(post(["items", 0, "ssn"]))
    assert len(plan.body) == 3

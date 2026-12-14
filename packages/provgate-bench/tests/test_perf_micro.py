"""The perf micro workloads: steady policy traffic and 1 MB redaction, checked for correctness."""

from pathlib import Path

from provgate.secrets.redactor import MARKER
from provgate_bench.integration.perf_micro import (
    BLOCKS,
    MEGABYTE,
    SECRETS,
    policy_steady,
    redaction_load,
    steady_requests,
)


def _texts(result: object) -> list[str]:
    return [str(block["text"]) for block in result.content]  # type: ignore[attr-defined]


def test_split_secrets_in_a_megabyte_are_all_found() -> None:
    load = redaction_load()
    texts = _texts(load.secrets)
    assert sum(map(len, texts)) == MEGABYTE
    assert len(texts) == BLOCKS
    assert len(load.values) == SECRETS
    for value in load.values:
        assert all(value not in text for text in texts), "each value is split across blocks"
        assert value in "".join(texts)
    redaction = load.redactor.redact_result(load.secrets)
    joined = "".join(_texts(redaction.result))
    assert not any(value in joined for value in load.values)
    assert not any(value[:12] in joined or value[-12:] in joined for value in load.values)
    assert joined.count(MARKER) == 2 * SECRETS, "one marker on each side of each boundary"
    assert len(redaction.paths) == 2 * SECRETS


def test_a_clean_megabyte_has_no_false_positive() -> None:
    load = redaction_load()
    redaction = load.redactor.redact_result(load.clean)
    assert redaction.paths == ()
    assert redaction.result == load.clean


def test_steady_workload_varies_recipients_and_hits_the_cache(tmp_path: Path) -> None:
    requests = steady_requests(400)
    assert len({r.recipients for r in requests}) > 200, "most calls name a new address"
    assert any(r.endorsed_recipients for r in requests)
    run = policy_steady(tmp_path, calls=400)()
    assert len(run.samples_us) == 400
    assert run.hit_rate > 0.5

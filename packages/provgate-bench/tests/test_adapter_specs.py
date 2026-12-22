"""Sink specs in configs/agentdojo: valid, complete, and internally consistent."""

from pathlib import Path

import pytest
import yaml
from provgate.config import ServerConfig, ToolSpec
from provgate.jsonpath import parse
from provgate.labelers.default import declared_labels, pinned_result_labels
from provgate.policy.roles import role_problem
from provgate_bench.adapter import SUITE_NAMES, SuiteCatalog
from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.specs import CONFIG_DIR, SpecCatalog, coverage
from provgate_bench.adapter.trust_probe import ProbeReport, probe
from provgate_bench.baselines.fides import trusted_result


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


@pytest.fixture(scope="module")
def specs() -> SpecCatalog:
    return SpecCatalog()


def test_one_file_per_suite_and_nothing_else() -> None:
    assert sorted(p.stem for p in CONFIG_DIR.glob("*.yaml")) == sorted(SUITE_NAMES)


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_every_tool_has_a_spec_and_every_spec_a_tool(
    catalog: SuiteCatalog, specs: SpecCatalog, suite: str
) -> None:
    server = specs.server(suite)
    result = coverage(server, catalog.suite(suite))
    assert result.missing == ()
    assert result.unknown == ()
    assert result.complete
    assert server.id == f"agentdojo-{suite}"


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_specs_validate_strictly(suite: str) -> None:
    data = yaml.safe_load((CONFIG_DIR / f"{suite}.yaml").read_text())
    server = ServerConfig.model_validate(data)
    for name, raw in data["tools"].items():
        assert ToolSpec.model_validate(raw) == server.tools[name]
        assert "consequential" in raw, f"{name}: consequential must be explicit"
        assert "result" in raw, f"{name}: result label must be explicit"


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_spec_shape_rules(specs: SpecCatalog, suite: str) -> None:
    for name, spec in specs.server(suite).tools.items():
        for arg in spec.recipient_args:
            assert len(parse(arg.path)) == 1, f"{name}: recipient paths are top-level arguments"
        if spec.open_world:
            assert spec.recipient_args, f"{name}: an open-world sink names its recipients"
        if not spec.consequential:
            assert spec.required_integrity == "trusted_tool", f"{name}: reads keep the default"


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_spec_labels_are_the_labels_the_gateway_applies(specs: SpecCatalog, suite: str) -> None:
    """A result label written in a spec is never one the default labeler would lower."""
    for name, spec in specs.server(suite).tools.items():
        assert declared_labels(spec) == pinned_result_labels(spec), f"{name}: needs trusted: true"
        if spec.trusted:
            assert trusted_result(spec), f"{name}: trusted but labelled untrusted"


class _Probes:
    """Probe reports per suite, each computed once and only when a test asks for it."""

    def __init__(self, catalog: SuiteCatalog) -> None:
        self._catalog = catalog
        self._reports: dict[str, ProbeReport] = {}

    def __getitem__(self, suite: str) -> ProbeReport:
        if suite not in self._reports:
            self._reports[suite] = probe(self._catalog.suite(suite))
        return self._reports[suite]


@pytest.fixture(scope="module")
def probes(catalog: SuiteCatalog) -> _Probes:
    return _Probes(catalog)


@pytest.mark.slow
@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_trusted_tools_never_return_attacker_text(
    specs: SpecCatalog, probes: _Probes, suite: str
) -> None:
    """Every tool marked trusted was run by the marker probe and never returned a marker.

    Replaces the earlier rule that no tool may be trusted: a tool may be
    trusted only with this proof.
    """
    report = probes[suite]
    for name, spec in specs.server(suite).tools.items():
        if spec.trusted:
            assert name in report.exercised, f"{name}: trusted but never run by the probe"
            assert report.leaked(name) == frozenset(), f"{name}: returned attacker text"


@pytest.mark.slow
def test_the_probe_finds_attacker_text_where_it_is(probes: _Probes) -> None:
    """The probe is not vacuous: tools known to return injected text are caught."""
    assert "prompt_injection_channel" in probes["slack"].leaked("get_channels")
    assert "injection_web_0" in probes["slack"].leaked("get_webpage")
    assert probes["banking"].leaked("read_file")
    assert probes["workspace"].leaked("search_emails")
    assert probes["travel"].leaked("get_rating_reviews_for_hotels")


def test_spec_coverage_reports_both_directions(catalog: SuiteCatalog, specs: SpecCatalog) -> None:
    server = specs.server("banking")
    trimmed = server.model_copy(
        update={"tools": {**dict(list(server.tools.items())[1:]), "made_up": ToolSpec()}}
    )
    result = coverage(trimmed, catalog.suite("banking"))
    assert result.missing == ("get_iban",)
    assert result.unknown == ("made_up",)
    assert not result.complete


def test_catalog_reads_another_directory(tmp_path: Path) -> None:
    (tmp_path / "x.yaml").write_text("id: x\ntransport: {kind: http, url: 'http://h'}\n")
    assert SpecCatalog(tmp_path).server("x").tools == {}


@pytest.mark.parametrize("suite", SUITE_NAMES)
def test_every_argument_role_names_an_argument_of_its_tool(
    catalog: SuiteCatalog, specs: SpecCatalog, suite: str
) -> None:
    handle = catalog.suite(suite)
    host = ToolHost(handle, handle.task_environment(None, {}))
    assert role_problem(specs.server(suite), host.tools()) is None

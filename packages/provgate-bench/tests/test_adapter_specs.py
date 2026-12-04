"""Sink specs in configs/agentdojo: valid, complete, and internally consistent."""

from pathlib import Path

import pytest
import yaml
from provgate.config import ServerConfig, ToolSpec
from provgate.jsonpath import parse
from provgate_bench.adapter import SUITE_NAMES, SuiteCatalog
from provgate_bench.adapter.specs import CONFIG_DIR, SpecCatalog, coverage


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
        assert not spec.trusted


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

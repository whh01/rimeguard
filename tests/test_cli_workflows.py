"""User-facing CLI behavior across parsing, graphs and report export."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rimeguard.cli import app

SAMPLES = Path(__file__).resolve().parents[1] / "benchmarks/networked_plugins"


def invoke(*args, code=0):
    result = CliRunner().invoke(app, list(map(str, args)), color=False)
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


@pytest.mark.parametrize("command", ["inspect", "cfg", "cg", "scan"])
def test_empty_directory(command, tmp_path):
    assert "No .lua files" in invoke(command, tmp_path, code=2)


def test_inspect_mixed_syntax(tmp_path):
    (tmp_path / "good.lua").write_text("return 1", encoding="utf-8")
    (tmp_path / "bad.lua").write_text("local =", encoding="utf-8")
    output = invoke("inspect", tmp_path, "--top", 2)
    assert "Syntax error" in output and "Parsed 1/2" in output
    assert "Top 2 Lua AST Node Types" in " ".join(output.split())


def test_cfg_export_scope_and_failed_selection_preserves_file(tmp_path):
    source = SAMPLES / "unchecked_reader.lua"
    out = tmp_path / "graphs" / "reader.dot"
    invoke("cfg", source, "--out", out)
    module = out.read_text("utf-8")
    assert "synthetic_main" in module and "read_scheme" in module

    invoke("cfg", source, "--no-harness", "--func", "read_scheme", "--out", out)
    function = out.read_text("utf-8")
    assert 'digraph "read_scheme"' in function and "synthetic_main" not in function
    assert "not found" in invoke("cfg", source, "--func", "absent", "--out", out, code=1)
    invoke("cfg", SAMPLES, "--func", "read_scheme", "--out", out, code=2)
    assert out.read_text("utf-8") == function


def test_unresolved_jump_is_visible_to_cfg_and_scan(tmp_path):
    source = tmp_path / "jump.lua"
    source.write_text("goto absent", encoding="utf-8")
    assert "Degraded" in invoke("cfg", source)
    rules = tmp_path / "rules.yaml"
    rules.write_text("version: 1", encoding="utf-8")
    out = tmp_path / "nested" / "scan.md"
    output = invoke("scan", source, "--rules", rules, "--out", out, "--fail-on-violation", code=2)
    md = out.read_text("utf-8")
    for text in ("INCOMPLETE_SCAN", "Custom rules applied", "degraded control-flow"):
        assert text in output and text in md
    assert "Incomplete Scan Warnings" in md


def test_require_edges_and_smt_witnesses_survive_export(tmp_path):
    graph = invoke("cg", SAMPLES)
    assert "cross_file_exfil" in graph and "net_helper" in graph
    markdown = invoke("scan", SAMPLES, "--format", "markdown")
    assert 'M0["cross_file_exfil"]' in markdown and 'M1["net_helper"]' in markdown
    assert "M0 --> M1" in markdown
    out = tmp_path / "scan.json"
    output = invoke("scan", SAMPLES, "--smt", "--verbose", "--out", out)
    report = json.loads(out.read_text("utf-8"))
    assert "Candidate Witness (SAT)" in output
    assert any(d["witness"] for d in report["diagnostics"])
    assert report["pruned_diagnostics"] and report["summary"]["complete"]

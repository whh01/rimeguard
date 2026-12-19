"""CLI coverage, incomplete call graphs and explicit runtime assumptions."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rimeguard.cli import app


def test_cg_reports_iteration_exhaustion_and_preserves_output(tmp_path: Path):
    plugin = tmp_path / "plugin.lua"
    plugin.write_text("local function f() return {} end\nreturn f()")
    out = tmp_path / "graph.dot"
    out.write_text("previous")
    args = ["cg", str(plugin), "--out", str(out)]
    result = CliRunner().invoke(app, [*args, "--max-iterations", "1"])
    assert result.exit_code == 2
    assert "did not converge" in result.output and "converged in" not in result.output
    assert out.read_text() == "previous"
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0 and "converged in" in result.output
    assert "digraph" in out.read_text()


def run_gate(path: Path, *options: str):
    result = CliRunner().invoke(
        app, ["scan", str(path), "--format", "json", "--fail-on-violation", *options]
    )
    return result.exit_code, json.loads(result.stdout)["summary"]


@pytest.mark.parametrize("call", ["pcall(require, 'legacy')", "xpcall(require, print, 'legacy')"])
def test_optional_import_requires_an_explicit_assumption(tmp_path: Path, call: str):
    plugin = tmp_path / "main.lua"
    plugin.write_text(f"local ok, data = {call}\nreturn ok and data or {{}}")
    assert run_gate(plugin)[0] == 2
    options = ["--assume-absent", "legacy"]
    code, summary = run_gate(plugin, *options)
    assert code == 0 and summary["assumed_absent"] == ["legacy"]
    for fmt in ("rich", "markdown"):
        result = CliRunner().invoke(app, ["scan", str(plugin), "--format", fmt, *options])
        assert "assumed absent" in result.output and "legacy" in result.output
    plugin.write_text(f"{call}\nreturn require('legacy')")
    assert run_gate(plugin, *options)[0] == 2
    plugin.write_text(f"{call}\nreturn require(name)")
    assert run_gate(plugin, *options)[0] == 2
    plugin.write_text(f"return {call}")
    (tmp_path / "legacy.lua").write_text("return require('socket.http')")
    code, summary = run_gate(plugin, *options)
    assert code == 1 and summary["assumed_absent"] == []


def test_bit32_standard_library_does_not_override_local_module(tmp_path: Path):
    plugin = tmp_path / "main.lua"
    plugin.write_text("return pcall(require, 'bit32')")
    assert run_gate(plugin)[0] == 0
    (tmp_path / "bit32.lua").write_text("return require('other')")
    assert run_gate(plugin)[0] == 2

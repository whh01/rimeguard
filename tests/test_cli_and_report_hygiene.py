"""Regression tests for CLI flags, help hygiene, and relative report paths."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from rimeguard import __version__
from rimeguard.cli import app


def test_cli_version_flags_and_subcommand() -> None:
    runner = CliRunner()
    expected = f"RimeGuard v{__version__}"

    for args in (["--version"], ["-V"], ["version"]):
        res = runner.invoke(app, args)
        assert res.exit_code == 0, args
        assert res.stdout.strip() == expected


def test_cli_help_omits_internal_phase_labels() -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0
    assert "Phase 0" not in res.stdout
    assert "Phase 2" not in res.stdout


def test_cli_scan_rejects_invalid_format(tmp_path: Path) -> None:
    runner = CliRunner()
    plugin = tmp_path / "clean.lua"
    plugin.write_text("local M = {}\nfunction M.func() end\nreturn M\n", encoding="utf-8")
    out_file = tmp_path / "out.txt"

    res = runner.invoke(app, ["scan", str(plugin), "--format", "yaml", "--out", str(out_file)])
    assert res.exit_code == 2
    assert "Invalid format" in res.output
    assert not out_file.exists()


def test_report_paths_preserve_subdirs_without_leaking_absolute_host_paths(tmp_path: Path) -> None:
    runner = CliRunner()
    (tmp_path / "alpha").mkdir()
    (tmp_path / "beta").mkdir()

    code = (
        "local M = {}\n"
        "function M.func(input, env)\n"
        '    local f = io.open("state.txt", "r")\n'
        '    return f:read("*a")\n'
        "end\n"
        "return M\n"
    )
    (tmp_path / "alpha" / "init.lua").write_text(code, encoding="utf-8")
    (tmp_path / "beta" / "init.lua").write_text(code, encoding="utf-8")

    # JSON: relative paths only, no absolute tmp_path prefix
    res_json = runner.invoke(app, ["scan", str(tmp_path), "--format", "json"])
    assert res_json.exit_code == 0
    payload = json.loads(res_json.stdout)
    files = {d["file"] for d in payload["diagnostics"]}
    assert files == {"alpha/init.lua", "beta/init.lua"}
    assert str(tmp_path.resolve()) not in json.dumps(payload["diagnostics"])

    # Markdown: preserves subdirectory path to disambiguate identical basenames
    res_md = runner.invoke(app, ["scan", str(tmp_path), "--format", "markdown"])
    assert res_md.exit_code == 0
    assert "`alpha/init.lua:3`" in res_md.stdout
    assert "`beta/init.lua:3`" in res_md.stdout

    # Rich verbose: displays relative path while still loading source snippets from disk
    res_rich = runner.invoke(app, ["scan", str(tmp_path), "--verbose"])
    assert res_rich.exit_code == 0
    assert "alpha/init.lua:3" in res_rich.stdout
    assert "beta/init.lua:3" in res_rich.stdout
    assert 'io.open("state.txt", "r")' in res_rich.stdout

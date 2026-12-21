"""End-to-end gate behavior with project defaults and portable, reviewed baselines."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from rimeguard.cli import app

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "src/rimeguard/report/scan-v1.schema.json").read_text("utf-8"))
BLOCKING = 'load("return 1")\n'


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("lua").mkdir()
    Path("lua/main.lua").write_text(BLOCKING, encoding="utf-8")


def scan(*args, code=0, target="lua"):
    result = CliRunner().invoke(app, ["scan", target, *args])
    assert result.exit_code == code, (result.output, result.exception)
    return result


def test_new_only_across_edits_and_duplicate_findings():
    raw = scan("--write-baseline", "ci/base.json", "--format", "json")
    snapshot = Path("ci/base.json").read_bytes()
    assert json.loads(raw.stdout)["summary"]["privacy_status"] == "OFFLINE_VIOLATION"
    compare = ["--baseline", "ci/base.json", "--fail-on-new"]
    scan("--baseline", "ci/base.json", "--fail-on-violation", code=1)
    source = Path("lua/main.lua")
    for text, code, counts in [
        ("-- moved\n" + BLOCKING, 0, (0, 1, 0)),
        (BLOCKING * 2, 1, (1, 1, 0)),
        ('load("return 2")\n', 1, (1, 0, 1)),
        ("return 2\n", 0, (0, 0, 1)),
    ]:
        source.write_text(text, encoding="utf-8")
        doc = json.loads(scan(*compare, "--format", "json", code=code).stdout)
        Draft202012Validator(SCHEMA).validate(doc)
        summary = doc["summary"]
        assert summary["baseline"] == dict(zip(("new", "unchanged", "resolved"), counts))
        states = [d["baseline_state"] for d in doc["diagnostics"]]
        assert states.count("new") == counts[0] and states.count("unchanged") == counts[1]
        assert summary["offline_verified"] == (not states)
        assert Path("ci/base.json").read_bytes() == snapshot


def test_explicit_config_and_gate_overrides():
    scan("--write-baseline", "ci/base.json")
    Path("ci/rules.yaml").write_text("version: 1", encoding="utf-8")
    Path("ci/config.toml").write_text(
        'baseline="base.json"\nfail_on_new=true\nformat="sarif"\nsmt=true\nrules="rules.yaml"',
        encoding="utf-8",
    )
    args = ["--config", "ci/config.toml"]
    sarif = json.loads(scan(*args).stdout)["runs"][0]
    assert sarif["results"][0]["baselineState"] == "unchanged"
    assert sarif["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"] == {
        "uri": "lua/main.lua"
    }
    assert sarif["properties"]["privacy_status"] == "OFFLINE_VIOLATION"
    full = scan(*args, "--fail-on-violation", "--format", "json", "--no-smt", code=1)
    doc = json.loads(full.stdout)
    assert doc["summary"]["custom_rules"] and not doc["smt"]["enabled"]
    assert "**unchanged**" in scan(*args, "--format", "md").stdout
    assert "0 new, 1 unchanged" in scan(*args, "--format", "rich").stdout


def test_defaults_and_exclusions_apply_to_imports():
    Path("lua/lib.lua").write_text(BLOCKING, encoding="utf-8")
    Path("lua/main.lua").write_text("return require('lib')", encoding="utf-8")
    Path("pyproject.toml").write_text(
        '[tool.rimeguard]\nformat="json"\nexclude=["lib.lua"]\nfail_on_violation=true',
        encoding="utf-8",
    )
    for target in ("lua", "lua/main.lua"):
        summary = json.loads(scan(target=target, code=2).stdout)["summary"]
        assert summary["excluded_files"] == 1 and summary["modules"] == 1
        assert summary["privacy_status"] == "INCOMPLETE_SCAN"
        assert "lib" in str(summary["incomplete_reasons"])
    full = scan("--exclude", "other/", code=1)
    assert json.loads(full.stdout)["summary"]["modules"] == 2
    scan("--no-config", "--out", "report.sarif")
    assert json.loads(Path("report.sarif").read_text("utf-8"))["version"] == "2.1.0"
    scan("--exclude", "**/*.lua", code=2)


def test_no_silent_acceptance_of_incomplete_scans():
    scan("--write-baseline", "base.json")
    initial = Path("base.json").read_bytes()
    Path("lua/main.lua").write_text("return require('missing')", encoding="utf-8")
    result = scan("--baseline", "base.json", "--fail-on-new", "--format", "sarif", code=2)
    run = json.loads(result.stdout)["runs"][0]
    assert not run["invocations"][0]["executionSuccessful"]
    assert run["properties"]["baseline"]["resolved"] is None
    scan("--write-baseline", "base.json", code=2)
    assert Path("base.json").read_bytes() == initial


def test_new_low_severity_does_not_block():
    Path("lua/main.lua").write_text("return 1", encoding="utf-8")
    scan("--write-baseline", "base.json")
    Path("lua/main.lua").write_text(
        "local f = io.open('demo.txt', 'r'); return f:read('*a')", encoding="utf-8"
    )
    result = scan("--baseline", "base.json", "--fail-on-new", "--format", "json")
    doc = json.loads(result.stdout)
    assert doc["summary"]["baseline"]["new"] > 0
    assert all(d["severity"] not in ("HIGH", "CRITICAL") for d in doc["diagnostics"])


@pytest.mark.parametrize("args", [
    ["--fail-on-new"],
    ["--fail-on-new", "--fail-on-violation", "--baseline", "old.json"],
    ["--baseline", "old.json", "--out", "./old.json"],
    ["--baseline", "old.json", "--write-baseline", "old.json"],
    ["--write-baseline", "lua/main.lua"],
    ["--exclude", "../outside"],
    ["--baseline", "missing.json"],
    ["--baseline", "old.json"],
])
def test_invalid_inputs_preserve_previous_files(args):
    path = Path("old.json")
    path.write_bytes(b"not json")
    assert scan(*args, code=2).stderr
    assert path.read_bytes() == b"not json"
    assert Path("lua/main.lua").read_text("utf-8") == BLOCKING


@pytest.mark.parametrize("target", ["lua", "lua/main.lua"])
def test_excluded_local_module_cannot_be_assumed_absent(target):
    Path("lua/main.lua").write_text("return pcall(require, 'bit32')", encoding="utf-8")
    Path("lua/bit32.lua").write_text(BLOCKING, encoding="utf-8")
    result = scan("--exclude", "bit32.lua", "--assume-absent", "bit32", "--format", "json",
                  "--fail-on-violation", target=target, code=2)
    summary = json.loads(result.stdout)["summary"]
    assert not summary["assumed_absent"]
    assert "excluded" in str(summary["incomplete_reasons"])


def test_config_preserved_on_accidental_output():
    path = Path("rimeguard.toml")
    path.write_text("smt=true", encoding="utf-8")
    scan("--write-baseline", str(path), code=2)
    assert path.read_text("utf-8") == "smt=true"

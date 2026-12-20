"""Custom policies must never accidentally disable the bundled gate."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rimeguard.cli import app


def scan(tmp_path, policy, lua="os.execute('fixed')"):
    rules = tmp_path / "rules.yaml"
    script = tmp_path / "plugin.lua"
    rules.write_text(policy)
    script.write_text(lua)
    return CliRunner().invoke(app, [
        "scan", str(script), "--rules", str(rules), "--format", "json", "--fail-on-violation",
    ])


@pytest.mark.parametrize("policy", [
    "", "{}", "null", "taint: [invalid]", "taint: [", "version: 2", "sinks: {}",
    "taint: {}\ntaint: {}", "taint: {sinks: {exec: {functions: []}}}",
    "taint: {sinks: {exec: {severity: BAD}}}", "taint: {sinks: {exec: {always_alert: 0}}}",
    "taint: {sources: {X: [unknown:field]}}", "nil_nullable_apis: [false]",
    "taint: {sinks: {file_write: {whitelist_paths: ['']}}}",
])
def test_invalid_rules_stop_before_gate(tmp_path: Path, policy: str):
    result = scan(tmp_path, policy)
    assert result.exit_code == 2 and "Rules error" in result.output
    assert "OFFLINE_VERIFIED" not in result.output and "Traceback" not in result.output


@pytest.mark.parametrize("policy", [
    "nil_nullable_apis: [io.open]", "taint: {sources: {}}",
    "taint: {sinks: {exec: {functions: [custom]}}}",
])
def test_partial_rules_retain_default_privacy_checks(tmp_path: Path, policy: str):
    result = scan(tmp_path, policy)
    report = json.loads(result.stdout)
    assert result.exit_code == 1 and report["summary"]["custom_rules"]
    assert report["summary"]["privacy_status"] == "OFFLINE_VIOLATION"
    assert report["diagnostics"][0]["rule_id"] == "PRIV_EXEC"


@pytest.mark.parametrize(("kind", "api"), [("exec", "os.execute"), ("dynamic_exec", "load")])
def test_sink_overrides_apply_to_calls(tmp_path, kind, api):
    policy = f"taint: {{sinks: {{{kind}: {{severity: MEDIUM, always_alert: false}}}}}}"
    assert not json.loads(scan(tmp_path, policy, f"{api}('fixed')").stdout)["diagnostics"]
    result = scan(tmp_path, policy, f"return function(input) {api}(input) end")
    hits = [d for d in json.loads(result.stdout)["diagnostics"] if d["category"] == "PRIV"]
    assert [d["severity"] for d in hits] == ["MEDIUM"]


def test_separate_network_tainted_severity(tmp_path):
    result = scan(tmp_path, "taint: {sinks: {network: {severity: LOW, tainted_severity: HIGH}}}",
                  "local h=require('socket.http') return function(input) h.request(input) end")
    hits = {d["rule_id"]: d["severity"] for d in json.loads(result.stdout)["diagnostics"]}
    assert hits["PRIV_NETWORK_IMPORT"] == "LOW"
    assert hits["PRIV_NETWORK_EXFIL"] == "HIGH"

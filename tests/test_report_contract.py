"""Validate real CLI reports against the bundled, additive v1 contract."""

import json
from importlib.resources import files
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from rimeguard import __version__
from rimeguard.analysis.models import load_rules
from rimeguard.cli import app

SAMPLES = Path(__file__).resolve().parents[1] / "benchmarks/networked_plugins"
SCHEMA = json.loads(files("rimeguard.report").joinpath("scan-v1.schema.json").read_text("utf-8"))


@pytest.mark.parametrize(
    ("sample", "flags", "code"),
    [
        ("offline_whitelisted_logger.lua", [], 0),
        ("unchecked_reader.lua", [], 1),
        ("unchecked_reader.lua", ["--no-harness"], 2),
        ("", ["--smt"], 1),
    ],
)
def test_contract(sample, flags, code, tmp_path):
    Draft202012Validator.check_schema(SCHEMA)
    validator = Draft202012Validator(SCHEMA)
    out = tmp_path / "private_host" / "report.json"
    args = ["scan", str(SAMPLES / sample), "--format", "json", "--out", str(out), *flags]
    for gate in ([], ["--fail-on-violation"]):
        result = CliRunner().invoke(app, args + gate)
        assert result.exit_code == (code if gate else 0), result.output
        assert "private_host" not in result.output
        report = json.loads(out.read_text("utf-8"))
        validator.validate(report)
        assert report["tool_version"] == __version__
        assert report["rules_sha256"] == load_rules().sha256()
        assert validator.is_valid({**report, "future_field": True})
        assert not validator.is_valid({**report, "schema_version": 2})
        assert not validator.is_valid({**report, "rules_sha256": "bad"})
        if not sample:
            assert report["pruned_diagnostics"]
            del report["pruned_diagnostics"][0]["file"]
            assert not validator.is_valid(report)


def test_effective_rules_fingerprint(tmp_path):
    overlay = tmp_path / "policy.yaml"
    digests = []
    for policy in (
        "version: 1",
        "rime_entries: {hot_functions: [first, second]}",
        "# equivalent\nrime_entries:\n  hot_functions: [second, first]",
    ):
        overlay.write_text(policy, encoding="utf-8")
        result = CliRunner().invoke(app, [
            "scan", str(SAMPLES / "unchecked_reader.lua"), "--format", "json",
            "--rules", str(overlay),
        ])
        assert result.exit_code == 0
        report = json.loads(result.stdout)
        assert report["summary"]["custom_rules"]
        digests.append(report["rules_sha256"])
    assert digests[0] == load_rules().sha256()
    assert digests[0] != digests[1] == digests[2]

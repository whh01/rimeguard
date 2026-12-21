"""Portable SARIF paths, locations, baseline annotations and incomplete scans."""

import json
from urllib.parse import unquote

from rimeguard import __version__
from rimeguard.analysis.models import Category, Diagnostic, Severity
from rimeguard.frontend.parser import SourceSpan
from rimeguard.report.baseline import build_baseline
from rimeguard.report.reporter import ScanReport
from rimeguard.report.sarif import render_sarif


def test_sarif_results(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "lua"
    root.mkdir()
    path = root / "拼音 #%.lua"
    prefix = "local x = '拼😀'; "
    path.write_text(f"-- example\n{prefix}io.open(x)", encoding="utf-8")
    col = len(prefix.encode()) + 1
    span = SourceSpan(str(path), 2, col, 2, col + 2)
    findings = [
        Diagnostic("EXAMPLE", Category.PERF, severity, "message", "f", 0, 0, span)
        for severity in Severity
    ]
    report = ScanReport(str(root), 1, 1, True, diagnostics=findings, target_root=root)
    report.pruned_diagnostics.append(
        Diagnostic("DEAD", Category.PRIV, Severity.HIGH, "x", "f", 0, 1)
    )
    raw = render_sarif(report)
    assert str(tmp_path) not in raw and prefix not in raw
    doc = json.loads(raw)
    assert doc["version"] == "2.1.0"
    (run,) = doc["runs"]
    driver = run["tool"]["driver"]
    assert driver["name"] == "RimeGuard" and driver["version"] == __version__
    assert [rule["id"] for rule in driver["rules"]] == ["EXAMPLE"]
    assert run["columnKind"] == "utf16CodeUnits"
    assert run["invocations"][0]["executionSuccessful"]
    assert [r["level"] for r in run["results"]] == ["error", "error", "warning", "note", "note"]
    for item, finding in zip(run["results"], findings, strict=True):
        assert "baselineState" not in item and item["ruleIndex"] == 0
        assert item["partialFingerprints"]["rimeguard/1"] == report.fingerprint(finding)
        loc = item["locations"][0]["physicalLocation"]
        uri = loc["artifactLocation"]["uri"]
        assert "%20%23%25" in uri and unquote(uri) == f"lua/{path.name}"
        assert loc["region"] == {"startLine": 2, "startColumn": len(prefix) + 2}

    path = tmp_path / "baseline.json"
    report.baseline.write(path)
    report.baseline = build_baseline(report, path)
    compared = json.loads(render_sarif(report))["runs"][0]
    assert compared["properties"]["baseline"] == {"new": 0, "unchanged": 5, "resolved": 0}
    assert all(item["baselineState"] == "unchanged" for item in compared["results"])


def test_sarif_incomplete_and_missing_source(tmp_path):
    report = ScanReport(str(tmp_path), 1, 1, False, incomplete_reasons=["missing dependency"])
    report.target_root = tmp_path
    report.excluded_files = 3
    report.diagnostics = [
        Diagnostic("FAIL", Category.PRIV, Severity.HIGH, "bad", "f", 0, 0, span)
        for span in (None, SourceSpan(str(tmp_path / "missing.lua"), 4, 6, 4, 7))
    ]
    baseline = tmp_path / "empty.json"
    baseline.write_text('{"version":1, "fingerprints":[]}', encoding="utf-8")
    report.baseline = build_baseline(report, baseline)
    run = json.loads(render_sarif(report))["runs"][0]
    invocation = run["invocations"][0]
    assert not invocation["executionSuccessful"]
    assert invocation["toolExecutionNotifications"][0]["message"]["text"] == "missing dependency"
    assert run["properties"]["privacy_status"] == "INCOMPLETE_SCAN"
    assert run["properties"]["excluded_files"] == 3
    assert run["properties"]["baseline"] == {"new": 2, "unchanged": 0, "resolved": None}
    assert all(item["baselineState"] == "new" for item in run["results"])
    locations = [item["locations"] for item in run["results"]]
    assert [] in locations
    (loc,) = [ls[0]["physicalLocation"] for ls in locations if ls]
    assert loc == {"artifactLocation": {"uri": "missing.lua"}, "region": {"startLine": 4}}

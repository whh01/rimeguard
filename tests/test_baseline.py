"""Snapshot identity, multiplicity, validation and failure behavior."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from rimeguard.analysis.models import Category, Diagnostic, Severity
from rimeguard.frontend.parser import SourceSpan
from rimeguard.report.baseline import build_baseline
from rimeguard.report.reporter import ScanReport


def finding(file: Path, line: int = 1) -> Diagnostic:
    return Diagnostic(
        "PRIV_EXEC",
        Category.PRIV,
        Severity.HIGH,
        "External command",
        "mod::func",
        0,
        0,
        SourceSpan(str(file), line, 1, line, 18),
    )


def report(root: Path, *items: Diagnostic) -> ScanReport:
    return ScanReport(str(root), 1, 1, False, diagnostics=list(items), target_root=root)


def test_portable_snapshot_matches_by_content_and_multiplicity(tmp_path):
    path = tmp_path / "nested" / "baseline.json"
    a = tmp_path / "old" / "plugin.lua"
    b = tmp_path / "new" / "plugin.lua"
    for file in (a, b):
        file.parent.mkdir()
    a.write_bytes(b'os.execute("private payload")\n')
    b.write_bytes(b'-- comment\r\n  os.execute("private payload")\r\nos.execute("private payload")')
    first = finding(a)
    initial = report(a.parent, first)
    initial.pruned_diagnostics = [finding(a)]
    snapshot = build_baseline(initial)
    assert snapshot.summary is None and snapshot.state(first) is None
    snapshot.write(path)
    raw = path.read_text("utf-8")
    assert "private" not in raw and "plugin.lua" not in raw
    assert json.loads(raw) == {"version": 1, "fingerprints": [snapshot.fingerprint(first)]}

    original, extra = finding(b, 2), finding(b, 3)
    current = report(b.parent, extra, original)
    compared = build_baseline(current, path)
    assert compared.state(original) == "unchanged"
    assert compared.state(extra) == "new"
    assert compared.summary == {"new": 1, "unchanged": 1, "resolved": 0}
    compared.write(path)
    assert len(json.loads(path.read_text("utf-8"))["fingerprints"]) == 2
    reduced = build_baseline(report(b.parent, extra), path)
    assert reduced.summary == {"new": 0, "unchanged": 1, "resolved": 1}


def test_distinct_findings_and_multiline_changes_are_new(tmp_path):
    source = tmp_path / "plugin.lua"
    other = tmp_path / "sub" / source.name
    other.parent.mkdir()
    for file in (source, other):
        file.write_bytes(b"os.execute(\n  input)\n")
    d = finding(source)
    d.span = replace(d.span, end_line=2)
    old = report(tmp_path, d)
    path = tmp_path / "baseline.json"
    build_baseline(old).write(path)
    changed = [
        replace(d, rule_id="OTHER"),
        replace(d, severity=Severity.CRITICAL),
        replace(d, qfunc_id="mod::other"),
        replace(d, span=replace(d.span, file=str(other))),
    ]
    result = build_baseline(report(tmp_path, *changed), path)
    assert result.summary == {"new": 4, "unchanged": 0, "resolved": 1}
    source.write_bytes(b"os.execute(\n  other)\n")
    assert build_baseline(old, path).state(d) == "new"


def test_incomplete_and_missing_source_preserve_snapshot(tmp_path):
    path = tmp_path / "baseline.json"
    file = tmp_path / "plugin.lua"
    file.write_bytes(b"os.execute(input)")
    d = finding(file)
    build_baseline(report(tmp_path, d)).write(path)
    initial = path.read_bytes()
    incomplete = report(tmp_path)
    incomplete.incomplete_reasons = ["missing module"]
    result = build_baseline(incomplete, path)
    assert result.summary["resolved"] is None
    with pytest.raises(ValueError, match="incomplete"):
        result.write(path)

    file.unlink()
    result = build_baseline(report(tmp_path, d), path)
    assert result.state(d) == "new"
    with pytest.raises(ValueError, match="location"):
        result.write(path)
    assert path.read_bytes() == initial


@pytest.mark.parametrize(
    "text",
    [
        "bad",
        "[]",
        "{}",
        '{"version":true,"fingerprints":[]}',
        '{"version":1,"fingerprints":[1]}',
        '{"version":1,"fingerprints":["bad"]}',
        '{"version":1,"fingerprints":{},"extra":1}',
        '{"version":2,"fingerprints":[]}',
        '{"version":1,"version":1,"fingerprints":[]}',
    ],
)
def test_invalid_baseline_rejected(tmp_path, text):
    path = tmp_path / "baseline.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        build_baseline(report(tmp_path), path)


def test_failed_replace_removes_scratch_file(tmp_path):
    path = tmp_path / "directory"
    path.mkdir()
    with pytest.raises(OSError):
        build_baseline(report(tmp_path)).write(path)
    assert list(tmp_path.iterdir()) == [path]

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
    data = json.loads(raw)
    assert data["version"] == 2
    assert data["fingerprints"] == [snapshot.fingerprint(first)]
    assert data["context"]["rules_sha256"] == initial.rules_sha256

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


def test_failed_replace_removes_scratch_file(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    path.write_bytes(b"previous")

    def fail_replace(self, dest):
        assert self.exists() and dest == path
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        build_baseline(report(tmp_path)).write(path)
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == b"previous"


def test_v1_read_preserves_matching_and_upgrades_on_explicit_write(tmp_path):
    file = tmp_path / "example.lua"
    file.write_bytes(b"os.execute(input)")
    d = finding(file)
    current = report(tmp_path, d)
    key = build_baseline(current).fingerprint(d)
    path = tmp_path / "baseline.json"
    old = json.dumps({"version": 1, "fingerprints": [key]})
    path.write_text(old, encoding="utf-8")
    result = build_baseline(current, path)
    assert "v1" in result.warning and result.state(d) == "unchanged"
    assert path.read_text("utf-8") == old
    result.write(path)
    assert build_baseline(current, path).warning is None


def test_context_is_portable_and_reports_changed_options(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    old, new = tmp_path / "a", tmp_path / "b"
    for root in old, new:
        (root / "lua").mkdir(parents=True)
    monkeypatch.chdir(old)
    build_baseline(
        report(Path("lua")), assume_absent=["private"], exclude=["vendor", "secret"]
    ).write(path)
    raw = path.read_text("utf-8")
    assert not any(item in raw for item in (str(tmp_path), "private", "vendor", "secret"))
    monkeypatch.chdir(new)
    current = report(new / "lua")
    same = build_baseline(
        current, path, assume_absent=["private"], exclude=["secret", "vendor", "secret"]
    )
    assert same.warning is None
    changed = build_baseline(
        replace(current, target=str(new), rules_sha256="a" * 64, smt_enabled=True),
        path,
        harness=False,
        branch_refinement=False,
        lazy_load_exemption=False,
    )
    for field in (
        "rules",
        "smt",
        "target",
        "exclude",
        "harness",
        "branch_refinement",
        "lazy_load_exemption",
        "assume_absent",
    ):
        assert field in changed.warning


@pytest.mark.parametrize("change", [{"harness": 1}, {"rules_sha256": "bad"}, {"unknown": True}])
def test_invalid_context_rejected(tmp_path, change):
    path = tmp_path / "base.json"
    current = report(tmp_path)
    build_baseline(current).write(path)
    data = json.loads(path.read_bytes())
    data["context"].update(change)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="context"):
        build_baseline(current, path)


def test_context_warning_in_all_reports(tmp_path):
    from rimeguard.report.reporter import render_json, render_markdown
    from rimeguard.report.sarif import render_sarif

    path = tmp_path / "base.json"
    current = report(tmp_path)
    build_baseline(current).write(path)
    current.baseline = build_baseline(current, path, harness=False)
    warning = current.baseline.warning
    assert "harness" in warning
    assert warning in render_markdown(current)
    assert warning in current.scope_notes()
    assert warning == json.loads(render_json(current))["summary"]["baseline_warning"]
    run = json.loads(render_sarif(current))["runs"][0]
    assert warning == run["properties"]["baseline_warning"]


def test_cli_context_effective_defaults_and_overrides(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from rimeguard.cli import app

    monkeypatch.chdir(tmp_path)
    Path("sample.lua").write_text('load("return 1")', encoding="utf-8")
    Path("rimeguard.toml").write_text(
        'branch_refinement = false\nexclude = ["private/"]\nassume_absent = ["secret"]\n',
        encoding="utf-8",
    )
    args = ["scan", "sample.lua", "--format", "json"]
    runner = CliRunner()
    written = runner.invoke(app, [*args, "--write-baseline", "base.json"])
    assert written.exit_code == 0, written.output
    context = json.loads(Path("base.json").read_bytes())["context"]
    assert context["branch_refinement"] is False
    args.extend(["--baseline", "base.json", "--fail-on-new"])
    same = runner.invoke(app, args)
    assert same.exit_code == 0 and not same.stderr
    assert "baseline_warning" not in json.loads(same.stdout)["summary"]
    changed = runner.invoke(app, [*args, "--no-config", "--smt", "--no-lazy-load-exemption"])
    assert changed.exit_code == 0
    incomplete = runner.invoke(app, [*args, "--no-harness"])
    assert incomplete.exit_code == 2 and "harness" in incomplete.stderr
    warning = json.loads(changed.stdout)["summary"]["baseline_warning"]
    assert warning == changed.stderr.strip()
    for key in (
        "exclude",
        "assume_absent",
        "smt",
        "branch_refinement",
        "lazy_load_exemption",
    ):
        assert key in warning

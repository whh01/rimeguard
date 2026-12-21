"""SARIF 2.1.0 export for local viewers and GitHub code scanning."""

import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from rimeguard import __version__
from rimeguard.analysis.models import Diagnostic, Severity
from rimeguard.report.reporter import ScanReport

_LEVEL = {
    Severity.CRITICAL: "error",
    Severity.HIGH: "error",
    Severity.MEDIUM: "warning",
    Severity.LOW: "note",
    Severity.INFO: "note",
}


def render_sarif(report: ScanReport) -> str:
    """Emit all live findings, including INFO and unchanged results."""
    cwd = Path.cwd().resolve()

    @lru_cache(maxsize=2)
    def lines(path: Path) -> list[bytes]:
        return path.read_bytes().split(b"\n")

    def locations(d: Diagnostic) -> list[dict]:
        if not d.file or d.file.startswith("<"):
            return []
        path = Path(d.file)
        # Scanning lua/ from the checkout should link to lua/sub/file.lua.
        try:
            relative = path.resolve().relative_to(cwd).as_posix()
        except ValueError:
            relative = report.display_path(d.file)
        physical = {"artifactLocation": {"uri": quote(relative)}}
        if d.line > 0:
            region = {"startLine": d.line}
            if d.col > 0:
                try:
                    # Tree-sitter columns count UTF-8 bytes, SARIF counts UTF-16 units here.
                    line = lines(path)[d.line - 1]
                    if d.col <= len(line) + 1:
                        prefix = line[: d.col - 1].decode("utf-8")
                        region["startColumn"] = 1 + len(prefix.encode("utf-16-le")) // 2
                except (OSError, IndexError, UnicodeError):
                    # A missing, edited or non-UTF-8 file still has a known line number.
                    pass
            physical["region"] = region
        return [{"physicalLocation": physical}]

    findings = report.sorted_diagnostics(include_info=True)
    ids = sorted({d.rule_id for d in findings})
    indices = {rule: i for i, rule in enumerate(ids)}
    driver = {
        "name": "RimeGuard",
        "version": __version__,
        "informationUri": "https://github.com/whh01/rimeguard",
        "rules": [
            {"id": rule, "shortDescription": {"text": rule.replace("_", " ")}} for rule in ids
        ],
    }
    results = []
    for d in findings:
        result = {
            "ruleId": d.rule_id,
            "ruleIndex": indices[d.rule_id],
            "level": _LEVEL[d.severity],
            "message": {"text": d.message},
            "locations": locations(d),
            "partialFingerprints": {"rimeguard/1": report.fingerprint(d)},
            "properties": {
                "severity": d.severity.value,
                "category": d.category.value,
                "smt_status": d.smt_status,
            },
        }
        state = report.baseline_state(d)
        if state is not None:
            result["baselineState"] = state
        results.append(result)

    properties = {
        "complete": report.is_complete,
        "privacy_status": report.privacy_status,
        "rules_sha256": report.rules_sha256,
        "assumed_absent": report.assumed_absent,
        "excluded_files": report.excluded_files,
        "incomplete_reasons": report.incomplete_reasons,
    }
    if report.baseline_summary is not None:
        properties["baseline"] = report.baseline_summary
    if report.baseline and report.baseline.warning:
        properties["baseline_warning"] = report.baseline.warning
    run = {
        "tool": {"driver": driver},
        "columnKind": "utf16CodeUnits",
        "invocations": [
            {
                "executionSuccessful": report.is_complete,
                "toolExecutionNotifications": [
                    {"level": "error", "message": {"text": reason}}
                    for reason in report.incomplete_reasons
                ],
            }
        ],
        "properties": properties,
        "results": results,
    }
    document = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [run],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"

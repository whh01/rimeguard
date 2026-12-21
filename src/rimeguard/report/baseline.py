"""Portable snapshots of current findings, independent of absolute paths and line numbers."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rimeguard.analysis.models import Diagnostic
    from rimeguard.report.reporter import ScanReport


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate baseline field")
    return result


def _load(path: Path) -> Counter[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid baseline JSON") from exc
    if (
        not isinstance(data, dict)
        or data.keys() != {"version", "fingerprints"}
        or type(data["version"]) is not int
        or data["version"] != 1
        or not isinstance(data["fingerprints"], list)
        or not all(
            isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key)
            for key in data["fingerprints"]
        )
    ):
        raise ValueError("Expected a RimeGuard v1 baseline with SHA-256 fingerprints")
    return Counter(data["fingerprints"])


@dataclass
class BaselineResult:
    """One comparison per report. Only surviving diagnostics participate."""

    _fingerprints: dict[int, str]
    _states: dict[int, str]
    summary: dict[str, int | None] | None
    _complete: bool
    _located: bool

    def fingerprint(self, d: Diagnostic) -> str:
        return self._fingerprints[id(d)]

    def state(self, d: Diagnostic) -> str | None:
        return self._states.get(id(d))

    def write(self, path: Path) -> None:
        if not self._complete:
            raise ValueError("Cannot save a baseline from an incomplete scan")
        if not self._located:
            raise ValueError("Cannot save a baseline with missing source locations")
        data = {"version": 1, "fingerprints": sorted(self._fingerprints.values())}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                tmp = Path(handle.name)
                handle.write((json.dumps(data, indent=2) + "\n").encode("utf-8"))
            tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)


def build_baseline(report: ScanReport, path: Path | None = None) -> BaselineResult:
    """Consume old fingerprints once each, including duplicate occurrences and INFOs."""
    remaining = _load(path) if path is not None else Counter()
    fingerprints = {}
    states = {}

    @lru_cache(maxsize=2)
    def source_lines(filename: str) -> list[bytes]:
        source = Path(filename)
        try:
            return source.read_bytes().split(b"\n") if source.is_file() else []
        except OSError:
            return []

    located = True
    unchanged = 0
    for d in report.sorted_diagnostics(include_info=True):
        lines = source_lines(d.file) if d.span else []
        end = d.span.end_line if d.span else 0
        valid = 1 <= d.line <= end <= len(lines)
        located &= valid
        identity = (
            report.display_path(d.file),
            d.rule_id,
            d.category,
            d.severity,
            d.qfunc_id,
            d.message,
        )
        digest = sha256(json.dumps(identity, separators=(",", ":")).encode())
        # Preserve whitespace inside literals, including multi-line calls. Omit absolute
        # line numbers, generated temporary IDs, SMT witnesses and the host checkout.
        if valid:
            digest.update(
                b"\n".join(line.rstrip(b"\r") for line in lines[d.line - 1 : end]).strip()
            )
        key = digest.hexdigest()
        fingerprints[id(d)] = key
        if path is not None:
            if valid and remaining[key]:
                states[id(d)] = "unchanged"
                remaining[key] -= 1
                unchanged += 1
            else:
                states[id(d)] = "new"
    summary = None
    if path is not None:
        summary = {
            "new": len(states) - unchanged,
            "unchanged": unchanged,
            "resolved": remaining.total() if report.is_complete else None,
        }
    return BaselineResult(fingerprints, states, summary, report.is_complete, located)

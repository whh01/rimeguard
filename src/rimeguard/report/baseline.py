"""Portable snapshots of current findings, independent of absolute paths and line numbers."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from rimeguard.report.output import atomic_write

if TYPE_CHECKING:
    from rimeguard.analysis.models import Diagnostic
    from rimeguard.report.reporter import ScanReport


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate baseline field")
    return result


def _digest(value: object) -> str:
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _scope(target: str) -> str:
    # Relative to the invocation directory so moving the checkout preserves identity.
    path = Path(target).resolve()
    try:
        name = path.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        name = path.as_posix()
    return _digest(("file" if path.is_file() else "directory", name))


def _load(path: Path, context: dict[str, str | bool]) -> tuple[Counter[str], str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid baseline JSON") from exc
    if (
        not isinstance(data, dict)
        or not {"version", "fingerprints"} <= data.keys()
        or type(data["version"]) is not int
        or data["version"] not in (1, 2)
        or data.keys()
        != (
            {"version", "fingerprints", "context"}
            if data["version"] == 2
            else {"version", "fingerprints"}
        )
        or not isinstance(data["fingerprints"], list)
        or not all(
            isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key)
            for key in data["fingerprints"]
        )
    ):
        raise ValueError("Expected a RimeGuard v1 or v2 baseline with SHA-256 fingerprints")
    counts = Counter(data["fingerprints"])
    if data["version"] == 1:
        return counts, "Baseline warning: v1 has no scan context. Review before updating."
    saved = data["context"]
    if not isinstance(saved, dict) or saved.keys() != context.keys():
        raise ValueError("Invalid baseline context")
    changed = []
    for key, current in context.items():
        old = saved[key]
        if type(old) is not type(current) or (
            isinstance(old, str) and not re.fullmatch("[0-9a-f]{64}", old)
        ):
            raise ValueError(f"Invalid baseline context field: {key}")
        if old != current:
            changed.append(key.removesuffix("_sha256"))
    if changed:
        return counts, f"Baseline warning: changed {', '.join(changed)}. Review comparability."
    return counts, None


@dataclass
class BaselineResult:
    """One comparison per report. Only surviving diagnostics participate."""

    _fingerprints: dict[int, str]
    _states: dict[int, str]
    summary: dict[str, int | None] | None
    _complete: bool
    _located: bool
    _context: dict[str, str | bool]
    warning: str | None

    def fingerprint(self, d: Diagnostic) -> str:
        return self._fingerprints[id(d)]

    def state(self, d: Diagnostic) -> str | None:
        return self._states.get(id(d))

    def write(self, path: Path) -> None:
        if not self._complete:
            raise ValueError("Cannot save a baseline from an incomplete scan")
        if not self._located:
            raise ValueError("Cannot save a baseline with missing source locations")
        data = {
            "version": 2,
            "context": self._context,
            "fingerprints": sorted(self._fingerprints.values()),
        }
        atomic_write(path, json.dumps(data, indent=2) + "\n")


def build_baseline(
    report: ScanReport,
    path: Path | None = None,
    *,
    harness: bool = True,
    branch_refinement: bool = True,
    lazy_load_exemption: bool = True,
    assume_absent: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> BaselineResult:
    """Consume old fingerprints once each, including duplicate occurrences and INFOs."""
    context = {
        "rules_sha256": report.rules_sha256,
        "smt": report.smt_enabled,
        "harness": harness,
        "branch_refinement": branch_refinement,
        "lazy_load_exemption": lazy_load_exemption,
        "assume_absent_sha256": _digest(sorted(set(assume_absent))),
        "exclude_sha256": _digest(sorted(set(exclude))),
        "target_sha256": _scope(report.target),
    }
    remaining, warning = _load(path, context) if path is not None else (Counter(), None)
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
    return BaselineResult(
        fingerprints, states, summary, report.is_complete, located, context, warning
    )

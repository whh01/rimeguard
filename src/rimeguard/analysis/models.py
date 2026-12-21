"""Shared diagnostic models and YAML rule configuration loader."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from rimeguard.frontend.parser import SourceSpan


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class Category(str, Enum):
    PRIV = "PRIV"
    NIL = "NIL"
    PERF = "PERF"


@dataclass
class Diagnostic:
    """Single static analysis finding with source location, trace, and optional SMT status."""

    rule_id: str
    category: Category
    severity: Severity
    message: str
    qfunc_id: str
    block_id: int
    inst_idx: int
    span: SourceSpan | None = None
    trace: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    smt_status: str = "NOT_CHECKED"
    witness: dict[str, Any] | None = None

    @property
    def file(self) -> str:
        return self.span.file if self.span else "<unknown>"

    @property
    def line(self) -> int:
        return self.span.start_line if self.span else 0

    @property
    def col(self) -> int:
        return self.span.start_col if self.span else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "category": self.category.value,
            "severity": self.severity.value,
            "message": self.message,
            "file": self.file,
            "line": self.line,
            "col": self.col,
            "function": self.qfunc_id,
            "trace": self.trace,
            "tags": self.tags,
            "smt_status": self.smt_status,
            "witness": self.witness,
        }


def is_offline_verified(diagnostics: list[Diagnostic], incomplete_reasons: list[str]) -> bool:
    """Return whether a complete scan has no blocking privacy diagnostics."""
    return not incomplete_reasons and not any(
        d.category is Category.PRIV and d.severity in (Severity.CRITICAL, Severity.HIGH)
        for d in diagnostics
    )


def _default_sources() -> dict[str, list[str]]:
    return {
        "INPUT": ["param:input", "field:context.input", "method:get_preedit", "method:get_script_text"],
        "COMMIT": ["method:get_commit_text", "callback:commit_notifier"],
        "CANDIDATE": ["method:iter", "field:cand.text", "field:cand.comment"],
        "NOTE_FILE": ["call:io.open:read"],
    }


@dataclass
class RuleConfig:
    """Parsed rule set loaded from `rules/rime_default.yaml` (or custom YAML)."""

    hot_functions: set[str] = field(default_factory=lambda: {"func"})
    cold_functions: set[str] = field(default_factory=lambda: {"init", "fini"})
    event_registrars: set[str] = field(default_factory=lambda: {"connect"})

    taint_sources: dict[str, list[str]] = field(default_factory=_default_sources)
    network_severity: Severity = Severity.HIGH
    network_tainted_severity: Severity = Severity.CRITICAL
    exec_severity: Severity = Severity.CRITICAL
    exec_always_alert: bool = True
    dynamic_severity: Severity = Severity.HIGH
    dynamic_tainted_severity: Severity = Severity.CRITICAL
    dynamic_always_alert: bool = True
    file_write_severity: Severity = Severity.HIGH
    network_modules: set[str] = field(default_factory=set)
    network_functions: set[str] = field(default_factory=set)
    exec_functions: set[str] = field(default_factory=set)
    dynamic_exec_modules: set[str] = field(default_factory=set)
    dynamic_exec_functions: set[str] = field(default_factory=set)
    file_write_functions: set[str] = field(default_factory=set)
    file_write_whitelist: list[str] = field(default_factory=list)
    sanitizers: set[str] = field(default_factory=set)

    nil_nullable_apis: set[str] = field(default_factory=set)

    hotpath_blocking_ops: set[str] = field(default_factory=set)
    streaming_iterators: set[str] = field(default_factory=lambda: {"iter"})
    yield_functions: set[str] = field(default_factory=lambda: {"yield"})

    def sha256(self) -> str:
        """Fingerprint the merged policy, independent of YAML formatting and set order."""
        canonical = json.dumps(asdict(self), sort_keys=True, default=sorted, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def default_rules_path() -> Path:
    """Locate bundled `rime_default.yaml` (wheel package data first, then repo root)."""
    pkg_rules = Path(__file__).resolve().parents[1] / "rules" / "rime_default.yaml"
    if pkg_rules.exists():
        return pkg_rules
    return Path(__file__).resolve().parents[3] / "rules" / "rime_default.yaml"


class _RulesLoader(yaml.SafeLoader):
    """Reject duplicate keys instead of silently dropping a policy section."""

    def construct_mapping(self, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node)
            if not isinstance(key, str) or not key.strip():
                raise ValueError("Expected non-empty string keys")
            if key in keys:
                raise ValueError(f"Duplicate rule key {key!r}")
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


def _read_policy(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Rules file not found: {path}")
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_RulesLoader)
    except (yaml.YAMLError, RecursionError, OverflowError, TypeError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ValueError(f"Invalid YAML{where}") from exc
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Expected a non-empty YAML mapping")
    return raw


def _merge_policy(base: dict, patch: dict, prefix: str = "") -> None:
    """Validate leaf types and extend detection lists without erasing baseline coverage."""
    for key, value in patch.items():
        name = f"{prefix}.{key}" if prefix else key
        if prefix == "taint.sources":
            base.setdefault(key, [])
        if key not in base:
            raise ValueError(f"Unknown rule {name}")
        current = base[key]
        if type(value) is not type(current):
            raise ValueError(f"{name} must be a {type(current).__name__}")
        if isinstance(current, dict):
            _merge_policy(current, value, name)
            if "tainted_severity" in current and "severity" in value and "tainted_severity" not in value:
                current["tainted_severity"] = current["severity"]
        elif isinstance(current, list):
            if any(not isinstance(v, str) or not v.strip() or v != v.strip() for v in value):
                raise ValueError(f"{name} requires non-empty strings without surrounding whitespace")
            if name in {"taint.sanitizers.functions", "taint.sinks.file_write.whitelist_paths"}:
                base[key] = value
                continue
            if not value:
                raise ValueError(f"{name} cannot be empty")
            if (
                name in {"rime_entries.cold_functions", "rime_entries.event_registrars"}
                and set(value) != set(current)
            ):
                raise ValueError(f"{name} is fixed by the Rime lifecycle harness")
            if name == "taint.sinks.file_write.functions":
                for method in value:
                    owner, _, field_name = method.partition(":")
                    if owner not in {"file", "io.open"} or not field_name.isidentifier():
                        raise ValueError(f"{name} expects file:method or io.open:method")
            if prefix == "taint.sources":
                for source in value:
                    kind, _, target = source.partition(":")
                    if not target or kind not in {"param", "field", "method", "call", "callback"}:
                        raise ValueError(f"Invalid source selector in {name}")
            base[key] = list(dict.fromkeys([*current, *value]))
        elif name == "version" and value != 1:
            raise ValueError("Only rules version 1 is supported")
        elif key in {"severity", "tainted_severity"}:
            base[key] = Severity(value).value
        else:
            base[key] = value


def load_rules(path: Path | None = None) -> RuleConfig:
    """Load bundled rules and optionally apply a validated overlay."""
    raw = _read_policy(default_rules_path())
    try:
        return _build_rules(raw, path)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Incomplete or invalid bundled rules") from exc


def _build_rules(raw: dict, path: Path | None) -> RuleConfig:
    if raw.get("version") != 1:
        raise ValueError("Unsupported bundled rules version")
    if path is not None:
        _merge_policy(raw, _read_policy(path))
    entries = raw["rime_entries"]
    taint = raw["taint"]
    sinks = taint["sinks"]
    hotpath = raw["hotpath"]
    network = sinks["network"]
    command = sinks["exec"]
    dynamic = sinks["dynamic_exec"]
    write = sinks["file_write"]
    return RuleConfig(
        hot_functions=set(entries["hot_functions"]),
        cold_functions=set(entries["cold_functions"]),
        event_registrars=set(entries["event_registrars"]),
        taint_sources=taint["sources"],
        network_severity=Severity(network["severity"]),
        network_tainted_severity=Severity(network["tainted_severity"]),
        network_modules=set(network["modules"]),
        network_functions=set(network["functions"]),
        exec_severity=Severity(command["severity"]),
        exec_always_alert=command["always_alert"],
        exec_functions=set(command["functions"]),
        dynamic_severity=Severity(dynamic["severity"]),
        dynamic_tainted_severity=Severity(dynamic["tainted_severity"]),
        dynamic_always_alert=dynamic["always_alert"],
        dynamic_exec_modules=set(dynamic["modules"]),
        dynamic_exec_functions=set(dynamic["functions"]),
        file_write_severity=Severity(write["severity"]),
        file_write_functions=set(write["functions"]),
        file_write_whitelist=write["whitelist_paths"],
        sanitizers=set(taint["sanitizers"]["functions"]),
        nil_nullable_apis=set(raw["nil_nullable_apis"]),
        hotpath_blocking_ops=set(hotpath["blocking_ops"]),
        streaming_iterators=set(hotpath["streaming_iterators"]),
        yield_functions=set(hotpath["yield_functions"]),
    )

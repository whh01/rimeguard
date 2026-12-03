"""Shared diagnostic models and YAML rule configuration loader."""

from __future__ import annotations

from dataclasses import dataclass, field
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


def default_rules_path() -> Path:
    """Locate bundled `rime_default.yaml` (wheel package data first, then repo root)."""
    pkg_rules = Path(__file__).resolve().parents[1] / "rules" / "rime_default.yaml"
    if pkg_rules.exists():
        return pkg_rules
    return Path(__file__).resolve().parents[3] / "rules" / "rime_default.yaml"


def load_rules(path: Path | None = None) -> RuleConfig:
    """Load a RuleConfig from YAML.

    If an explicit `path` is provided and does not exist, raises FileNotFoundError
    instead of silently falling back to defaults.
    """
    if path is not None:
        if not path.is_file():
            raise FileNotFoundError(f"Rules file not found: {path}")
        rules_file = path
    else:
        rules_file = default_rules_path()
        if not rules_file.is_file():
            return RuleConfig(
                network_modules={"socket", "socket.http", "http", "luasocket", "curl"},
                network_functions={"http.request", "socket.connect", "socket.tcp"},
                exec_functions={"os.execute", "io.popen"},
                dynamic_exec_modules={"ffi"},
                dynamic_exec_functions={"load", "loadstring", "dofile", "loadfile", "package.loadlib"},
                file_write_functions={"io.open:write", "file:write"},
                file_write_whitelist=["rime.log", "user_dict"],
                nil_nullable_apis={
                    "io.open",
                    "string.match",
                    "string.find",
                    "match",
                    "find",
                    "tonumber",
                    "load",
                    "loadstring",
                    "loadfile",
                    "os.getenv",
                    "get_selected_candidate",
                    "get_selected_segment",
                    "get_string",
                    "get_int",
                    "get_bool",
                    "get_double",
                    "get_list",
                    "get_map",
                    "back",
                },
                hotpath_blocking_ops={"io.open", "io.lines", "os.execute", "io.popen", "file:read"},
            )

    raw = yaml.safe_load(rules_file.read_text(encoding="utf-8")) or {}
    entries = raw.get("rime_entries", {})
    taint = raw.get("taint", {})
    sinks = taint.get("sinks", {})
    hotpath = raw.get("hotpath", {})

    return RuleConfig(
        hot_functions=set(entries.get("hot_functions", ["func"])),
        cold_functions=set(entries.get("cold_functions", ["init", "fini"])),
        event_registrars=set(entries.get("event_registrars", ["connect"])),
        taint_sources=dict(taint["sources"]) if "sources" in taint else _default_sources(),
        network_modules=set(sinks.get("network", {}).get("modules", [])),
        network_functions=set(sinks.get("network", {}).get("functions", [])),
        exec_functions=set(sinks.get("exec", {}).get("functions", [])),
        dynamic_exec_modules=set(sinks.get("dynamic_exec", {}).get("modules", [])),
        dynamic_exec_functions=set(sinks.get("dynamic_exec", {}).get("functions", [])),
        file_write_functions=set(sinks.get("file_write", {}).get("functions", [])),
        file_write_whitelist=list(sinks.get("file_write", {}).get("whitelist_paths", [])),
        sanitizers=set(taint.get("sanitizers", {}).get("functions", [])),
        nil_nullable_apis=set(raw.get("nil_nullable_apis", [])),
        hotpath_blocking_ops=set(hotpath.get("blocking_ops", [])),
        streaming_iterators=set(hotpath.get("streaming_iterators", ["iter"])),
        yield_functions=set(hotpath.get("yield_functions", ["yield"])),
    )

"""Rich terminal, JSON, and Markdown+Mermaid reporters for RimeGuard scan results."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table

from rimeguard import __version__
from rimeguard.analysis.models import Category, Diagnostic, Severity, load_rules
from rimeguard.analysis.smt_refiner import SMTStats
from rimeguard.report.baseline import BaselineResult, build_baseline

SEVERITY_ORDER: dict[Severity, int] = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
    Severity.INFO: 4,
}

SEVERITY_STYLE: dict[Severity, str] = {
    Severity.CRITICAL: "bold red",
    Severity.HIGH: "red",
    Severity.MEDIUM: "yellow",
    Severity.LOW: "cyan",
    Severity.INFO: "dim",
}


@dataclass
class ScanReport:
    """Complete scan output bundle consumed by Rich, JSON, and Markdown reporters."""

    target: str
    modules_count: int
    functions_count: int
    offline_verified: bool
    diagnostics: list[Diagnostic] = field(default_factory=list)
    pruned_diagnostics: list[Diagnostic] = field(default_factory=list)
    smt_enabled: bool = False
    smt_stats: SMTStats = field(default_factory=SMTStats)
    elapsed_ms: float = 0.0
    require_edges: dict[str, set[str]] = field(default_factory=dict)
    incomplete_reasons: list[str] = field(default_factory=list)
    assumed_absent: list[str] = field(default_factory=list)
    custom_rules: bool = False
    target_root: Path | None = None
    rules_sha256: str = field(default_factory=lambda: load_rules().sha256())

    excluded_files: int = 0
    baseline: BaselineResult | None = None

    def fingerprint(self, d: Diagnostic) -> str:
        if self.baseline is None:
            self.baseline = build_baseline(self)
        return self.baseline.fingerprint(d)

    def baseline_state(self, d: Diagnostic) -> str | None:
        return self.baseline.state(d) if self.baseline else None

    @property
    def baseline_summary(self) -> dict[str, int | None] | None:
        return self.baseline.summary if self.baseline else None

    def scope_notes(self) -> list[str]:
        notes = []
        if self.excluded_files:
            notes.append(f"Excluded Lua files: {self.excluded_files}")
        if self.baseline and self.baseline.warning:
            notes.append(self.baseline.warning)
        if counts := self.baseline_summary:
            resolved = counts["resolved"] if self.is_complete else "unknown"
            notes.append(
                f"Baseline: {counts['new']} new, {counts['unchanged']} unchanged, "
                f"{resolved} resolved"
            )
        return notes

    @property
    def display_target(self) -> str:
        """Keep ordinary relative targets, omitting host-specific parent directories."""
        path = Path(self.target)
        if path.anchor or ".." in path.parts:
            return path.name if path.name not in {"", ".."} else "."
        return path.as_posix()

    def display_path(self, file_path: str) -> str:
        """Format a diagnostic file path relative to the scan root without leaking host paths."""
        if not file_path or file_path.startswith("<"):
            return file_path
        path = Path(file_path)
        root: Path | None = None
        if self.target_root is not None:
            root = self.target_root.resolve()
        elif self.target:
            target_path = Path(self.target)
            if target_path.exists():
                resolved_target = target_path.resolve()
                root = resolved_target if resolved_target.is_dir() else resolved_target.parent
        if root is not None:
            try:
                return path.resolve().relative_to(root).as_posix()
            except ValueError:
                # A symlink can resolve outside the scan root, even inside the cwd.
                return path.name
        if path.is_absolute():
            try:
                return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
            except ValueError:
                return path.name
        return path.as_posix()

    @property
    def is_complete(self) -> bool:
        return len(self.incomplete_reasons) == 0

    @property
    def privacy_status(self) -> str:
        if not self.is_complete:
            return "INCOMPLETE_SCAN"
        return "OFFLINE_VERIFIED" if self.offline_verified else "OFFLINE_VIOLATION"

    def sorted_diagnostics(self, *, include_info: bool = False) -> list[Diagnostic]:
        items = [
            d for d in self.diagnostics if include_info or d.severity is not Severity.INFO
        ]
        return sorted(
            items,
            key=lambda d: (SEVERITY_ORDER[d.severity], d.category.value, d.file, d.line, d.rule_id),
        )

    def counts_by_category(self) -> dict[str, int]:
        return {
            "PRIV": sum(1 for d in self.diagnostics if d.category is Category.PRIV),
            "NIL": sum(1 for d in self.diagnostics if d.category is Category.NIL),
            "PERF": sum(1 for d in self.diagnostics if d.category is Category.PERF),
        }

    def has_blocking_violations(self, *, new_only: bool = False) -> bool:
        """Return True if scan is incomplete or any CRITICAL/HIGH diagnostic exists."""
        if not self.is_complete:
            return True
        return any(
            d.severity in (Severity.CRITICAL, Severity.HIGH)
            and (not new_only or self.baseline_state(d) != "unchanged")
            for d in self.diagnostics
        )

    def to_dict(self) -> dict[str, Any]:
        cats = self.counts_by_category()
        return {
            "schema_version": 1,
            "tool_version": __version__,
            "rules_sha256": self.rules_sha256,
            "summary": {
                "target": self.display_target,
                "excluded_files": self.excluded_files,
                **({"baseline": self.baseline_summary} if self.baseline_summary else {}),
                **({"baseline_warning": self.baseline.warning}
                   if self.baseline and self.baseline.warning else {}),
                "modules": self.modules_count,
                "functions": self.functions_count,
                "privacy_status": self.privacy_status,
                "custom_rules": self.custom_rules,
                "offline_verified": self.offline_verified and self.is_complete,
                "complete": self.is_complete,
                "incomplete_reasons": list(self.incomplete_reasons),
                "assumed_absent": list(self.assumed_absent),
                "counts": {
                    "total": len(self.diagnostics),
                    "priv": cats["PRIV"],
                    "nil": cats["NIL"],
                    "perf": cats["PERF"],
                    "pruned_unsat": len(self.pruned_diagnostics),
                },
                "elapsed_ms": round(self.elapsed_ms, 2),
            },
            "smt": {
                "enabled": self.smt_enabled,
                "checked": self.smt_stats.checked,
                "pruned_unsat": self.smt_stats.pruned_unsat,
                "verified_sat": self.smt_stats.verified_sat,
                "unknown": self.smt_stats.unknown,
            },
            "diagnostics": [
                {
                    **d.to_dict(),
                    "file": self.display_path(d.file),
                    "fingerprint": self.fingerprint(d),
                    **({"baseline_state": self.baseline_state(d)} if self.baseline_summary else {}),
                }
                for d in self.sorted_diagnostics(include_info=True)
            ],
            "pruned_diagnostics": [
                {**d.to_dict(), "file": self.display_path(d.file)}
                for d in self.pruned_diagnostics
            ],
        }


def _read_source_snippet(file_path: str, line: int, context: int = 1) -> list[tuple[int, str, bool]]:
    """Read source lines around `line` for rich snippet rendering."""
    if not file_path or line <= 0 or file_path.startswith("<"):
        return []
    p = Path(file_path)
    if not p.is_file():
        return []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    start = max(1, line - context)
    end = min(len(lines), line + context)
    return [(ln, lines[ln - 1], ln == line) for ln in range(start, end + 1)]


def _format_smt_badge(status: str) -> str:
    if status == "VERIFIED_SAT_MODEL":
        return "[green]SAT*[/green]"
    if status == "PRUNED_UNSAT":
        return "[dim]UNSAT[/dim]"
    if status == "UNKNOWN":
        return "[yellow]UNK[/yellow]"
    return "[dim]-[/dim]"


def render_rich(
    report: ScanReport,
    console: Console,
    *,
    include_info: bool = False,
    verbose: bool = False,
    max_rows: int = 50,
) -> None:
    """Render a colored Rich terminal report."""
    cats = report.counts_by_category()
    if not report.is_complete:
        badge = "[bold yellow]INCOMPLETE_SCAN[/bold yellow]"
    elif report.offline_verified:
        badge = "[bold green]OFFLINE_VERIFIED[/bold green]"
    else:
        badge = "[bold red]OFFLINE_VIOLATION[/bold red]"
    smt_line = (
        f"SMT (Z3): checked={report.smt_stats.checked}, "
        f"pruned_unsat={report.smt_stats.pruned_unsat}, "
        f"sat_witness={report.smt_stats.verified_sat}, "
        f"unknown={report.smt_stats.unknown}"
        if report.smt_enabled
        else "SMT (Z3): disabled (pass --smt to enable)"
    )
    panel_body = (
        f"Target: [cyan]{rich_escape(report.display_target)}[/cyan]  |  Privacy Gate: {badge}\n"
        f"Scope:  {report.modules_count} module(s), {report.functions_count} function(s)  |  "
        f"Elapsed: {report.elapsed_ms:.1f} ms\n"
        f"Counts: PRIV=[bold]{cats['PRIV']}[/bold]  NIL=[bold]{cats['NIL']}[/bold]  "
        f"PERF=[bold]{cats['PERF']}[/bold]  (Pruned UNSAT: {len(report.pruned_diagnostics)})\n"
        f"{smt_line}"
    )
    for note in report.scope_notes():
        panel_body += "\n" + note
    if report.custom_rules:
        panel_body += "\n[yellow]Custom rules applied[/yellow]"
    if report.assumed_absent:
        names = rich_escape(", ".join(report.assumed_absent))
        panel_body += f"\n[yellow]Optional modules assumed absent:[/yellow] {names}"
    if report.incomplete_reasons:
        reasons = "; ".join(report.incomplete_reasons[:3])
        panel_body += f"\n[yellow]Incomplete Reasons:[/yellow] {rich_escape(reasons)}"
    console.print(Panel(panel_body, title="RimeGuard Static Analysis Summary", expand=False))

    shown = report.sorted_diagnostics(include_info=include_info)
    if not shown:
        console.print("[bold green]No issues reported.[/bold green]")
        return

    table = Table(title=f"Diagnostics ({min(len(shown), max_rows)} shown / {len(shown)} total)")
    table.add_column("Sev", style="bold")
    table.add_column("Rule", style="cyan")
    table.add_column("Location", style="green")
    if report.smt_enabled:
        table.add_column("SMT", justify="center")
    if report.baseline_summary:
        table.add_column("Baseline")
    table.add_column("Message")

    for d in shown[:max_rows]:
        rel_file = report.display_path(d.file)
        loc = f"{rel_file}:{d.line}" if d.line else rel_file
        s_style = SEVERITY_STYLE[d.severity]
        msg = rich_escape(d.message)
        if d.witness:
            w_str = ", ".join(f"{k}={v}" for k, v in list(d.witness.items())[:4])
            msg += f" [dim](witness: {rich_escape(w_str)})[/dim]"
        row = [f"[{s_style}]{d.severity.value}[/{s_style}]", d.rule_id, rich_escape(loc)]
        if report.smt_enabled:
            row.append(_format_smt_badge(d.smt_status))
        if report.baseline_summary:
            row.append(report.baseline_state(d))
        row.append(msg)
        table.add_row(*row)

    console.print(table)
    if len(shown) > max_rows:
        console.print(f"[dim]... and {len(shown) - max_rows} more finding(s)[/dim]")

    if verbose:
        console.print("\n[bold]Detailed Traces & Source Snippets:[/bold]")
        for idx, d in enumerate(shown[:20], 1):
            s_style = SEVERITY_STYLE[d.severity]
            rel_file = report.display_path(d.file)
            console.print(
                f"\n[bold]{idx}.[/bold] [{s_style}]{d.severity.value}[/{s_style}] "
                f"[cyan]{d.rule_id}[/cyan] at [green]{rich_escape(rel_file)}:{d.line}[/green]"
            )
            console.print(f"   {rich_escape(d.message)}")
            if d.trace:
                console.print(f"   [dim]Trace:[/dim] {rich_escape(' -> '.join(d.trace))}")
            if d.witness:
                w_str = ", ".join(f"{k}={v}" for k, v in d.witness.items())
                console.print(f"   [dim]Candidate Witness (SAT):[/dim] {rich_escape(w_str)}")
            for ln, text, is_hit in _read_source_snippet(d.file, d.line):
                marker = ">" if is_hit else " "
                style = "bold yellow" if is_hit else "dim"
                console.print(f"   [{style}]{marker} {ln:4d} | {rich_escape(text)}[/{style}]")


def render_json(report: ScanReport) -> str:
    """Render structured JSON report string."""
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"


def render_markdown(report: ScanReport, *, include_info: bool = False) -> str:
    """Render a GitHub-Flavored Markdown audit report with an embedded Mermaid diagram."""
    cats = report.counts_by_category()
    status_str = report.privacy_status
    shown = report.sorted_diagnostics(include_info=include_info)

    lines: list[str] = [
        f"# RimeGuard Audit Report — `{report.display_target}`",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| **Privacy Gate** | `{status_str}` |",
        f"| **Modules / Functions** | {report.modules_count} / {report.functions_count} |",
        f"| **PRIV / NIL / PERF** | {cats['PRIV']} / {cats['NIL']} / {cats['PERF']} |",
        (
            f"| **Z3 SMT Refinement** | {'Enabled' if report.smt_enabled else 'Disabled'} "
            f"(Pruned UNSAT: {report.smt_stats.pruned_unsat}, SAT Witnesses: {report.smt_stats.verified_sat}) |"
        ),
        f"| **Elapsed Time** | {report.elapsed_ms:.1f} ms |",
        "",
    ]

    for note in report.scope_notes():
        lines.extend([note, ""])
    if report.custom_rules:
        lines.extend(["Custom rules applied.", ""])
    if report.assumed_absent:
        lines.extend(["Optional modules assumed absent: " + ", ".join(report.assumed_absent), ""])
    if report.incomplete_reasons:
        lines.extend(["## Incomplete Scan Warnings", ""])
        for reason in report.incomplete_reasons:
            lines.append(f"- {reason}")
        lines.append("")

    # Mermaid overview diagram (module require graph if non-empty, else analysis pipeline summary)
    lines.extend(["## Architecture & Dependency Overview", "", "```mermaid"])
    if report.require_edges:
        lines.append("flowchart LR")
        node_map: dict[str, str] = {}
        for src, dsts in sorted(report.require_edges.items()):
            for m in (src, *sorted(dsts)):
                if m not in node_map:
                    node_map[m] = f"M{len(node_map)}"
        for m, nid in node_map.items():
            safe = m.replace('"', "'")
            lines.append(f'    {nid}["{safe}"]')
        for src, dsts in sorted(report.require_edges.items()):
            for dst in sorted(dsts):
                lines.append(f"    {node_map[src]} --> {node_map[dst]}")
    else:
        lines.extend(
            [
                "flowchart LR",
                f'    A["Target ({report.modules_count} modules)"] --> B["IR + CFG + Harness"]',
                f'    B --> C["Points-to & Call Graph ({report.functions_count} funcs)"]',
                f'    C --> D1["PRIV: {cats["PRIV"]}"]',
                f'    C --> D2["NIL: {cats["NIL"]}"]',
                f'    C --> D3["PERF: {cats["PERF"]}"]',
                f'    D1 & D2 & D3 --> E["{status_str}"]',
            ]
        )
    lines.extend(["```", ""])

    lines.append(f"## Diagnostics ({len(shown)})")
    lines.append("")
    if not shown:
        lines.append("No issues found.")
    else:
        lines.extend(
            [
                "| Severity | Rule | Location | SMT | Message |",
                "| :--- | :--- | :--- | :---: | :--- |",
            ]
        )
        for d in shown:
            rel_file = report.display_path(d.file).replace("|", "\\|")
            loc = f"`{rel_file}:{d.line}`" if d.line else f"`{rel_file}`"
            msg = d.message.replace("|", "\\|")
            if state := report.baseline_state(d):
                msg = f"**{state}** {msg}"
            if d.witness:
                w_str = ", ".join(f"`{k}={v}`" for k, v in list(d.witness.items())[:4])
                msg += f" (Candidate witness: {w_str})"
            lines.append(
                f"| **{d.severity.value}** | `{d.rule_id}` | {loc} | `{d.smt_status}` | {msg} |"
            )

    if report.pruned_diagnostics:
        lines.extend(
            [
                "",
                f"## Pruned Infeasible Paths (`PRUNED_UNSAT`: {len(report.pruned_diagnostics)})",
                "",
            ]
        )
        for d in report.pruned_diagnostics:
            rel_file = report.display_path(d.file)
            loc = f"`{rel_file}:{d.line}`"
            lines.append(f"- ~~`{d.rule_id}` at {loc}~~ — proven UNSAT by Z3 ({d.message})")

    return "\n".join(lines) + "\n"

"""RimeGuard CLI entry point."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from time import perf_counter
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from rimeguard import __version__
from rimeguard.analysis.hotpath import analyze_hotpath
from rimeguard.analysis.models import is_offline_verified, load_rules
from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program
from rimeguard.analysis.smt_refiner import SMTStats, refine_diagnostics_with_smt
from rimeguard.analysis.taint import analyze_taint
from rimeguard.frontend.builder import build_ir_from_file
from rimeguard.frontend.harness import attach_rime_harness
from rimeguard.frontend.parser import discover_lua_files, parse_lua_file
from rimeguard.report.dot import call_graph_to_dot, function_to_dot, module_to_dot, modules_to_dot
from rimeguard.report.reporter import ScanReport, render_json, render_markdown, render_rich

app = typer.Typer(
    name="rimeguard",
    help="Static privacy, nil-safety, and hot-path analyzer for Rime Lua plugins.",
    no_args_is_help=True,
)
console = Console()
VALID_SCAN_FORMATS = frozenset({"rich", "json", "markdown", "md"})


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"RimeGuard v{__version__}")
        raise typer.Exit()


@app.callback()
def main_callback(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Show RimeGuard version and exit.",
        ),
    ] = False,
) -> None:
    """Static privacy, nil-safety, and hot-path analyzer for Rime Lua plugins."""


@app.command()
def version() -> None:
    """Show RimeGuard version."""
    console.print(f"RimeGuard v{__version__}")


@app.command()
def inspect(
    target: Annotated[
        Path,
        typer.Argument(exists=True, help="Lua file or directory to inspect."),
    ],
    top: Annotated[
        int,
        typer.Option("--top", "-n", help="Show top N AST node types."),
    ] = 15,
) -> None:
    """Parse Lua files and report parse health and AST node frequency."""
    files = discover_lua_files(target)
    if not files:
        console.print(f"[yellow]No .lua files found under {target}[/yellow]")
        raise typer.Exit(code=2)

    total_errors = 0
    ok_files = 0
    agg_counts: Counter[str] = Counter()

    for lua_file in files:
        res = parse_lua_file(lua_file)
        agg_counts.update(res.node_counts)
        if res.ok:
            ok_files += 1
        else:
            total_errors += len(res.syntax_errors)
            console.print(
                f"[red]Syntax error[/red] in {lua_file}: "
                f"{len(res.syntax_errors)} issue(s)"
            )

    console.print(
        f"\n[bold green]Parsed {ok_files}/{len(files)} Lua file(s) cleanly[/bold green] "
        f"(syntax errors: {total_errors})"
    )

    table = Table(title=f"Top {top} Lua AST Node Types")
    table.add_column("Node Type", style="cyan")
    table.add_column("Count", justify="right", style="magenta")
    for node_type, count in agg_counts.most_common(top):
        table.add_row(node_type, str(count))
    console.print(table)


@app.command()
def cfg(
    target: Annotated[
        Path,
        typer.Argument(exists=True, help="Lua file or directory to build TAC IR & CFG for."),
    ],
    func: Annotated[
        str | None,
        typer.Option("--func", "-f", help="Export only a specific function ID (single file)."),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Write Graphviz DOT output to this file path."),
    ] = None,
    harness: Annotated[
        bool,
        typer.Option("--harness/--no-harness", help="Attach Rime lifecycle synthetic_main harness."),
    ] = True,
) -> None:
    """Build TAC IR + CFG (with optional Rime lifecycle harness) and optionally export DOT."""
    files = discover_lua_files(target)
    if not files:
        console.print(f"[yellow]No .lua files found under {target}[/yellow]")
        raise typer.Exit(code=2)

    if len(files) == 1:
        mod = build_ir_from_file(files[0])
        if harness:
            attach_rime_harness(mod)

        table = Table(title=f"CFG Summary: {mod.module_name} (export: {mod.exported_kind})")
        table.add_column("Function ID", style="cyan")
        table.add_column("Params", style="green")
        table.add_column("Blocks", justify="right", style="magenta")
        table.add_column("Insts", justify="right", style="yellow")
        table.add_column("Kind", style="dim")
        for fn in mod.functions.values():
            kind = "synthetic" if fn.is_synthetic else ("anon" if fn.is_anonymous else "lua")
            params = ", ".join(fn.params + (["..."] if fn.has_vararg else []))
            table.add_row(
                fn.func_id,
                params,
                str(len(fn.blocks)),
                str(fn.instruction_count()),
                kind,
            )
        console.print(table)

        if mod.unsupported_count > 0:
            console.print(
                f"[yellow]Degraded {mod.unsupported_count} unsupported syntax node(s) conservatively.[/yellow]"
            )

        if out is not None:
            if func is not None:
                if func not in mod.functions:
                    console.print(f"[red]Function '{func}' not found in {files[0]}[/red]")
                    raise typer.Exit(code=1)
                dot_text = function_to_dot(mod.functions[func])
            else:
                dot_text = module_to_dot(mod)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(dot_text, encoding="utf-8")
            console.print(f"[green]Wrote DOT graph to {out.name}[/green]")
        return

    # Directory batch mode
    if func is not None:
        raise typer.BadParameter("--func requires a single Lua file.")
    export_modules = []
    total_funcs = 0
    total_blocks = 0
    total_insts = 0
    total_unsupported = 0
    for lua_file in files:
        name = lua_file.relative_to(target).with_suffix("").as_posix()
        mod = build_ir_from_file(lua_file, module_name=name)
        if harness:
            attach_rime_harness(mod)
        total_funcs += len(mod.functions)
        total_blocks += mod.total_blocks()
        total_insts += mod.total_instructions()
        total_unsupported += mod.unsupported_count
        if out is not None:
            export_modules.append(mod)

    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(modules_to_dot(export_modules, target.name), encoding="utf-8")
        console.print(f"[green]Wrote DOT graph to {out.name}[/green]")

    console.print(
        f"[bold green]Built IR/CFG for {len(files)}/{len(files)} Lua file(s) cleanly[/bold green]\n"
        f"  Functions: {total_funcs} | BasicBlocks: {total_blocks} | "
        f"TAC Instructions: {total_insts} | Degraded nodes: {total_unsupported}"
    )


@app.command()
def cg(
    target: Annotated[
        Path,
        typer.Argument(exists=True, help="Lua file or directory to build Points-to & Call Graph."),
    ],
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Write Call Graph Graphviz DOT output to this file path."),
    ] = None,
    harness: Annotated[
        bool,
        typer.Option("--harness/--no-harness", help="Attach Rime lifecycle synthetic_main harness."),
    ] = True,
    max_iterations: Annotated[
        int, typer.Option("--max-iterations", min=1, help="Points-to iteration budget.")
    ] = 256,
) -> None:
    """Run table-field points-to analysis, cross-file require resolution, and call graph export."""
    prog = load_program(target, attach_harness=harness)
    if not prog.modules:
        console.print(f"[yellow]No .lua files found under {target}[/yellow]")
        raise typer.Exit(code=2)

    res = analyze_points_to(prog, max_iterations=max_iterations)
    total_req_edges = sum(len(v) for v in res.require_edges.values())
    total_ext_reqs = sum(len(v) for v in res.external_requires.values())

    if not res.converged:
        console.print(
            f"[bold red]Points-to analysis did not converge within {res.iterations} iteration(s). "
            "Call graph is incomplete. No DOT file written.[/bold red]"
        )
        raise typer.Exit(code=2)

    console.print(
        f"[bold green]Points-to & Call Graph converged in {res.iterations} iteration(s)[/bold green]\n"
        f"  Modules: {len(prog.modules)} | Functions: {len(prog.functions)} | "
        f"Call Edges: {res.total_call_edges()} | Field Entries: {len(res.field_pts)}\n"
        f"  Internal require() edges: {total_req_edges} | External require() refs: {total_ext_reqs} | "
        f"Metatable __index links: {len(res.metatable_index)}"
    )

    if res.require_edges:
        req_table = Table(title="Resolved Cross-File require() Edges")
        req_table.add_column("From Module", style="cyan")
        req_table.add_column("Requires", style="green")
        for src_mod in sorted(res.require_edges):
            for dst_mod in sorted(res.require_edges[src_mod]):
                req_table.add_row(src_mod, dst_mod)
        console.print(req_table)

    if out is not None:
        dot_text = call_graph_to_dot(res, title=f"Call Graph: {target.name}")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(dot_text, encoding="utf-8")
        console.print(f"[green]Wrote Call Graph DOT to {out.name}[/green]")


@app.command()
def scan(
    target: Annotated[
        Path,
        typer.Argument(exists=True, help="Lua file or directory to analyze."),
    ],
    assume_absent: Annotated[
        list[str] | None,
        typer.Option(
            "--assume-absent",
            help="Declare an optional pcall(require, name) module absent at runtime. Repeatable.",
        ),
    ] = None,
    rules: Annotated[
        Path | None,
        typer.Option("--rules", "-r", help="Validated YAML overlay on bundled rules."),
    ] = None,
    smt: Annotated[
        bool,
        typer.Option("--smt/--no-smt", help="Enable Z3 SMT demand-driven path refinement."),
    ] = False,
    harness: Annotated[
        bool,
        typer.Option(
            "--harness/--no-harness",
            help="Attach the Rime lifecycle harness. Disabling it makes the scan incomplete.",
        ),
    ] = True,
    branch_refinement: Annotated[
        bool,
        typer.Option(
            "--branch-refinement/--no-branch-refinement",
            help="Enable branch-sensitive Nil guard refinement.",
        ),
    ] = True,
    lazy_load_exemption: Annotated[
        bool,
        typer.Option(
            "--lazy-load-exemption/--no-lazy-load-exemption",
            help="Exempt hot-path I/O guarded by persistent lazy-load caches.",
        ),
    ] = True,
    fmt: Annotated[
        str,
        typer.Option("--format", "-f", help="Output format: rich, json, or markdown."),
    ] = "rich",
    out: Annotated[
        Path | None,
        typer.Option("--out", "-o", help="Write JSON or Markdown report to a file."),
    ] = None,
    show_info: Annotated[
        bool,
        typer.Option("--show-info", help="Include INFO-level diagnostics (e.g. lazy-load exemptions)."),
    ] = False,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed traces, witnesses, and source snippets."),
    ] = False,
    fail_on_violation: Annotated[
        bool,
        typer.Option(
            "--fail-on-violation/--no-fail-on-violation",
            help="Exit with code 2 for incomplete scans or code 1 for CRITICAL/HIGH findings.",
        ),
    ] = False,
) -> None:
    """Run Privacy Taint, Nil AI, Hot-Path analysis, optional Z3 refinement, and report export."""
    fmt_lower = fmt.lower()
    if fmt_lower not in VALID_SCAN_FORMATS:
        typer.echo(
            f"Invalid format {fmt!r}. Expected one of: rich, json, markdown.",
            err=True,
        )
        raise typer.Exit(code=2)

    t0 = perf_counter()
    prog = load_program(target, attach_harness=harness)
    if not prog.modules:
        console.print(f"[yellow]No .lua files found under {target}[/yellow]")
        raise typer.Exit(code=2)

    try:
        rule_cfg = load_rules(rules)
    except (OSError, ValueError) as exc:
        typer.echo(f"Rules error: {exc}", err=True)
        raise typer.Exit(code=2) from None

    pts = analyze_points_to(prog)
    taint_res = analyze_taint(
        pts, rules=rule_cfg, absent_optional_modules=frozenset(assume_absent or ())
    )
    nil_diags = analyze_nil(pts, rules=rule_cfg, branch_refinement=branch_refinement)
    perf_diags = analyze_hotpath(pts, rules=rule_cfg, lazy_load_exemption=lazy_load_exemption)

    all_diags = [*taint_res.diagnostics, *nil_diags, *perf_diags]
    pruned_diags = []
    smt_stats = SMTStats()

    if smt:
        refined = refine_diagnostics_with_smt(prog, all_diags)
        all_diags = refined.kept
        pruned_diags = refined.pruned
        smt_stats = refined.stats

    incomplete_reasons = taint_res.incomplete_reasons
    elapsed_ms = (perf_counter() - t0) * 1000.0

    resolved_target = target.resolve()
    target_root = resolved_target if resolved_target.is_dir() else resolved_target.parent
    report = ScanReport(
        target=str(target),
        modules_count=len(prog.modules),
        functions_count=len(prog.functions),
        offline_verified=is_offline_verified(all_diags, incomplete_reasons),
        diagnostics=all_diags,
        pruned_diagnostics=pruned_diags,
        smt_enabled=smt,
        smt_stats=smt_stats,
        elapsed_ms=elapsed_ms,
        require_edges=dict(pts.require_edges),
        incomplete_reasons=incomplete_reasons,
        assumed_absent=sorted(taint_res.assumed_absent),
        custom_rules=rules is not None,
        rules_sha256=rule_cfg.sha256(),
        target_root=target_root,
    )

    if fmt_lower == "json":
        text = render_json(report)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            console.print(f"[green]Wrote JSON report to {out.name}[/green]")
        else:
            typer.echo(text, nl=False)
    elif fmt_lower in ("markdown", "md"):
        text = render_markdown(report, include_info=show_info)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            console.print(f"[green]Wrote Markdown report to {out.name}[/green]")
        else:
            typer.echo(text, nl=False)
    else:
        render_rich(report, console, include_info=show_info, verbose=verbose)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            if out.suffix.lower() == ".json":
                out.write_text(render_json(report), encoding="utf-8")
            else:
                out.write_text(render_markdown(report, include_info=show_info), encoding="utf-8")
            console.print(f"[green]Wrote report to {out.name}[/green]")

    if fail_on_violation:
        if not report.is_complete:
            raise typer.Exit(code=2)
        if report.has_blocking_violations():
            raise typer.Exit(code=1)


if __name__ == "__main__":
    app()

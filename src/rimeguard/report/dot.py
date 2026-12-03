"""Graphviz DOT exporter for RimeGuard TAC IR and CFGs."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from rimeguard.frontend.ir import Branch, IRFunction, IRModule, Jump

if TYPE_CHECKING:
    from rimeguard.analysis.points_to import PointsToResult


def _escape_dot(text: str) -> str:
    """Escape text for Graphviz double-quoted record labels."""
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("<", "\\<")
        .replace(">", "\\>")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("|", "\\|")
    )


def _node_id(prefix: str, block_id: int) -> str:
    return f"{prefix}_bb{block_id}"


def _emit_function_dot(fn: IRFunction, prefix: str, indent: str = "  ") -> list[str]:
    lines: list[str] = []
    for bb in fn.blocks:
        header = f"BB{bb.id}" + (f" [{bb.label}]" if bb.label else "")
        body_lines = [_escape_dot(inst.pretty()) for inst in bb.instructions]
        if bb.terminator is not None:
            body_lines.append(_escape_dot(bb.terminator.pretty()))
        label_body = "\\l".join(body_lines) + ("\\l" if body_lines else "")
        label = f"{{{_escape_dot(header)}|{label_body}}}" if label_body else f"{{{_escape_dot(header)}}}"

        style = 'shape=record, fontname="Courier", fontsize=10'
        if bb.id == fn.entry_id:
            style += ', style="filled", fillcolor="#e8f4fd"'
        elif fn.is_synthetic:
            style += ', style="filled", fillcolor="#fff8e1"'

        lines.append(f'{indent}{_node_id(prefix, bb.id)} [{style}, label="{label}"];')

    for bb in fn.blocks:
        src = _node_id(prefix, bb.id)
        term = bb.terminator
        if isinstance(term, Jump):
            dst = _node_id(prefix, term.target)
            lines.append(f"{indent}{src} -> {dst};")
        elif isinstance(term, Branch):
            t_dst = _node_id(prefix, term.true_target)
            f_dst = _node_id(prefix, term.false_target)
            lines.append(f'{indent}{src} -> {t_dst} [label="T", color="#2e7d32", fontcolor="#2e7d32"];')
            lines.append(f'{indent}{src} -> {f_dst} [label="F", color="#c62828", fontcolor="#c62828"];')

    return lines


def function_to_dot(fn: IRFunction) -> str:
    """Render a single IRFunction's CFG as a Graphviz DOT digraph."""
    params_sig = ", ".join(fn.params + (["..."] if fn.has_vararg else []))
    title = _escape_dot(f"{fn.func_id}({params_sig})")
    lines = [
        f'digraph "{_escape_dot(fn.func_id)}" {{',
        '  graph [labelloc="t", fontname="Helvetica", fontsize=12];',
        f'  label="{title}";',
        '  node [fontname="Courier"];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    lines.extend(_emit_function_dot(fn, prefix="fn"))
    lines.append("}")
    return "\n".join(lines) + "\n"


def module_to_dot(module: IRModule) -> str:
    """Render all functions (and synthetic harness, if attached) of an IRModule into one DOT graph."""
    return modules_to_dot([module], module.module_name)


def modules_to_dot(modules: Iterable[IRModule], title: str) -> str:
    """Render multiple modules in a single graph with unique function and block IDs."""
    lines = [
        f'digraph "{_escape_dot(title)}" {{',
        '  graph [compound=true, fontname="Helvetica", fontsize=12];',
        f'  label="RimeGuard CFG: {_escape_dot(title)}";',
        '  node [fontname="Courier"];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    functions = ((m, f) for m in modules for f in m.functions.values())
    for idx, (module, fn) in enumerate(functions):
        prefix = f"f{idx}"
        params_sig = ", ".join(fn.params + (["..."] if fn.has_vararg else []))
        cluster_label = _escape_dot(f"{module.module_name}::{fn.func_id}({params_sig})")
        lines.append(f"  subgraph cluster_{idx} {{")
        lines.append(f'    label="{cluster_label}";')
        if fn.is_synthetic:
            lines.append('    style="dashed"; color="#f57c00";')
        else:
            lines.append('    color="#90a4ae";')
        lines.extend(_emit_function_dot(fn, prefix=prefix, indent="    "))
        lines.append("  }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def call_graph_to_dot(result: PointsToResult, title: str = "RimeGuard Call Graph") -> str:
    """Render an interprocedural Call Graph (from PointsToResult) as a Graphviz DOT digraph."""
    lines = [
        f'digraph "{_escape_dot(title)}" {{',
        '  graph [rankdir="LR", fontname="Helvetica", fontsize=12];',
        f'  label="{_escape_dot(title)}";',
        '  node [shape=box, style="rounded,filled", fontname="Courier", fontsize=10];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]

    nodes: set[str] = set()
    for caller, callees in result.call_graph.items():
        if callees:
            nodes.add(caller)
            nodes.update(callees)

    node_ids = {qfid: f"n{idx}" for idx, qfid in enumerate(sorted(nodes))}
    for qfid, nid in node_ids.items():
        fn = result.program.functions.get(qfid)
        fill = "#fff8e1" if (fn and fn.is_synthetic) else "#e8f4fd"
        lines.append(f'  {nid} [label="{_escape_dot(qfid)}", fillcolor="{fill}"];')

    for caller in sorted(result.call_graph):
        for callee in sorted(result.call_graph[caller]):
            lines.append(f"  {node_ids[caller]} -> {node_ids[callee]};")

    lines.append("}")
    return "\n".join(lines) + "\n"

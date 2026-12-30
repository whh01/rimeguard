"""Narrow transfer of non-nil facts to synchronous, non-escaping Lua closures."""

from __future__ import annotations

from collections import Counter

from rimeguard.analysis.points_to import PointsToResult, TableObj, qualify_func_id
from rimeguard.frontend.ir import (
    BasicBlock,
    BinaryOp,
    Branch,
    Call,
    Const,
    FuncRef,
    GetField,
    UnaryOp,
    Var,
)


def _guarded_field(block: BasicBlock, successor: int) -> GetField | None:
    """Identify an immediately preceding field test on the non-nil edge."""
    term = block.terminator
    ops = block.instructions
    if not isinstance(term, Branch) or not ops or term.true_target == term.false_target:
        return None
    truthy = term.true_target == successor
    test = ops[-1]
    if isinstance(test, GetField):
        return test if truthy and term.cond == test.dst else None
    if len(ops) < 2 or not isinstance(read := ops[-2], GetField):
        return None
    if isinstance(test, UnaryOp) and test.op == "not" and not truthy:
        if test.dst == term.cond and test.operand == read.dst:
            return read
    if isinstance(test, BinaryOp) and test.op == ("~=" if truthy else "=="):
        other = test.right if test.left == read.dst else test.left
        if (
            test.dst == term.cond
            and read.dst in (test.left, test.right)
            and isinstance(other, Const)
            and other.kind == "nil"
        ):
            return read
    return None


def guarded_pcall_reads(pts: PointsToResult) -> set[tuple[str, int, int]]:
    """Only bridge adjacent guard -> pcall(function() ... end) -> captured read.

    A direct FuncRef here denotes a fresh closure passed solely to the builtin.
    Requiring adjacency on both sides excludes writes, rebinding, metamethods
    on intervening operations and argument evaluation with side effects.
    """
    guarded = set()
    callers = Counter(fid for targets in pts.call_targets.values() for fid in targets)
    predecessors: dict[str, dict[int, list[int]]] = {}
    # Repeated field reads may invoke a stateful __index metamethod.
    dynamic_tables = set()
    for site, names in pts.external_calls.items():
        if names & {"setmetatable", "debug.setmetatable"}:
            fn = pts.program.functions[site.qfunc_id]
            inst = fn.blocks[site.block_id].instructions[site.inst_idx]
            # Protected calls shift argument positions. Include any possible table.
            if isinstance(inst, Call):
                for arg in inst.args:
                    if isinstance(arg, Var):
                        dynamic_tables.update(pts.points_to(site.qfunc_id, arg))
    for site, names in pts.external_calls.items():
        if names != {"pcall"} or site.inst_idx != 0:
            continue
        caller = pts.program.functions[site.qfunc_id]
        call = caller.blocks[site.block_id].instructions[0]
        if (
            caller.has_degraded_control_flow
            or site.block_id == caller.entry_id
            or not isinstance(call, Call)
            or call.callee != Var("pcall", is_global=True)
            or len(call.args) != 1
            or not isinstance(call.args[0], FuncRef)
        ):
            continue
        target = qualify_func_id(pts.program.func_to_module[site.qfunc_id], call.args[0].func_id)
        if pts.call_targets.get(site) != {target} or callers[target] != 1:
            continue
        closure = pts.program.functions[target]
        first = closure.blocks[closure.entry_id]
        if (
            not closure.is_anonymous
            or closure.has_degraded_control_flow
            or closure.predecessors()[first.id]
            or not first.instructions
        ):
            continue
        read = first.instructions[0]
        if (
            not isinstance(read, GetField)
            or not isinstance(read.base, Var)
            or not read.base.is_upvalue
        ):
            continue
        if site.qfunc_id not in predecessors:
            predecessors[site.qfunc_id] = caller.predecessors()
        preds = predecessors[site.qfunc_id][site.block_id]
        if len(preds) != 1:
            continue
        guard = _guarded_field(caller.blocks[preds[0]], site.block_id)
        if (
            not guard
            or guard.field != read.field
            or not isinstance(guard.base, Var)
            or pts.var_key(site.qfunc_id, guard.base) != pts.var_key(target, read.base)
        ):
            continue
        objects = pts.points_to(target, read.base)
        if (
            len(objects) == 1
            and objects.isdisjoint(dynamic_tables)
            and isinstance(next(iter(objects)), TableObj)
        ):
            guarded.add((target, first.id, 0))
    return guarded

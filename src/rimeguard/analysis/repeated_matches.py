"""Reuse successful Rime context matches across a read-only callback prefix."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from graphlib import CycleError, TopologicalSorter

from rimeguard.analysis.points_to import (
    CallSiteId,
    ExternalObj,
    PointsToResult,
    TableObj,
    qualify_func_id,
)
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Call,
    Const,
    FuncRef,
    GetField,
    Operand,
    Return,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
)


def _string_fields(pts: PointsToResult, owner: str, env: TableObj) -> set[str]:
    """Only allow fields assigned string sources, not tables with __concat.

    The environment is allocated by the harness. A dynamically indexed write,
    escape or rebinding invalidates the assumption of plain field reads.
    """
    defs = defaultdict(list)
    writes = defaultdict(list)
    captured_writes = set()
    for fid, fn in pts.program.functions.items():
        if fn.is_synthetic:
            continue

        def is_env(value, fid=fid):
            return isinstance(value, Var) and env in pts.points_to(fid, value)

        for bb in fn.blocks:
            for i, op in enumerate(bb.instructions):
                dsts = op.dsts if isinstance(op, Call) else (getattr(op, "dst", None),)
                for dst in dsts:
                    if (
                        dst
                        and dst.is_upvalue
                        and getattr(pts.var_key(fid, dst), "qfunc_id", None) == owner
                    ):
                        captured_writes.add(dst.name)
                    if dst and is_env(dst):
                        return set()
                if isinstance(op, (SetField, SetIndex)):
                    if is_env(op.value):
                        return set()
                    if is_env(op.base):
                        if isinstance(op, SetIndex):
                            return set()
                        writes[op.field].append((fid, op.value))
                elif isinstance(op, Call):
                    if any(is_env(arg) for arg in op.args):
                        return set()
                    if fid == owner:
                        for slot, dst in enumerate(op.dsts):
                            defs[dst].append((op, CallSiteId(fid, bb.id, i), slot))
                elif hasattr(op, "dst"):
                    if fid == owner:
                        defs[op.dst].append((op, None, 0))
            if isinstance(bb.terminator, Return) and any(is_env(v) for v in bb.terminator.values):
                return set()

    @cache
    def string(value: Operand, depth: int = 0) -> bool:
        if isinstance(value, Const):
            return value.kind == "string"
        if not isinstance(value, Var) or depth >= 12 or not defs[value]:
            return False
        if (
            value.is_global
            or value.is_upvalue
            or value.name in captured_writes
            or value.name in pts.program.functions[owner].params
        ):
            return False
        for op, site, slot in defs[value]:
            if isinstance(op, Assign) and string(op.src, depth + 1):
                continue
            if not isinstance(op, Call) or slot:
                return False
            targets = pts.call_targets.get(site, set())
            external = pts.external_calls.get(site)
            if not targets and external == {"*:get_string"}:
                continue
            if (
                len(targets) != 1
                or external
                or len(op.args) != 1
                or not string(op.args[0], depth + 1)
                or not _string_replacement(pts, next(iter(targets)))
            ):
                return False
        return True

    return {
        field
        for field, values in writes.items()
        if all(fid == owner and string(value) for fid, value in values)
    }


def _string_replacement(pts: PointsToResult, fid: str) -> bool:
    """Helper returning a string literal or the first result of argument:gsub()."""
    fn = pts.program.functions[fid]
    if len(fn.params) != 1 or fn.has_degraded_control_flow or fn.captured_vars:
        return False
    arg = Var(fn.params[0], owner_func=fn.func_id)
    for bb in fn.blocks:
        for op in bb.instructions:
            if arg in (op.dsts if isinstance(op, Call) else (getattr(op, "dst", None),)):
                return False
        if not isinstance(bb.terminator, Return) or not bb.terminator.values:
            continue
        result = bb.terminator.values[0]
        if isinstance(result, Const) and result.kind == "string":
            continue
        if not bb.instructions:
            return False
        call = bb.instructions[-1]
        site = CallSiteId(fid, bb.id, len(bb.instructions) - 1)
        if not (
            isinstance(call, Call)
            and call.dsts
            and call.dsts[0] == result
            and call.receiver == arg
            and pts.external_calls.get(site) == {"*:gsub"}
            and not pts.call_targets.get(site)
        ):
            return False
    return True


def repeated_matches(pts: PointsToResult) -> dict[CallSiteId, str]:
    """Map a repeated :match to a previous first result, subject to its nil guard.

    A synthetic callback argument alone is insufficient: the harness also
    discovers connect() on unrelated objects. Require a real Rime notifier.
    """
    if not pts.converged or pts.external_fields_truncated:
        return {}
    result = {}

    @cache
    def fields_for(owner, env):
        return _string_fields(pts, owner, env)

    for site, names in pts.external_calls.items():
        if "*:connect" not in names or pts.call_targets.get(site):
            continue
        if not any(n.startswith("context.") and n.endswith("_notifier.connect") for n in names):
            continue
        owner = pts.program.functions[site.qfunc_id]
        call = owner.blocks[site.block_id].instructions[site.inst_idx]
        if len(call.args) != 2 or not isinstance(call.args[1], FuncRef):
            continue
        if not isinstance(call.receiver, Var) or pts.points_to(site.qfunc_id, call.receiver) != {
            ExternalObj(name.removesuffix(".connect"))
            for name in names
            if name.startswith("context.")
        }:
            continue
        module = pts.program.func_to_module[site.qfunc_id]
        fid = qualify_func_id(module, call.args[1].func_id)
        fn = pts.program.functions[fid]
        if not fn.params or fn.has_degraded_control_flow or owner.has_degraded_control_flow:
            continue
        ctx = Var(fn.params[0], owner_func=fn.func_id)
        if pts.points_to(fid, ctx) != {TableObj(f"CTX_SITE@{module}")}:
            continue
        if any(
            fid in targets and not pts.program.functions[s.qfunc_id].is_synthetic
            for s, targets in pts.call_targets.items()
        ):
            continue
        if (
            sum(
                isinstance(i, Call) and i.method_name == "match"
                for b in fn.blocks
                for i in b.instructions
            )
            < 2
        ):
            continue
        env = TableObj(f"ENV_SITE@{module}")
        fields = fields_for(site.qfunc_id, env)
        result.update(_prefix(pts, fid, ctx, env, fields))
    return result


@dataclass(frozen=True)
class _Match:
    pattern: tuple[Const | str, ...]


def _prefix(pts, fid, ctx, env, fields):
    fn = pts.program.functions[fid]
    try:
        order = tuple(TopologicalSorter(fn.predecessors()).static_order())
    except CycleError:
        return {}
    # Value numbers for input, string expressions and first match results.
    # Unknown calls, writes and possible metamethods end the read-only path.
    incoming = {fn.entry_id: {ctx: "context"}}
    result = {}
    for bid in order:
        if bid not in incoming:
            continue
        values = incoming.pop(bid)
        block = fn.blocks[bid]

        def read(v, values=values):
            if isinstance(v, Const) and v.kind == "string":
                return (v,)
            return values.get(v)

        for i, op in enumerate(block.instructions):
            dst = getattr(op, "dst", None)
            value = None
            if isinstance(op, Assign):
                value = read(op.src)
            elif isinstance(op, GetField):
                if read(op.base) == "context" and op.field == "input":
                    value = "input"
                elif (
                    isinstance(op.base, Var)
                    and op.base.is_upvalue
                    and op.field in fields
                    and pts.points_to(fid, op.base) == {env}
                ):
                    value = (op.field,)
                elif not (op.dst.name.startswith("%mfn") and read(op.base) in {"context", "input"}):
                    break
            elif isinstance(op, BinaryOp):
                left, right = read(op.left), read(op.right)
                if (
                    op.op == ".."
                    and isinstance(left, tuple)
                    and isinstance(right, tuple)
                    and len(left) + len(right) <= 32
                ):
                    value = left + right
                elif not (op.op in {"==", "~="} and isinstance(op.right, Const)):
                    break
            elif isinstance(op, UnaryOp):
                if op.op != "not" and not (op.op == "#" and isinstance(read(op.operand), _Match)):
                    break
            elif isinstance(op, Call) and op.dsts:
                site = CallSiteId(fid, bid, i)
                names = pts.external_calls.get(site)
                if pts.call_targets.get(site) or len(op.dsts) != 1:
                    break
                dst = op.dsts[0]
                if (
                    names == {"*:match"}
                    and read(op.receiver) == "input"
                    and len(op.args) == 2
                    and isinstance(pattern := read(op.args[1]), tuple)
                ):
                    value = _Match(pattern)
                    for var, prior in values.items():
                        if prior == value:
                            result[site] = var.name
                            break
                elif not (
                    names == {"*:get_preedit"}
                    and read(op.receiver) == "context"
                    and len(op.args) == 1
                ):
                    break
            else:
                break
            if dst.is_global or dst.is_upvalue or dst.name in fn.captured_vars:
                break
            values.pop(dst, None)
            if value is not None:
                values[dst] = value
        else:
            for succ in block.successors():
                if succ not in incoming:
                    incoming[succ] = values.copy()
                else:
                    incoming[succ] = {k: v for k, v in incoming[succ].items() if values.get(k) == v}
            continue
        for succ in block.successors():
            incoming[succ] = {}
    return result

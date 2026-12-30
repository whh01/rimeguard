"""Lower bounds for decimal strings and capture stability for composed Lua patterns."""

from __future__ import annotations

import re
from collections import defaultdict
from functools import cache
from typing import Literal

from rimeguard.analysis.points_to import CallSiteId, LocalVar, PointsToResult, TableObj
from rimeguard.frontend.harness import RIME_INPUT, argument_bindings
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Call,
    Const,
    GetField,
    Instruction,
    IRFunction,
    Operand,
    Return,
    SetField,
    SetIndex,
    Var,
)

# Minimum width on standard strftime implementations. A year from an arbitrary
# timestamp could be signed. Only model %Y for the ordinary current calendar.
_DATE_WIDTH = dict.fromkeys("dHImMSUWy", 2) | {"j": 3, "w": 1, "Y": 1}


def date_digits(fmt: str, *, current: bool) -> int:
    fmt = fmt.removeprefix("!")
    if len(fmt) % 2 or not current and "Y" in fmt:
        return 0
    width = 0
    for i in range(0, len(fmt), 2):
        if fmt[i] != "%" or fmt[i + 1] not in _DATE_WIDTH:
            return 0
        width += _DATE_WIDTH[fmt[i + 1]]
    return width


def pattern_digits(body: str) -> int:
    """Only unsigned digit runs. A slice of a sign or decimal point is unsafe."""
    if re.fullmatch(r"(?:%d|\[0-9\])\+?", body):
        return 1
    if re.fullmatch(r"(?:%d|\[0-9\])+", body):
        return body.count("%d") + body.count("[0-9]")
    return 0


def positive_index(op: Operand) -> int | None:
    if isinstance(op, Const) and op.kind == "number" and isinstance(op.value, int) and op.value > 0:
        return op.value
    return None


def slice_digits(length: int, args: tuple[Operand, ...]) -> int:
    """Minimum length remaining after an inclusive positive-index Lua slice."""
    if len(args) not in (2, 3):
        return 0
    start = positive_index(args[1])
    end = positive_index(args[2]) if len(args) == 3 else length
    return max(0, min(length, end) - start + 1) if start and end else 0


def _capture_suffix(inst: BinaryOp) -> str | None:
    # With at most one arbitrary leading byte, '[' cannot close without ']'.
    # '(' or ')' unbalances a balanced suffix, and '%' escapes its first '(',
    # leaving an unmatched ')'. None can return a successful, displaced capture.
    # Every other byte preserves capture numbering. The caller checks balance.
    if inst.op == ".." and isinstance(inst.right, Const) and inst.right.kind == "string":
        suffix = inst.right.value
        if isinstance(suffix, str) and suffix.startswith("(") and "]" not in suffix:
            return suffix
    return None


def bounded_patterns(pts: PointsToResult) -> dict[CallSiteId, str]:
    """Known capture suffixes for match calls. No implication of match success."""
    candidates = {
        fid
        for fid, fn in pts.program.functions.items()
        if not fn.is_synthetic
        and not fn.has_degraded_control_flow
        and any(
            isinstance(op, BinaryOp) and _capture_suffix(op)
            for bb in fn.blocks
            for op in bb.instructions
        )
    }
    if not candidates:
        return {}
    callers = defaultdict(list)
    for site, targets in pts.call_targets.items():
        for target in targets & candidates:
            callers[target].append(site)
    # A field summary is local only when no other user binding (including
    # one in init/fini or a callback) can write the same environment.
    owners = defaultdict(set)
    for key, objects in pts.var_pts.items():
        if isinstance(key, LocalVar) and pts.program.functions[key.qfunc_id].is_synthetic:
            continue
        for obj in objects:
            if isinstance(obj, TableObj) and obj.site_id.startswith("ENV_SITE@"):
                owners[obj].add(key)
    private = {next(iter(keys)) for keys in owners.values() if len(keys) == 1}
    result = {}
    for fid in candidates:
        fn = pts.program.functions[fid]
        inputs, tables = set(), set()
        if len(callers[fid]) == 1:
            site = callers[fid][0]
            caller = pts.program.functions[site.qfunc_id]
            call = caller.blocks[site.block_id].instructions[site.inst_idx]
            if caller.is_synthetic and call.args and call.args[0] == RIME_INPUT:
                for name, value in argument_bindings(fn, call.args):
                    var = Var(name, owner_func=fn.func_id)
                    if value == RIME_INPUT:
                        inputs.add(var)
                    elif LocalVar(fid, name) in private and len(pts.points_to(fid, var)) == 1:
                        tables.add(var)
        result.update(_function_patterns(pts, fid, fn, inputs, tables))
    return result


def _function_patterns(
    pts: PointsToResult, fid: str, fn: IRFunction, inputs: set[Var], tables: set[Var]
) -> dict[CallSiteId, str]:
    """Small must-analysis of local definitions, including both arms of Lua 'or'.

    A private table can carry a bound across events if *all* writes satisfy it.
    Reject aliases, untracked calls, dynamic writes and escaping tables.
    """
    definitions: dict[Var, list[tuple[Instruction, CallSiteId, int]]] = defaultdict(list)
    writes = defaultdict(list)
    escaped: set[Operand] = set()
    calls = {}
    for bb in fn.blocks:
        for idx, op in enumerate(bb.instructions):
            site = CallSiteId(fid, bb.id, idx)
            if isinstance(op, Call):
                calls[site] = op
                escaped.update(op.args)
                escaped.add(op.callee)
                for index, dst in enumerate(op.dsts):
                    definitions[dst].append((op, site, index))
            elif isinstance(op, SetField):
                writes[op.base, op.field].append(op.value)
                escaped.add(op.value)
            elif isinstance(op, SetIndex):
                escaped.update((op.base, op.value, op.index))
            elif hasattr(op, "dst"):
                definitions[op.dst].append((op, site, 0))
                if isinstance(op, Assign):
                    escaped.add(op.src)
                elif isinstance(op, BinaryOp):
                    escaped.update((op.left, op.right))
        if isinstance(bb.terminator, Return):
            escaped.update(bb.terminator.values)

    tables = {
        v
        for v in tables
        if v not in definitions and v not in escaped and v.name not in fn.captured_vars
    }

    def direct_library_call(call: Call, name: str) -> bool:
        defs = definitions.get(call.callee, ())
        if not isinstance(call.callee, Var) or not call.callee.is_temp or len(defs) != 1:
            return False
        read = defs[0][0]
        return (
            isinstance(read, GetField)
            and read.field == name
            and read.base == Var("string", is_global=True)
        )

    # Cache shared subexpressions and conservatively give up on deep/cyclic definitions.
    @cache
    def prove(op: Operand, kind: Literal["string", "byte"], depth: int = 0) -> bool:
        if isinstance(op, Const):
            return op.kind == "string" and (
                kind == "string" or op.raw_bytes is not None and len(op.raw_bytes) <= 1
            )
        if not isinstance(op, Var) or op.is_global or op.is_upvalue or op.name in fn.captured_vars:
            return False
        if op.name in fn.params:
            return kind == "string" and op in inputs and op not in definitions
        if depth >= 12 or not definitions.get(op):
            return False
        for inst, site, slot in definitions[op]:
            if isinstance(inst, Assign):
                if not prove(inst.src, kind, depth + 1):
                    return False
            elif isinstance(inst, GetField) and inst.base in tables:
                values = writes.get((inst.base, inst.field))
                if not values or not all(prove(v, kind, depth + 1) for v in values):
                    return False
            elif isinstance(inst, Call) and slot == 0 and not pts.call_targets.get(site):
                names = pts.external_calls.get(site)
                if names == {"*:get_string"} and kind == "string":
                    continue
                if (
                    len(inst.args) != 3
                    or not positive_index(inst.args[1])
                    or inst.args[1] != inst.args[2]
                ):
                    return False
                if not (names == {"string.sub"} and direct_library_call(inst, "sub")) and not (
                    names == {"*:sub"} and prove(inst.args[0], "string", depth + 1)
                ):
                    return False
            else:
                return False
        return True

    result = {}
    for site, call in calls.items():
        names = pts.external_calls.get(site)
        if (
            len(call.args) < 2
            or pts.call_targets.get(site)
            or not (
                (names == {"string.match"} and direct_library_call(call, "match"))
                or (names == {"*:match"} and prove(call.args[0], "string"))
            )
        ):
            continue
        pattern = call.args[1]
        # Walk immutable copies only, stopping on cycles or mixed definitions.
        seen = set()
        while isinstance(pattern, Var) and pattern not in seen:
            if (
                pattern.is_global
                or pattern.is_upvalue
                or pattern.name in fn.captured_vars
                or pattern.name in fn.params
            ):
                break
            seen.add(pattern)
            if len(definitions[pattern]) != 1:
                break
            op, _, _ = definitions[pattern][0]
            if isinstance(op, Assign):
                pattern = op.src
                continue
            if (
                isinstance(op, BinaryOp)
                and (suffix := _capture_suffix(op))
                and prove(op.left, "byte")
            ):
                result[site] = suffix
            break
    return result

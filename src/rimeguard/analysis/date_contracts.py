"""Small CFG proofs for validators, bounded searches and repeated string captures."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable

from rimeguard.analysis.points_to import CallSiteId, FuncObj, PointsToResult
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Branch,
    Call,
    Const,
    FuncRef,
    Instruction,
    IRFunction,
    Jump,
    Operand,
    Return,
    UnaryOp,
    UnsupportedStmt,
    Var,
)

_NIL = Const(None, "nil")


def _local(fn: IRFunction, op: Operand) -> bool:
    return (
        isinstance(op, Var)
        and not op.is_global
        and not op.is_upvalue
        and op.name not in fn.captured_vars
    )


def _writes(op: Instruction) -> tuple[Var, ...]:
    if isinstance(op, Call):
        return op.dsts
    return (op.dst,) if hasattr(op, "dst") else ()


def _truth(c: Const | None) -> bool | None:
    if c is None:
        return None
    return c.kind != "nil" and not (c.kind == "bool" and c.value is False)


def _prove(
    fn: IRFunction,
    variable: Var,
    value: Const,
    *,
    tonumber: bool = False,
    loop: tuple[int, int, int] | None = None,
) -> bool:
    """Explore all paths with one known local. Unknown branches take both edges.

    For a validator, reject any potentially truthy return. For a loop, reject
    any path reaching the increment block before leaving the loop.
    """
    if not _local(fn, variable):
        return False
    stack = [(loop[0] if loop else fn.entry_id, {variable: value})]
    budget = 128
    while stack:
        block, env = stack.pop()
        if loop and block == loop[1]:
            continue
        if loop and block == loop[2]:
            return False
        bb = fn.blocks[block]
        budget -= 1
        if budget < 0:
            return False

        def read(op: Operand, env=env) -> Const | None:
            if isinstance(op, Const):
                return op
            return env.get(op) if isinstance(op, Var) else None

        for op in bb.instructions:
            result = None
            if isinstance(op, UnsupportedStmt):
                return False
            if isinstance(op, Assign):
                result = read(op.src)
            elif isinstance(op, UnaryOp) and op.op == "not":
                test = _truth(read(op.operand))
                if test is not None:
                    result = Const(not test, "bool")
            elif isinstance(op, BinaryOp) and op.op in ("==", "~="):
                a, b = read(op.left), read(op.right)
                if a and b and a.kind != "string" and b.kind != "string":
                    result = Const((a == b) == (op.op == "=="), "bool")
            elif (
                tonumber
                and isinstance(op, Call)
                and op.callee == Var("tonumber", is_global=True)
                and len(op.args) == 1
                and read(op.args[0]) == _NIL
            ):
                result = _NIL
            for i, dst in enumerate(_writes(op)):
                env.pop(dst, None)
                if i == 0 and result is not None and _local(fn, dst):
                    env[dst] = result
        term = bb.terminator
        if isinstance(term, Return) and not loop and term.values:
            if _truth(read(term.values[0])) is not False:
                return False
        if isinstance(term, Branch):
            test = _truth(read(term.cond))
            if test is not None:
                stack.append((term.true_target if test else term.false_target, env))
                continue
            if _local(fn, term.cond):
                # Keep truthiness across short-circuit copies. The empty Lua
                # string is a truthy representative, excluded from equality
                # folding above. A falsy result can be either nil or false.
                stack.append((term.true_target, env | {term.cond: Const("", "string")}))
                stack.append((term.false_target, env))
                continue
        for succ in bb.successors():
            stack.append((succ, env.copy()))
    return True


def validator_guards(
    pts: PointsToResult,
    private: set[str],
    rebound: set[str],
) -> dict[CallSiteId, set[str]]:
    """Map first-result truthiness to unchanged local arguments proven non-nil."""
    writes = defaultdict(list)
    for fid, fn in pts.program.functions.items():
        for bb in fn.blocks:
            for inst in bb.instructions:
                for dst in _writes(inst):
                    if not dst.is_temp:
                        writes[pts.var_key(fid, dst)].append(inst)
    summaries = {}
    result = {}
    for site, targets in pts.call_targets.items():
        if len(targets) != 1 or pts.external_calls.get(site):
            continue
        target = next(iter(targets))
        fn = pts.program.functions[target]
        caller = pts.program.functions[site.qfunc_id]
        if (
            target not in private
            or fn.has_degraded_control_flow
            or caller.has_degraded_control_flow
            or not 1 <= len(fn.params) <= 8
            or len(fn.blocks) > 64
            or len(set(fn.params)) != len(fn.params)
        ):
            continue
        call = caller.blocks[site.block_id].instructions[site.inst_idx]
        if (
            not isinstance(call, Call)
            or not call.dsts
            or not _local(caller, call.dsts[0])
            or not isinstance(call.callee, Var)
            or call.callee.is_global
            or pts.points_to(site.qfunc_id, call.callee) != {FuncObj(target)}
        ):
            continue
        defs = writes.get(pts.var_key(site.qfunc_id, call.callee), ())
        if len(defs) != 1 or not isinstance(defs[0], Assign) or defs[0].src != FuncRef(fn.func_id):
            continue
        if target not in summaries:
            summaries[target] = {
                i
                for i, name in enumerate(fn.params)
                if _prove(
                    fn, Var(name, owner_func=fn.func_id), _NIL, tonumber="tonumber" not in rebound
                )
            }
        names = {
            arg.name
            for i, arg in enumerate(call.args)
            if i in summaries[target] and _local(caller, arg) and arg not in call.dsts
        }
        if names:
            result[site] = names
    return result


def forced_break_headers(fn: IRFunction) -> set[int]:
    """Prove natural exhaustion impossible using the exact last iteration."""
    headers = [bb for bb in fn.blocks if bb.label == "for_header"]
    if not headers or fn.has_degraded_control_flow:
        return set()
    preds = fn.predecessors()
    writes = defaultdict(list)
    for bb in fn.blocks:
        for inst in bb.instructions:
            for dst in _writes(inst):
                writes[dst].append(inst)
    result = set()
    for header in headers:
        branch = header.terminator
        if (
            len(header.instructions) != 1
            or not isinstance(branch, Branch)
            or len(preds[header.id]) != 2
        ):
            continue
        cmp = header.instructions[0]
        if (
            not isinstance(cmp, BinaryOp)
            or cmp.op != "<="
            or not isinstance(cmp.left, Var)
            or len(writes[cmp.left]) != 2
        ):
            continue
        first, last = sorted(preds[header.id])
        init = fn.blocks[first].instructions
        step = fn.blocks[last].instructions
        if (
            not init
            or not isinstance(init[-1], Assign)
            or init[-1].dst != cmp.left
            or len(step) < 2
            or not isinstance(step[-2], BinaryOp)
            or step[-2].op != "+"
            or step[-2].left != cmp.left
            or not isinstance(step[-1], Assign)
            or step[-1].dst != cmp.left
            or step[-1].src != step[-2].dst
            or not isinstance(fn.blocks[last].terminator, Jump)
        ):
            continue
        bounds = (init[-1].src, cmp.right, step[-2].right)
        if not all(
            isinstance(c, Const)
            and c.kind == "number"
            and type(c.value) is int
            and abs(c.value) < 2**31
            for c in bounds
        ):
            continue
        start, end, stride = (c.value for c in bounds)
        if stride <= 0 or start > end:
            continue
        final = end - (end - start) % stride
        if _prove(
            fn,
            cmp.left,
            Const(final, "number"),
            loop=(branch.true_target, branch.false_target, last),
        ):
            result.add(header.id)
    return result


def rematch_sites(
    pts: PointsToResult,
    parse: Callable[[str], list[str] | None],
) -> set[CallSiteId]:
    """A successful capture of a digit sequence with literal separators can
    be split by the same pattern. The caller also checks capture non-nilness.
    """
    result = set()
    for fid, fn in pts.program.functions.items():
        if fn.has_degraded_control_flow:
            continue
        definitions = defaultdict(list)
        matches = {}
        for bb in fn.blocks:
            for idx, op in enumerate(bb.instructions):
                site = CallSiteId(fid, bb.id, idx)
                for i, dst in enumerate(_writes(op)):
                    definitions[dst].append((site, i))
                if (
                    isinstance(op, Call)
                    and len(op.args) == 2
                    and op.is_method
                    and pts.external_calls.get(site) == {"*:match"}
                    and not pts.call_targets.get(site)
                    and isinstance(op.args[1], Const)
                    and op.args[1].kind == "string"
                ):
                    matches[site] = op
        for site, op in matches.items():
            src, pattern = op.args
            if not _local(fn, src) or src.name in fn.params or len(definitions[src]) != 1:
                continue
            producer, slot = definitions[src][0]
            if producer not in matches:
                continue
            captures = parse(matches[producer].args[1].value)
            if not captures or slot >= len(captures):
                continue
            body = captures[slot]
            if (
                body.startswith("%d+")
                and body.endswith("%d+")
                and all(c in "-/: " for c in body.replace("%d+", ""))
                and pattern.value == body.replace("%d+", "(%d+)")
            ):
                result.add(site)
    return result

"""Prove anchored digit matches inside inline table.sort comparators.

Use a bounded, path-sensitive analysis only for candidate sorting functions.
A fresh table must stay private and receive exclusively digit-prefixed strings.
Track its shape from the allocation through the first local binding. Further
aliases, unmodelled writes and calls invalidate the proof. A private numeric
key map can supply string prefixes via pairs and tostring. Only positive
finite keys qualify, since negative zero, infinity and NaN need not start
with a digit. Numeric bounds assume standard int64/binary64 Lua builds.
"""

from __future__ import annotations

from dataclasses import dataclass

from rimeguard.analysis.points_to import CallSiteId, ExternalObj, PointsToResult, qualify_func_id
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Branch,
    Call,
    Const,
    FuncRef,
    GetField,
    GetIndex,
    NewTable,
    Return,
    SetField,
    SetIndex,
    UnaryOp,
    UnsupportedStmt,
    Var,
)


class _Unknown(Exception):
    """An unproved operation invalidates the entire candidate."""


@dataclass(frozen=True)
class _Num:
    # For finite values, bound is an upper bound, not an absolute magnitude.
    bound: int | None = None
    positive: bool = False
    nonnegative: bool = False
    at_least_one: bool = False


_SMALL = 2**32
_LARGE = 2**63
_TABLES = {"empty", "keys", "strings", "list"}
_NUMERIC = {"inf", "-inf", "nan"}


def _value(env, op):
    if isinstance(op, Const):
        if op.kind == "string":
            return "prefix" if op.value and op.value[0] in "0123456789" else "string"
        if op.kind == "number":
            if op.value == float("inf"):
                return "inf"
            return _Num(
                _SMALL if op.value <= _SMALL else None, op.value > 0, op.value >= 0, op.value >= 1
            )
    return env.get(op)


def _binary(op, a, b):
    if a in _TABLES or b in _TABLES:
        raise _Unknown
    if op.op == ".." and b in {"string", "prefix"} and a in {"string", "prefix"}:
        return a
    if op.op == "+" and isinstance(a, _Num) and isinstance(b, _Num):
        if a.bound == b.bound == _SMALL and a.positive and b.positive:
            return _Num(_LARGE, True, True, a.at_least_one or b.at_least_one)
        # Integer addition can wrap. It still produces a number, useful for
        # comparing a loop counter against an infinite limit.
        if b.positive and b.bound is not None:
            return _Num()
    if op.op == "/" and isinstance(a, _Num) and isinstance(b, _Num) and b.at_least_one:
        return _Num(a.bound, nonnegative=a.nonnegative)
    if op.op == "%" and a == "inf" and isinstance(b, _Num):
        return "nan"
    if op.op in {"==", "~="} and (a == "nan" or b == "nan"):
        return op.op == "~="
    if op.op == "<=" and isinstance(a, _Num) and b == "inf":
        return True
    if isinstance(op.right, Const):
        if op.right.kind == "string" and op.right.value == "number":
            if op.op in {"==", "~="} and a in {"numeric-type", "other-type"}:
                return (a == "numeric-type") == (op.op == "==")
        if op.right.kind == "number":
            if op.op == ">" and a == "inf" and op.right.value < float("inf"):
                return True
            if op.op == "<=" and (
                a == "-inf"
                or isinstance(a, _Num)
                and a.bound is not None
                and a.bound <= op.right.value
            ):
                return True
    return None


def _refine(env, bb, truth):
    """Use only fresh predicates immediately preceding their branch."""
    cond = bb.terminator.cond
    old = _value(env, cond)
    if isinstance(old, bool):
        return old == truth
    if not isinstance(cond, Var) or not cond.is_temp:
        return True
    env[cond] = truth
    if old == "optional-string" and truth:
        env[cond] = "string"
    if not bb.instructions:
        return True
    op = bb.instructions[-1]
    if not isinstance(op, BinaryOp) or op.dst != cond or not isinstance(op.left, Var):
        return True
    a, b = _value(env, op.left), _value(env, op.right)
    if isinstance(a, _Num):
        if (
            (op.op == ">" and truth or op.op == "<=" and not truth)
            and isinstance(op.right, Const)
            and op.right.kind == "number"
            and op.right.value >= 0
        ):
            env[op.left] = _Num(a.bound, True, True, a.at_least_one or op.right.value >= 1)
        elif op.op == "<=" and truth and isinstance(b, _Num) and b.bound:
            env[op.left] = _Num(b.bound, a.positive, a.nonnegative, a.at_least_one)
    if op.op == "==" and not truth and op.right == Const(0, "number") and len(bb.instructions) >= 2:
        mod = bb.instructions[-2]
        if (
            isinstance(mod, BinaryOp)
            and mod.op == "%"
            and mod.dst == op.left
            and mod.right == Const(2, "number")
            and isinstance(mod.left, Var)
            and isinstance(n := env.get(mod.left), _Num)
        ):
            # Every binary64 value >= 2**63 is an even integer. Lua integers
            # are already <= 2**63-1. Nonfinite numbers are separate cases.
            env[mod.left] = _Num(_LARGE, n.positive, n.nonnegative, n.at_least_one)
    return True


class _Proof:
    def __init__(self, pts, goal):
        self.pts = pts
        self.goal = goal
        self.budget = 200_000
        self.reached = False
        self.helpers = set()

    def _call(self, site, call, env, helper):
        args = [_value(env, x) for x in call.args]
        target = env.get(call.callee)
        if isinstance(call.callee, Var) and call.callee.is_global:
            target = call.callee.name
        if target == "iterator" and isinstance(call.callee, Var) and call.callee.is_temp:
            return _Num(None, True)  # Only used in the generic-for body.
        if (
            target == "pairs"
            and args in (["keys"], ["empty"])
            and call.dsts
            and call.dsts[0].name.startswith("%iter_fn")
        ):
            return "iterator"
        if (
            target == "table.insert"
            and len(args) == 2
            and args[0] in {"empty", "list"}
            and args[1] == "prefix"
        ):
            env[call.args[0]] = "list"
            return None
        if site == self.goal and target == "table.sort" and args[0] in {"empty", "list"}:
            self.reached = True
            return None
        if (
            target == "table.concat"
            and args
            and args[0] in {"empty", "list"}
            and not _TABLES.intersection(args[1:])
        ):
            return "string"
        if _TABLES.intersection(args) or target in _TABLES:
            raise _Unknown
        if target == "type" and len(args) == 1:
            if isinstance(args[0], _Num) or args[0] in _NUMERIC:
                return "numeric-type"
            if args[0] == "other":
                return "other-type"
        if target == "tostring" and len(args) == 1:
            return "prefix" if isinstance(args[0], _Num) and args[0].positive else "string"
        if target == "math.floor" and len(args) == 1:
            if isinstance(args[0], _Num):
                return _Num(args[0].bound, nonnegative=args[0].nonnegative)
            return args[0] if args[0] in _NUMERIC else None
        if target == "math.sqrt" and len(args) == 1:
            if args[0] == "inf":
                return "inf"
            if isinstance(args[0], _Num) and args[0].bound and args[0].nonnegative:
                return _Num(_SMALL)
        if (
            call.is_method
            and call.method_name == "sub"
            and args
            and args[0] in {"string", "prefix"}
        ):
            return "string"
        if isinstance(target, FuncRef) and not helper:
            fid = qualify_func_id(self.pts.program.func_to_module[site.qfunc_id], target.func_id)
            if self.pts.call_targets.get(site) != {fid}:
                raise _Unknown
            parent = self.pts.program.functions[site.qfunc_id]
            fields = frozenset(
                Var(x.name, is_upvalue=True, owner_func=parent.func_id)
                for x, v in env.items()
                if v == "strings" and x.name in parent.captured_vars
            )
            if (fid, fields) not in self.helpers:
                self.run(fid, dict.fromkeys(fields, "strings"), True)
                self.helpers.add((fid, fields))
            return "string"
        raise _Unknown

    def run(self, fid, initial, helper=False):
        fn = self.pts.program.functions[fid]
        if fn.has_degraded_control_flow or len(fn.blocks) > 128:
            raise _Unknown
        pending = [(fn.entry_id, initial)]
        visited = set()
        while pending:
            block, env = pending.pop()
            bb = fn.blocks[block]
            self.budget -= len(bb.instructions) + len(env) + 1
            if self.budget < 0:
                raise _Unknown
            key = block, frozenset(env.items())
            if key in visited:
                continue
            visited.add(key)
            for i, op in enumerate(bb.instructions):
                dst = getattr(op, "dst", None)
                value = None
                if isinstance(op, UnsupportedStmt):
                    raise _Unknown
                if isinstance(op, NewTable):
                    value = "empty"
                if isinstance(op, Assign):
                    value = op.src if isinstance(op.src, FuncRef) else _value(env, op.src)
                    if value in _TABLES:
                        if not op.src.is_temp:
                            raise _Unknown
                        del env[op.src]
                if isinstance(op, (SetField, SetIndex)):
                    old = env.get(op.base)
                    if (
                        isinstance(op, SetField)
                        and old in {"empty", "strings"}
                        and isinstance(op.value, Const)
                        and op.value.kind == "string"
                    ):
                        env[op.base] = "strings"
                    elif (
                        isinstance(op, SetIndex)
                        and old in {"empty", "keys"}
                        and isinstance(n := _value(env, op.index), _Num)
                        and n.positive
                        and _value(env, op.value) not in _TABLES
                    ):
                        env[op.base] = "keys"
                    else:
                        raise _Unknown
                if isinstance(op, GetIndex):
                    if _value(env, op.index) in _TABLES:
                        raise _Unknown
                    if env.get(op.base) == "strings":
                        value = "optional-string"
                if isinstance(op, GetField):
                    if (
                        isinstance(op.base, Var)
                        and op.base.is_global
                        and op.base.name in {"table", "math"}
                    ):
                        value = f"{op.base.name}.{op.field}"
                if isinstance(op, BinaryOp):
                    value = _binary(op, _value(env, op.left), _value(env, op.right))
                if isinstance(op, UnaryOp) and env.get(op.operand) in _TABLES:
                    raise _Unknown
                if isinstance(op, Call):
                    value = self._call(CallSiteId(fid, block, i), op, env, helper)
                    for d in op.dsts:
                        if d.is_global or d.is_upvalue or d.name in fn.captured_vars:
                            raise _Unknown
                        env.pop(d, None)
                    dst = op.dsts[0] if op.dsts else None
                if dst is not None:
                    if (
                        dst.is_global
                        or dst.is_upvalue
                        or (dst.name in fn.captured_vars and value != "strings")
                    ):
                        raise _Unknown
                    env.pop(dst, None)
                    if value is not None:
                        env[dst] = value
            term = bb.terminator
            # A helper returning extra values can change table.insert's
            # arity when used in the final argument position.
            if helper and not bb.successors():
                if (
                    not isinstance(term, Return)
                    or len(term.values) != 1
                    or _value(env, term.values[0]) not in {"prefix", "string"}
                ):
                    raise _Unknown
            for succ in bb.successors():
                out = env.copy()
                if (
                    isinstance(term, Branch)
                    and term.true_target != term.false_target
                    and not _refine(out, bb, succ == term.true_target)
                ):
                    continue
                pending.append((succ, out))


def safe_sort_matches(pts: PointsToResult, rebound_builtins: set[str]) -> set[CallSiteId]:
    """Prove all calls of an anonymous comparator receive digit-prefixed values."""
    if (
        not pts.converged
        or pts.external_fields_truncated
        or rebound_builtins.intersection(
            {
                "type",
                "pairs",
                "tonumber",
                "tostring",
                "table",
                "math",
                "string",
                "string.match",
                "string.sub",
            }
        )
    ):
        return set()
    goals = [
        site
        for site, names in pts.external_calls.items()
        if names == {"table.sort"} and not pts.call_targets.get(site)
    ]
    if not goals:
        return set()
    functions = pts.program.functions
    libs = {ExternalObj("table"), ExternalObj("math")}
    for fid, fn in functions.items():
        for bb in fn.blocks:
            for op in bb.instructions:
                if (
                    isinstance(op, (SetField, SetIndex))
                    and isinstance(op.base, Var)
                    and libs.intersection(pts.points_to(fid, op.base))
                ):
                    return set()
                if isinstance(op, Call) and any(
                    isinstance(a, Var) and libs.intersection(pts.points_to(fid, a)) for a in op.args
                ):
                    return set()
    result = set()
    for goal in goals:
        fid = goal.qfunc_id
        outer = functions[fid]
        call = outer.blocks[goal.block_id].instructions[goal.inst_idx]
        if (
            not isinstance(call, Call)
            or len(call.args) != 2
            or not isinstance(call.args[1], FuncRef)
            or len(outer.params) > 1
        ):
            continue
        comp = qualify_func_id(pts.program.func_to_module[fid], call.args[1].func_id)
        fn = functions[comp]
        if (
            not fn.is_anonymous
            or len(fn.params) != 2
            or fn.has_degraded_control_flow
            or len(fn.blocks) != 1
        ):
            continue
        params = {Var(x, owner_func=fn.func_id) for x in fn.params if x not in fn.captured_vars}
        matches = set()
        for i, op in enumerate(fn.blocks[0].instructions):
            if isinstance(op, Call):
                if params.intersection(op.dsts):
                    break
                if (
                    op.is_method
                    and op.method_name == "match"
                    and len(op.args) == 2
                    and op.args[0] in params
                    and isinstance(op.args[1], Const)
                    and op.args[1].value == "^%d+"
                ):
                    matches.add(CallSiteId(comp, 0, i))
                elif op.callee != Var("tonumber", is_global=True):
                    break
            elif (
                isinstance(op, (SetField, SetIndex, UnsupportedStmt))
                or getattr(op, "dst", None) in params
            ):
                break
        else:
            if not matches:
                continue
            proof = _Proof(pts, goal)
            try:
                if outer.params:
                    arg = Var(outer.params[0], owner_func=outer.func_id)
                    if arg.name in outer.captured_vars:
                        continue
                    # Separate exceptional IEEE values. In particular, an
                    # unbounded comparison against +inf can make an otherwise
                    # possible insertion unreachable. Visit every loop state
                    # to a fixed point or discard the proof on budget exhaustion.
                    for kind in ("other", _Num(0), _Num(None, True, True), "inf", "-inf", "nan"):
                        proof.run(fid, {arg: kind})
                else:
                    proof.run(fid, {})
            except _Unknown:
                continue
            if proof.reached:
                result.update(matches)
    return result

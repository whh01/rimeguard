"""Small finite domains for proving infeasible Lua control-flow edges."""

from __future__ import annotations

import operator
from collections import deque
from dataclasses import dataclass

from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Branch,
    Call,
    Const,
    IRFunction,
    NewTable,
    Operand,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
)

_COMPARE = {
    "==": operator.eq,
    "~=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
# A bounded partition keeps loops cheap. The last bit represents *all*
# lengths >= 32, so only comparisons with smaller constants can split it.
_TAIL = 32
_ALL = (1 << (_TAIL + 1)) - 1


def _entry_lengths(fn: IRFunction) -> set[Var]:
    """Only trust immediate lengths of fresh, plain tables in the entry block.

    No assumption about a dense sequence or the number of varargs is needed.
    A call, alias escape or other intervening instruction loses freshness:
    __len can return a fractional or even negative number.
    """
    fresh = None
    length = None
    candidates = set()
    for inst in fn.blocks[fn.entry_id].instructions:
        if isinstance(inst, NewTable):
            fresh = inst.dst
        elif isinstance(inst, (SetField, SetIndex)) and inst.base == fresh:
            continue  # Constructor fields written to the fresh table.
        elif isinstance(inst, Assign) and inst.src == fresh and not inst.dst.is_global:
            fresh = inst.dst
        elif isinstance(inst, UnaryOp) and inst.op == "#" and inst.operand == fresh:
            length = inst.dst
            candidates.add(length)
            fresh = None
            continue
        else:
            if isinstance(inst, Assign) and inst.src == length:
                dst = inst.dst
                if not (dst.is_global or dst.is_upvalue or dst.name in fn.captured_vars):
                    candidates.add(dst)
            fresh = None
        length = None
    return candidates


def infeasible_length_edges(fn: IRFunction) -> set[tuple[int, int]]:
    """Return branch edges impossible for a stable, non-negative integer length.

    Track each immutable length independently. Unmodelled conditions allow
    both edges. Join by union and decide infeasibility only at fixed point.
    """
    if not fn.blocks or fn.has_degraded_control_flow or fn.is_synthetic:
        return set()
    candidates = _entry_lengths(fn)
    if not candidates:
        return set()
    written = set()
    tests: dict[Var, dict[int, int]] = {}
    for block in fn.blocks:
        for inst in block.instructions:
            dsts = inst.dsts if isinstance(inst, Call) else (getattr(inst, "dst", None),)
            for dst in dsts:
                if dst in candidates:
                    if dst in written:
                        candidates.remove(dst)
                    written.add(dst)
        term = block.terminator
        if not isinstance(term, Branch) or not block.instructions:
            continue
        test = block.instructions[-1]
        if (
            not isinstance(test, BinaryOp)
            or test.dst != term.cond
            or test.op not in _COMPARE
            or term.true_target == term.false_target
        ):
            continue
        var, literal = test.left, test.right
        if isinstance(var, Const):
            var, literal = literal, var
        if (
            var not in candidates
            or not isinstance(literal, Const)
            or literal.kind != "number"
            or not isinstance(literal.value, int)
            or not 0 <= literal.value < _TAIL
        ):
            continue
        compare = _COMPARE[test.op]
        n = literal.value
        tests.setdefault(var, {})[block.id] = sum(
            1 << i
            for i in range(_TAIL + 1)
            if (compare(i, n) if var == test.left else compare(n, i))
        )

    impossible = set()
    # Bound the number of worklist passes even for generated Lua.
    for var in [v for v in tests if v in candidates][:8]:
        masks = tests[var]
        incoming = {fn.entry_id: _ALL}
        pending = deque([fn.entry_id])
        while pending:
            source = pending.popleft()
            block = fn.blocks[source]
            for target in block.successors():
                values = incoming[source]
                if source in masks:
                    mask = masks[source]
                    values &= mask if target == block.terminator.true_target else ~mask
                old = incoming.get(target, 0)
                if values & ~old:
                    incoming[target] = old | values
                    pending.append(target)
        for source, mask in masks.items():
            if source in incoming:
                branch = fn.blocks[source].terminator
                if not incoming[source] & mask:
                    impossible.add((source, branch.true_target))
                if not incoming[source] & ~mask:
                    impossible.add((source, branch.false_target))
    return impossible


# Floating point comparisons need a fourth outcome. In particular, failing
# both x < 0 and x > 0 does not imply x == 0.
_NEG, _ZERO, _POS, _NAN = 1, 2, 4, 8
_ANY = _NEG | _ZERO | _POS | _NAN
_TRUE_SIGNS = {
    "<": _NEG,
    ">": _POS,
    "==": _ZERO,
    "~=": _ANY ^ _ZERO,
    "<=": _NEG | _ZERO,
    ">=": _POS | _ZERO,
}


def _signs(op: str, left: int, right: int) -> int:
    """Overapproximate floating results, allowing underflow, infinities and NaN."""
    if left == _NAN or right == _NAN:
        return _NAN
    if op == "square":
        return _ZERO | _NAN | (_POS if left & (_POS | _NEG) else 0)
    if op == "*":
        result = _ZERO | _NAN
        if left & right & (_POS | _NEG):
            result |= _POS
        if (left & _POS and right & _NEG) or (left & _NEG and right & _POS):
            result |= _NEG
        return result
    if op == "-":
        right = ((right & _POS) >> 2) | ((right & _NEG) << 2)
    return left | right | _ZERO | _NAN


@dataclass(frozen=True)
class _Number:
    index: int
    floating: bool


@dataclass(frozen=True)
class _Test:
    # A Var denotes a type test of an immutable parameter. Otherwise this
    # predicate compares a numeric expression to zero.
    subject: Var | _Number
    mask: int


@dataclass
class _Path:
    values: dict[Var, _Number | _Test | Var | bool]
    signs: list[int]
    operations: list[tuple[int, str, int, int]]

    def copy(self) -> _Path:
        return _Path(self.values.copy(), self.signs.copy(), self.operations.copy())

    def number(self, signs: int, floating: bool) -> _Number:
        result = _Number(len(self.signs), floating)
        self.signs.append(signs)
        return result

    def numeric(self, operand: Operand) -> _Number | None:
        if isinstance(operand, Const) and operand.kind == "number":
            v = operand.value
            signs = _NEG if v < 0 else _POS if v > 0 else _ZERO
            return self.number(signs, isinstance(v, float))
        if isinstance(operand, Var):
            value = self.values.get(operand)
            if isinstance(value, _Number):
                return value
        return None

    def binary(self, inst: BinaryOp) -> _Number | _Test | None:
        left, right, op = inst.left, inst.right, inst.op
        if isinstance(right, Const):
            if right.kind == "string" and right.value == "number" and op in {"==", "~="}:
                tested = self.values.get(left)
                if isinstance(tested, Var):
                    return _Test(tested, int(op == "=="))
            if right.kind == "number" and right.value == 0 and op in _TRUE_SIGNS:
                value = self.numeric(left)
                if value is not None:
                    return _Test(value, _TRUE_SIGNS[op])
        if op not in {"+", "-", "*", "^"}:
            return None
        a, b = self.numeric(left), self.numeric(right)
        if a is None or b is None:
            return None  # Either operand might have an arithmetic metamethod.
        if op == "^":
            if not isinstance(right, Const) or right.value != 2:
                return self.number(_ANY, True)
            op = "square"
        elif not (a.floating or b.floating):
            return self.number(_ANY, False)  # Lua integers can wrap.
        result = self.number(_signs(op, self.signs[a.index], self.signs[b.index]), True)
        self.operations.append((result.index, op, a.index, b.index))
        return result

    def assume(self, condition: Operand, truth: bool) -> bool:
        test = self.values.get(condition)
        if isinstance(test, bool):
            return test == truth
        if not isinstance(test, _Test):
            return True
        self.values[condition] = truth
        if isinstance(test.subject, Var):
            if truth == bool(test.mask) and test.subject not in self.values:
                self.values[test.subject] = self.number(_ANY, False)
            return True
        index = test.subject.index
        old = self.signs[index]
        self.signs[index] &= test.mask if truth else ~test.mask
        if not self.signs[index]:
            return False
        if old != self.signs[index]:
            # Revisit dependent expressions in definition order. Earlier
            # path tests still constrain their results after intersection.
            for dst, op, a, b in self.operations:
                if dst > index:
                    self.signs[dst] &= _signs(op, self.signs[a], self.signs[b])
                    if not self.signs[dst]:
                        return False
        return True


def infeasible_sign_edges(fn: IRFunction) -> set[tuple[int, int]]:
    """Find contradictions between zero tests and arithmetic on checked numbers.

    Requires the caller to verify the standard global type function. Explore
    short-circuit branches separately, retaining only non-captured locals.
    Exhausting either the graph or work budget discards the entire proof.
    """
    if not fn.params or fn.has_degraded_control_flow or fn.is_synthetic:
        return set()
    # Only floating-point operations have useful sign constraints.
    if not any(
        isinstance(i, BinaryOp)
        and (
            i.op == "^"
            or any(isinstance(x, Const) and isinstance(x.value, float) for x in (i.left, i.right))
        )
        for b in fn.blocks
        for i in b.instructions
    ):
        return set()
    params = {Var(p, owner_func=fn.func_id) for p in fn.params if p not in fn.captured_vars}
    type_fn = Var("type", is_global=True)
    has_test = False
    for block in fn.blocks:
        for inst in block.instructions:
            if isinstance(inst, Call):
                params.difference_update(inst.dsts)
                has_test |= inst.callee == type_fn
            else:
                params.discard(getattr(inst, "dst", None))
    if not params or not has_test:
        return set()

    possible = set()
    pending = [(fn.entry_id, _Path({}, [], []), frozenset())]
    budget = 200_000
    while pending:
        source, path, visited = pending.pop()
        if source in visited:
            return set()
        block = fn.blocks[source]
        budget -= 1 + len(visited) + len(block.instructions) + len(path.values) + len(path.signs)
        if budget < 0:
            return set()
        for inst in block.instructions:
            dst = getattr(inst, "dst", None)
            value = None
            if isinstance(inst, Call):
                for dest in inst.dsts:
                    path.values.pop(dest, None)
                if (
                    inst.callee == type_fn
                    and inst.dsts
                    and len(inst.args) == 1
                    and inst.args[0] in params
                ):
                    dst, value = inst.dsts[0], inst.args[0]
            elif isinstance(inst, Assign):
                value = path.values.get(inst.src)
            elif isinstance(inst, BinaryOp):
                value = path.binary(inst)
            elif isinstance(inst, UnaryOp) and inst.op == "-":
                arg = path.numeric(inst.operand)
                if arg is not None:
                    value = path.number(_ANY, arg.floating)
            if dst is not None:
                path.values.pop(dst, None)
                if value is not None and not (
                    dst.is_global or dst.is_upvalue or dst.name in fn.captured_vars
                ):
                    path.values[dst] = value
        term = block.terminator
        for target in block.successors():
            out = path
            if isinstance(term, Branch) and term.true_target != term.false_target:
                out = path.copy()
                if not out.assume(term.cond, target == term.true_target):
                    continue
            possible.add((source, target))
            pending.append((target, out, visited | {source}))
    return {
        (bb.id, target)
        for bb in fn.blocks
        if isinstance(bb.terminator, Branch)
        for target in bb.successors()
        if (bb.id, target) not in possible
    }

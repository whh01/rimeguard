"""Infer decimal alphabets through private Lua helpers and length-bounded loops."""

from __future__ import annotations

import re
from collections import defaultdict

from rimeguard.analysis.points_to import CallSiteId, PointsToResult, TableObj
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Branch,
    Call,
    Const,
    Exit,
    GetField,
    GetIndex,
    NewTable,
    Return,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
)

_ONE = Const(1, "number")
_NULLABLE_PREFIX = re.compile(r"\^?(?:\((?:%d|%\.|-)[*?]\))+")


def matches_empty_prefix(pattern: str) -> bool:
    """A sequence of optional single-atom captures can always match at byte one."""
    return _NULLABLE_PREFIX.fullmatch(pattern) is not None


class _Unknown(Exception):
    """There is no proof within the supported subset or traversal budget."""


def _require(condition):
    if not condition:
        raise _Unknown


def _local(fn, value):
    return (
        isinstance(value, Var)
        and not value.is_global
        and not value.is_upvalue
        and value.name not in fn.captured_vars
        and not fn.has_degraded_control_flow
    )


def _writes(op):
    return op.dsts if isinstance(op, Call) else (getattr(op, "dst", None),)


class _Digits:
    def __init__(self, pts, private, parse):
        self.pts = pts
        self.private = private
        self.parse = parse
        self.functions = pts.program.functions
        self.callers = defaultdict(list)
        self.stores = defaultdict(list)
        self.escaped = set()
        self.preds = {}
        self.defs = defaultdict(list)
        for site, targets in pts.call_targets.items():
            for target in targets:
                self.callers[target].append(site)
        # A field summary is usable only for private tables with all writes
        # visible, including writes through aliases and dynamic indices.
        for fid, fn in self.functions.items():
            if fn.is_synthetic:
                continue
            self.preds[fid] = fn.predecessors()
            for bb in fn.blocks:
                for i, op in enumerate(bb.instructions):
                    site = CallSiteId(fid, bb.id, i)
                    for v in _writes(op):
                        if v:
                            self.defs[fid, v].append(site)
                    escaped = ()
                    if isinstance(op, (SetField, SetIndex)):
                        if isinstance(op.base, Var):
                            for obj in pts.points_to(fid, op.base):
                                if isinstance(obj, TableObj):
                                    self.stores[obj].append(site)
                        escaped = (op.value,)
                    elif isinstance(op, Assign) and not _local(fn, op.dst):
                        escaped = (op.src,)
                    elif isinstance(op, Call) and not (
                        (
                            pts.call_targets.get(site)
                            and pts.call_targets[site] <= private
                            and not pts.external_calls.get(site)
                        )
                        or pts.external_calls.get(site) == {"table.concat"}
                    ):
                        escaped = op.args
                    self.escape(fid, escaped)
                if fid not in private and isinstance(bb.terminator, Return):
                    self.escape(fid, bb.terminator.values)

    def escape(self, fid, args):
        for a in args:
            if isinstance(a, Var):
                self.escaped.update(
                    o for o in self.pts.points_to(fid, a) if isinstance(o, TableObj)
                )

    def op(self, site):
        return self.functions[site.qfunc_id].blocks[site.block_id].instructions[site.inst_idx]

    def builtin(self, site, name):
        exts = self.pts.external_calls.get(site)
        if not exts or self.pts.call_targets.get(site):
            return False
        op = self.op(site)
        if not isinstance(op, Call):
            return False
        if op.is_method:
            return (
                name.startswith("string.")
                and exts == {"*:" + name[7:]}
                and (
                    not isinstance(op.receiver, Var)
                    or not self.pts.points_to(site.qfunc_id, op.receiver)
                )
            )
        if exts != {name}:
            return False
        if "." not in name:
            return op.callee == Var(name, is_global=True)
        lib, member = name.split(".")
        definitions = self.defs[site.qfunc_id, op.callee]
        if len(definitions) != 1:
            return False
        read = self.op(definitions[0])
        return (
            isinstance(read, GetField)
            and read.dst.is_temp
            and read.base == Var(lib, is_global=True)
            and read.field == member
        )

    def unique(self, fid, var):
        locations = self.defs[fid, var]
        _require(len(locations) == 1 and _local(self.functions[fid], var))
        return locations[0]

    def loop_string(self, site):
        fid = site.qfunc_id
        fn = self.functions[fid]
        call = self.op(site)
        body = fn.blocks[site.block_id]
        _require(
            body.label == "for_body"
            and len(call.args) == 1
            and call.callee == Var("tonumber", is_global=True)
        )
        sub_site = self.unique(fid, call.args[0])
        sub = self.op(sub_site)
        _require(
            sub_site.block_id == body.id
            and self.builtin(sub_site, "string.sub")
            and len(sub.args) == 3
            and sub.dsts[0] == call.args[0]
        )
        text, start, stop = sub.args
        _require(_local(fn, text))
        preds = self.preds[fid]
        _require(len(preds[body.id]) == 1)
        head = fn.blocks[preds[body.id][0]]
        _require(
            head.label == "for_header"
            and len(head.instructions) == 1
            and isinstance(head.terminator, Branch)
            and head.terminator.true_target == body.id
        )
        test = head.instructions[0]
        _require(
            isinstance(test, BinaryOp) and test.op == "<=" and test.dst == head.terminator.cond
        )
        index = test.left
        if start != index or stop != index:
            for v in (start, stop):
                neg = self.op(self.unique(fid, v))
                _require(isinstance(neg, UnaryOp) and neg.op == "-" and neg.operand == index)
        bound = self.unique(fid, test.right)
        length = self.op(bound)
        _require(
            (isinstance(length, UnaryOp) and length.op == "#" and length.operand == text)
            or (
                self.builtin(bound, "string.len")
                and length.args == (text,)
                and length.dsts[0] == test.right
            )
        )
        # Require the initial definition and unit increment generated by
        # numeric-for. No intervening write may shorten the iterated string.
        _require(
            len(preds[head.id]) == 2
            and bound.block_id in preds[head.id]
            and len(self.defs[fid, index]) == 2
            and _local(fn, index)
        )
        pre = fn.blocks[bound.block_id]
        init = pre.instructions[-1]
        _require(isinstance(init, Assign) and init.dst == index and init.src == _ONE)
        latch = fn.blocks[next(p for p in preds[head.id] if p != pre.id)]
        _require(len(latch.instructions) >= 2)
        step, update = latch.instructions[-2:]
        _require(
            isinstance(step, BinaryOp)
            and step.op == "+"
            and step.left == index
            and step.right == _ONE
            and isinstance(update, Assign)
            and update.dst == index
            and update.src == step.dst
        )
        seen = {head.id}
        todo = [latch.id, body.id]
        while todo:
            bid = todo.pop()
            if bid in seen:
                continue
            seen.add(bid)
            _require(bid != pre.id and bid != fn.entry_id)
            _require(all(text not in _writes(op) for op in fn.blocks[bid].instructions))
            todo.extend(preds[bid])
        _require(all(text not in _writes(op) for op in pre.instructions[bound.inst_idx + 1 :]))
        return text

    def reaching(self, site, v):
        """Find last definitions on every path, stopping at function inputs."""
        fid = site.qfunc_id
        fn = self.functions[fid]
        _require(_local(fn, v))
        seen = set()
        todo = [(site.block_id, site.inst_idx)]
        found = set()
        while todo:
            bid, end = todo.pop()
            if (bid, end) in seen:
                continue
            seen.add((bid, end))
            ops = fn.blocks[bid].instructions
            for i in range(end - 1, -1, -1):
                if v in _writes(ops[i]):
                    found.add(CallSiteId(fid, bid, i))
                    break
            else:
                if bid == fn.entry_id:
                    _require(
                        fid in self.private and fn.params.count(v.name) == 1 and self.callers[fid]
                    )
                    found.add(None)
                todo.extend((p, len(fn.blocks[p].instructions)) for p in self.preds[fid][bid])
        _require(found)
        return found

    def inputs(self, fid, v):
        index = self.functions[fid].params.index(v.name)
        for caller in (
            [self.context[-1][1]]
            if self.context and self.context[-1][0] == fid
            else self.callers[fid]
        ):
            call = self.op(caller)
            _require(isinstance(call, Call) and len(call.args) > index)
            yield caller, call.args[index]

    def table_source(self, site, v, objects, depth=0):
        """Points-to is a may-set. Also exclude unknown roots on any incoming path."""
        self.budget -= 1
        _require(self.budget >= 0 and depth < 40)
        if v == Const(None, "nil"):
            return  # A read from nil would not return.
        for src in self.reaching(site, v):
            if src is None:
                for caller, arg in self.inputs(site.qfunc_id, v):
                    self.table_source(caller, arg, objects, depth + 1)
                continue
            op = self.op(src)
            if isinstance(op, Assign):
                self.table_source(src, op.src, objects, depth + 1)
            elif isinstance(op, NewTable):
                _require(TableObj(op.site_id) in objects)
            elif isinstance(op, Call):
                targets = self.pts.call_targets.get(src, set())
                _require(
                    len(targets) == 1
                    and targets <= self.private
                    and not self.pts.external_calls.get(src)
                    and op.dsts[0] == v
                )
                target = next(iter(targets))
                for block in self.functions[target].blocks:
                    term = block.terminator
                    if isinstance(term, Return) and term.values:
                        end = CallSiteId(target, block.id, len(block.instructions))
                        self.table_source(end, term.values[0], objects, depth + 1)
            else:
                raise _Unknown

    def field(self, site, base, field, optional, signed=False):
        fid = site.qfunc_id
        _require(isinstance(base, Var))
        objects = self.pts.points_to(fid, base)
        _require(objects and not objects & self.escaped)
        self.table_source(site, base, objects)
        for obj in objects:
            _require(isinstance(obj, TableObj) and not obj.site_id.startswith("ENV_SITE@"))
            relevant = []
            for s in self.stores[obj]:
                write = self.op(s)
                if field is None or isinstance(write, SetIndex) or write.field == field:
                    relevant.append(s)
                    self.digits(s, write.value, optional, signed)
            if not optional:
                # A singleton record returned directly by a constructor
                # must have an unconditional store before its only return.
                _require(len(relevant) == 1 and len(objects) == 1)
                s = relevant[0]
                store = self.op(s)
                fn = self.functions[s.qfunc_id]
                _require(
                    isinstance(store, SetField)
                    and len(fn.blocks) == 1
                    and isinstance(fn.blocks[0].terminator, Return)
                    and fn.blocks[0].terminator.values == (store.base,)
                    and self.pts.points_to(s.qfunc_id, store.base) == {obj}
                    and len(self.defs[s.qfunc_id, store.base]) == 1
                    and any(
                        isinstance(op, NewTable) and op.site_id == obj.site_id
                        for op in fn.blocks[0].instructions[: s.inst_idx]
                    )
                )

    def stripped_sign(self, site, field):
        """Recognize a sign test followed by either tail or unchanged input."""
        fid = site.qfunc_id
        fn = self.functions[fid]
        pred = self.preds[fid]

        def previous(bid):
            _require(len(pred[bid]) == 1)
            return fn.blocks[pred[bid][0]]

        right = fn.blocks[site.block_id]
        _require(right.label == "or_rhs" and len(right.instructions) == 2)
        merge = previous(right.id)
        _require(merge.label == "and_merge" and len(pred[merge.id]) == 2)
        arms = {fn.blocks[i].label: fn.blocks[i] for i in pred[merge.id]}
        _require(arms.keys() == {"and_lhs", "and_rhs"})
        test = previous(arms["and_lhs"].id)
        _require(previous(arms["and_rhs"].id) is test and isinstance(test.terminator, Branch))
        cond = self.op(self.unique(fid, test.terminator.cond))
        if isinstance(cond, Assign):
            cond = self.op(self.unique(fid, cond.src))
        _require(
            isinstance(cond, BinaryOp)
            and cond.op == "=="
            and isinstance(cond.right, Const)
            and cond.right.value == "-"
        )
        first = self.unique(fid, cond.left)
        _require(
            first.block_id == test.id
            and self.builtin(first, "string.sub")
            and self.op(first).args[1:] == (_ONE, _ONE)
        )
        original_site = self.unique(fid, self.op(first).args[0])
        _require(original_site.block_id == test.id)
        orig = self.op(original_site)
        _require(
            isinstance(orig, GetField) and (orig.base, orig.field) == (field.base, field.field)
        )
        # RHS of 'and' must be truthy on normal return, otherwise 'or'
        # would also fall back for signed strings.
        ops = arms["and_rhs"].instructions
        _require(
            len(ops) >= 2
            and isinstance(ops[-1], Assign)
            and isinstance(ops[-2], Call)
            and ops[-2].dsts
            and ops[-2].dsts[0] == ops[-1].src
            and self.builtin(CallSiteId(fid, arms["and_rhs"].id, len(ops) - 2), "string.sub")
        )
        _require(
            all(
                not isinstance(op, (SetField, SetIndex))
                and field.base not in _writes(op)
                and (not isinstance(op, Call) or op is self.op(first) or op is ops[-2])
                for bb in [test, *arms.values(), merge, right]
                for op in (bb.instructions[original_site.inst_idx:] if bb is test else bb.instructions)
            )
        )

    def digits(self, site, v, optional=False, signed=False):
        """Prove digits, possibly empty. Optional permits falsy values.

        The left result of 'and' is necessarily falsy. The left result
        of 'or' is necessarily truthy, so its input may include nil/false.
        A leading minus is permitted only when later removed or excluded.
        """
        self.budget -= 1
        _require(self.budget >= 0 and len(self.active) < 70)
        if isinstance(v, Const):
            _require(
                (v.kind == "string" and re.fullmatch("[0-9]*", v.value))
                or (optional and v.kind == "nil")
            )
            return
        key = (site, v, optional, signed, tuple(self.context))
        if key in self.done:
            return
        _require(key not in self.active)
        self.active.add(key)
        fid = site.qfunc_id
        for s in self.reaching(site, v):
            if s is None:
                for caller, arg in self.inputs(fid, v):
                    self.digits(caller, arg, optional, signed)
                continue
            op = self.op(s)
            if isinstance(op, Assign):
                label = self.functions[fid].blocks[s.block_id].label
                if optional and label == "and_lhs" and op.dst.is_temp:
                    continue
                self.digits(s, op.src, optional or (label == "or_lhs" and op.dst.is_temp), signed)
            elif isinstance(op, (GetField, GetIndex)):
                if (
                    isinstance(op, GetField)
                    and self.functions[fid].blocks[s.block_id].label == "or_rhs"
                ):
                    self.stripped_sign(s, op)
                    self.field(s, op.base, op.field, optional, True)
                else:
                    self.field(
                        s, op.base, op.field if isinstance(op, GetField) else None, optional, signed
                    )
            elif isinstance(op, Call):
                self.call(s, op, op.dsts.index(v), optional, signed)
            else:
                raise _Unknown
        self.active.remove(key)
        self.done.add(key)

    def call(self, s, op, slot, optional, signed):
        args = op.args
        if self.builtin(s, "string.match"):
            _require(len(args) == 2 and isinstance(args[1], Const) and args[1].kind == "string")
            pat = args[1].value
            captures = self.parse(pat)
            _require(
                captures and slot < len(captures) and (optional or matches_empty_prefix(pat))
            )
            body = captures[slot]
            _require(body in {"%d*", "%d+", "%d"} or (signed and body in {"-?%d+", "%-?%d+"}))
            return
        _require(slot == 0 and args)
        if self.builtin(s, "string.sub"):
            # On normal return nil was not passed to the library. Dropping
            # at least the first byte also removes a possible leading sign.
            self.digits(
                s, args[0], True, signed or (len(args) > 1 and args[1] == Const(2, "number"))
            )
        elif self.builtin(s, "string.gsub"):
            _require(len(args) == 3 and isinstance(args[2], Const) and args[2].value == "")
            self.digits(s, args[0], True)
        elif self.builtin(s, "tostring"):
            if self.floor_result(s, args[0]):
                self.uint(s, args[0])
            else:
                self.digits(s, args[0], False, signed)
        elif self.builtin(s, "table.concat"):
            _require(len(args) == 1)
            self.field(s, args[0], None, True)
        else:
            targets = self.pts.call_targets.get(s, set())
            _require(
                len(targets) == 1 and targets <= self.private and not self.pts.external_calls.get(s)
            )
            target = next(iter(targets))
            # Return facts are specialized to this call. Do not infer a
            # recursive contract from its own return value.
            _require((target, s) not in self.context)
            self.context.append((target, s))
            for bb in self.functions[target].blocks:
                term = bb.terminator
                _require(not isinstance(term, Exit))
                if isinstance(term, Return):
                    _require(term.values)
                    self.digits(
                        CallSiteId(target, bb.id, len(bb.instructions)),
                        term.values[0],
                        optional,
                        signed,
                    )

            self.context.pop()

    def floor_result(self, site, v):
        if not isinstance(v, Var):
            return False
        defs = self.defs[site.qfunc_id, v]
        return len(defs) == 1 and self.builtin(defs[0], "math.floor")

    def uint(self, site, v):
        """Bound unsigned integer arithmetic, with induction at positive moduli."""
        self.budget -= 1
        _require(self.budget >= 0 and len(self.numbers) < 50)
        if isinstance(v, Const):
            _require(v.kind == "number" and type(v.value) is int and 0 <= v.value < 2**31)
            return v.value, v.value
        key = (site, v)
        _require(key not in self.numbers)
        self.numbers.add(key)
        bounds = []
        for s in self.reaching(site, v):
            if s is None:
                bounds.extend(self.uint(c, a) for c, a in self.inputs(site.qfunc_id, v))
                continue
            op = self.op(s)
            if s == self.candidate:
                _require(v == op.dsts[0])
                bounds.append((0, 9))
            elif isinstance(op, Assign):
                bounds.append(self.uint(s, op.src))
            elif isinstance(op, BinaryOp) and op.op in {"+", "*", "%"}:
                lo, hi = self.uint(s, op.right)
                if op.op == "%":
                    _require(lo > 0)
                    bounds.append((0, hi - 1))
                    self.dividends.add((s, op.left))
                else:
                    a, b = self.uint(s, op.left)
                    bounds.append((a + lo, b + hi) if op.op == "+" else (a * lo, b * hi))
            elif self.builtin(s, "math.floor"):
                _require(len(op.args) == 1 and op.dsts[0] == v)
                div = self.unique(s.qfunc_id, op.args[0])
                expr = self.op(div)
                _require(isinstance(expr, BinaryOp) and expr.op == "/")
                _, maximum = self.uint(div, expr.left)
                minimum, _ = self.uint(div, expr.right)
                _require(minimum > 0)
                bounds.append((0, maximum))
            else:
                raise _Unknown
        self.numbers.remove(key)
        _require(bounds and max(b for _, b in bounds) < 2**31)
        return min(a for a, _ in bounds), max(b for _, b in bounds)

    def prove(self, site):
        self.context = []
        self.candidate = site
        self.active, self.done, self.numbers, self.dividends = set(), set(), set(), set()
        self.budget = 1024
        text = self.loop_string(site)
        self.digits(site, text)
        checked = set()
        while self.dividends - checked:
            entry = next(iter(self.dividends - checked))
            checked.add(entry)
            self.uint(*entry)


def digit_conversions(
    pts: PointsToResult, private: set[str], rebound: set[str], parse
) -> set[CallSiteId]:
    if rebound & {
        "table",
        "table.concat",
        "math",
        "math.floor",
        "tostring",
        "tonumber",
        "string",
        "string.len",
        "string.match",
        "string.sub",
        "string.gsub",
    }:
        return set()
    candidates = [
        s
        for s, n in pts.external_calls.items()
        if n == {"tonumber"}
        and not pts.call_targets.get(s)
        and pts.program.functions[s.qfunc_id].blocks[s.block_id].label == "for_body"
    ]
    if not candidates:
        return set()
    flow = _Digits(pts, private, parse)
    safe = set()
    for site in candidates:
        try:
            flow.prove(site)
        except _Unknown:
            continue
        safe.add(site)
    return safe

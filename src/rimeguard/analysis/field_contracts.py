"""Prove Rime userdata and lifecycle field contracts at individual IR instructions."""

from __future__ import annotations

from collections import defaultdict

from rimeguard.analysis.points_to import CallSiteId, ExternalObj, FuncObj, PointsToResult, TableObj
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Branch,
    Call,
    Const,
    FuncRef,
    GetField,
    NewTable,
    Operand,
    Return,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
)


class FieldContracts:
    """Identify typed calls without trusting a method name on an arbitrary Lua object."""

    def __init__(self, pts: PointsToResult):
        self.safe_calls: set[CallSiteId] = set()
        self.menu_calls: set[CallSiteId] = set()
        self.safe_reads: set[tuple[str, int, int]] = set()
        self.pts = pts
        self.functions = pts.program.functions
        self.callers = defaultdict(list)
        self.defs = defaultdict(list)
        self.escaped = set()
        self.origins = {}
        self.gsub = {}
        self.stores = defaultdict(lambda: defaultdict(list))
        self.unstable = set()
        self.rebound = set()
        candidates = []
        for site, names in pts.external_calls.items():
            if names == {"*:gsub"} and not pts.call_targets.get(site):
                call = self._instruction(site)
                if (
                    len(call.args) == 3
                    and isinstance(call.args[-1], FuncRef)
                    and isinstance(call.receiver, Var)
                    and not pts.points_to(site.qfunc_id, call.receiver)
                ):
                    module = pts.program.func_to_module[site.qfunc_id]
                    self.gsub[f"{module}::{call.args[-1].func_id}"] = site.qfunc_id
            if pts.call_targets.get(site) or names not in ({"*:get_list"}, {"*:has_menu"}):
                continue
            call = self._instruction(site)
            if not isinstance(call.receiver, Var) or len(call.args) != 1 or not call.is_method:
                continue
            if call.method_name == "has_menu" and self._runtime(
                site.qfunc_id, call.receiver, "CTX"
            ):
                self.menu_calls.add(site)
            if call.method_name == "get_list" and site.inst_idx == 1:
                candidates.append(site)
        for site, targets in pts.call_targets.items():
            for target in targets:
                self.callers[target].append(site)
        counters = []
        captured_reads = []
        for fid, fn in self.functions.items():
            if fn.is_synthetic:
                continue
            fini = self._lifecycle(fid, "fini_call")
            for bb in fn.blocks:
                if len(bb.instructions) >= 2 and isinstance(bb.terminator, Branch):
                    read, test = bb.instructions[-2:]
                    if (
                        isinstance(read, GetField)
                        and isinstance(read.base, Var)
                        and isinstance(test, BinaryOp)
                        and test.op == "=="
                        and test.left == read.dst
                        and test.right == Const(0, "number")
                        and bb.terminator.cond == test.dst
                        and self._runtime(fid, read.base, "ENV")
                    ):
                        counters.append((fid, bb, read))
                for idx, op in enumerate(bb.instructions):
                    if (
                        fid in self.gsub
                        and isinstance(op, GetField)
                        and isinstance(op.base, Var)
                        and op.base.is_upvalue
                        and self._runtime(fid, op.base, "ENV")
                    ):
                        captured_reads.append(CallSiteId(fid, bb.id, idx))
                    if isinstance(op, Call):
                        site = CallSiteId(fid, bb.id, idx)
                        external = bool(
                            pts.external_calls.get(site) or not pts.call_targets.get(site)
                        )
                        for arg in op.args:
                            self._escape(fid, arg, external)
                        for dst in op.dsts:
                            self.defs[fid, dst].append(CallSiteId(fid, bb.id, idx))
                    elif isinstance(op, (SetField, SetIndex)):
                        self._escape(fid, op.value)
                        if not fini and isinstance(op.base, Var):
                            self._store(CallSiteId(fid, bb.id, idx), op)
                    elif hasattr(op, "dst"):
                        self.defs[fid, op.dst].append(CallSiteId(fid, bb.id, idx))
                        if isinstance(op, Assign):
                            if op.dst.is_global:
                                self.rebound.add(op.dst.name)
                                self._escape(fid, op.src)
                            if op.dst.is_upvalue:
                                self.unstable.update(pts.points_to(fid, op.dst))
                if isinstance(bb.terminator, Return):
                    for value in bb.terminator.values:
                        self._escape(fid, value)
        if "string" in self.rebound:
            captured_reads.clear()
        self.menu_calls = {
            s
            for s in self.menu_calls
            if self._runtime(s.qfunc_id, self._instruction(s).receiver, "CTX")
        }
        for site in candidates:
            if self._list_guard(site):
                self.safe_calls.add(site)
        for fid, bb, read in counters:
            self._counter_guard(fid, bb, read)
        for site in captured_reads:
            self._feature_guard(site)
        self.defs.clear()
        self.origins.clear()
        self.stores.clear()

    def _store(self, site, op):
        field = op.field if isinstance(op, SetField) else None
        if op.base.name in {"_G", "_ENV"}:
            self.rebound.update([field] if field else ["string", "Schema"])
        for obj in self.pts.points_to(site.qfunc_id, op.base):
            if obj == ExternalObj("string") and field in (None, "gsub"):
                self.rebound.add("string")
            if not isinstance(obj, TableObj):
                continue
            if field is None or self.functions[site.qfunc_id].has_degraded_control_flow:
                self.unstable.add(obj)
            elif obj.site_id.startswith("ENV_SITE@"):
                self.stores[obj][field].append(site)
            elif field in ("composition", "has_menu", "schema", "context"):
                self.unstable.add(obj)

    def _escape(self, fid: str, arg: Operand, external: bool = True) -> None:
        if isinstance(arg, Var):
            for obj in self.pts.points_to(fid, arg):
                if isinstance(obj, FuncObj):
                    self.escaped.add(obj.qfunc_id)
                elif external and isinstance(obj, TableObj) and obj.site_id.startswith("ENV_SITE@"):
                    self.unstable.add(obj)
        elif isinstance(arg, FuncRef):
            self.escaped.add(f"{self.pts.program.func_to_module[fid]}::{arg.func_id}")

    def _instruction(self, site):
        return self.functions[site.qfunc_id].blocks[site.block_id].instructions[site.inst_idx]

    def _runtime(self, fid, var, kind):
        objects = self.pts.points_to(fid, var)
        return objects == {
            TableObj(f"{kind}_SITE@{self.pts.program.func_to_module[fid]}")
        } and objects.isdisjoint(self.unstable)

    def _list_guard(self, site):
        fid = site.qfunc_id
        fn = self.functions[fid]
        item = self._instruction(site).receiver
        preds = fn.predecessors()[site.block_id]
        if len(preds) != 1 or fn.has_degraded_control_flow:
            return False
        bb = fn.blocks[preds[0]]
        term = bb.terminator
        if (
            not isinstance(term, Branch)
            or len(bb.instructions) < 2
            or term.true_target == term.false_target
        ):
            return False
        tag, test = bb.instructions[-2:]
        return (
            isinstance(tag, GetField)
            and tag.field == "type"
            and tag.base == item
            and isinstance(test, BinaryOp)
            and test.dst == term.cond
            and test.op == ("==" if term.true_target == site.block_id else "~=")
            and tag.dst in (test.left, test.right)
            and any(isinstance(v, Const) and v.value == "kList" for v in (test.left, test.right))
            and self._derived(fid, item, "item", 48)
        )

    def _derived(self, fid: str, v: Operand, kind: str, depth: int) -> bool:
        key = fid, v, kind
        if key not in self.origins:
            self.origins[key] = False  # Reject recursive argument cycles.
            self.origins[key] = self._origin(fid, v, kind, depth)
        return self.origins[key]

    def _origin(self, fid: str, v: Operand, kind: str, depth: int) -> bool:
        """Trace all origins through nonescaping parameters and Lua short-circuit copies."""
        if not isinstance(v, Var) or v.is_global or v.is_upvalue or depth <= 0:
            return False
        fn = self.functions[fid]
        if fn.has_degraded_control_flow or v.name in fn.captured_vars:
            return False
        defs = self.defs[fid, v]
        if v.name in fn.params:
            slot = fn.params.index(v.name)
            if defs or fid in self.escaped or not self.callers[fid]:
                return False
            for site in self.callers[fid]:
                call = self._instruction(site)
                if (
                    self.pts.external_calls.get(site)
                    or slot >= len(call.args)
                    or not self._derived(site.qfunc_id, call.args[slot], kind, depth - 1)
                ):
                    return False
            return True
        # A truthy result of a lowered 'and' must be its right operand.
        if len(defs) == 2 and v.is_temp and v.name.startswith("%and"):
            preds = fn.predecessors()
            defs = [
                s
                for s in defs
                if any(
                    isinstance(t := fn.blocks[p].terminator, Branch) and t.true_target == s.block_id
                    for p in preds[s.block_id]
                )
            ]
        if len(defs) != 1:
            return False
        site = defs[0]
        op = self._instruction(site)
        if isinstance(op, Assign):
            return self._derived(fid, op.src, kind, depth - 1)
        if isinstance(op, GetField) and isinstance(op.base, Var):
            if kind == "config" and op.field == "config":
                return self._derived(fid, op.base, "schema", depth - 1)
            return (
                kind == "schema" and op.field == "schema" and self._runtime(fid, op.base, "ENGINE")
            )
        if not isinstance(op, Call) or op.dsts[0] != v:
            return False
        targets = self.pts.call_targets.get(site, ())
        if kind == "schema" and op.callee == Var("Schema", is_global=True):
            # Empty annotation stubs cannot produce a competing non-nil value.
            return (bool(targets) or "Schema" not in self.rebound) and all(
                self.functions[t].instruction_count() == 0
                and not any(isinstance(bb.terminator, Return) for bb in self.functions[t].blocks)
                for t in targets
            )
        if not op.is_method or targets:
            return False
        source = {
            ("item", "get", 2): "map",
            ("item", "get_at", 2): "list",
            ("map", "get_map", 2): "config",
            ("map", "get_map", 1): "item",
            ("list", "get_list", 2): "config",
            ("list", "get_list", 1): "item",
        }.get((kind, op.method_name, len(op.args)))
        return bool(source and self._derived(fid, op.receiver, source, depth - 1))

    def _table_factory(self, site: CallSiteId) -> bool:
        """A single-assignment local initialized to {} and returned on every exit."""
        targets = self.pts.call_targets.get(site, ())
        if len(targets) != 1 or self.pts.external_calls.get(site):
            return False
        fid = next(iter(targets))
        fn = self.functions[fid]
        entry = fn.blocks[fn.entry_id].instructions
        if fn.has_degraded_control_flow or len(entry) < 2:
            return False
        make, copy = entry[:2]
        if not isinstance(make, NewTable) or not isinstance(copy, Assign) or copy.src != make.dst:
            return False
        var = copy.dst
        return (
            not var.is_global
            and not var.is_upvalue
            and var.name not in fn.captured_vars
            and len(self.defs[fid, var]) == 1
            and all(
                isinstance(bb.terminator, Return) and bb.terminator.values == (var,)
                for bb in fn.blocks
                if not bb.successors()
            )
        )

    def _lifecycle(self, fid, label):
        sites = self.callers[fid]
        if len(sites) != 1:
            return False
        site = sites[0]
        fn = self.functions[site.qfunc_id]
        return (
            fn.is_synthetic
            and fn.blocks[site.block_id].label == label
            and self.pts.call_targets[site] == {fid}
        )

    def _counter_guard(self, fid, bb, read):
        """Prove an invariant: while the snapshot is absent, the counter is zero.

        Explore the event CFG under that assumption. Only a proven table write
        can end the exploration. Any earlier nonzero counter write breaks the
        induction, including writes from other callbacks.
        """
        fn = self.functions[fid]
        if (
            not self._lifecycle(fid, "func_call")
            or fn.has_degraded_control_flow
            or bb.terminator.true_target == bb.terminator.false_target
        ):
            return
        env = read.base
        if env.name not in fn.params or self.defs[fid, env]:
            return
        body = fn.blocks[bb.terminator.true_target]
        for idx, write in enumerate(body.instructions):
            if not idx or not isinstance(write, SetField) or write.base != env:
                continue
            call = body.instructions[idx - 1]
            if not isinstance(call, Call) or not call.dsts or call.dsts[0] != write.value:
                continue
            if not self._table_factory(CallSiteId(fid, body.id, idx - 1)):
                continue
            # Under the absent hypothesis the zero test has only one successor.
            seen = _reachable(fn, stop=body.id, omit=(bb.id, bb.terminator.false_target))
            seen.add(body.id)  # The prefix before the store still sees the old value.
            if self._valid_counter(fid, read, write, seen):
                for block in fn.blocks:
                    if block.id not in seen:
                        for pos, op in enumerate(block.instructions):
                            if (
                                isinstance(op, GetField)
                                and op.base == env
                                and op.field == write.field
                            ):
                                self.safe_reads.add((fid, block.id, pos))

    def _valid_counter(self, fid, read, write, seen):
        obj = next(iter(self.pts.points_to(fid, read.base)))
        writes = self.stores[obj] if obj not in self.unstable else None
        if not writes:
            return False
        initialized = False
        for site in writes[read.field]:
            owner = site.qfunc_id
            fn = self.functions[owner]
            op = self._instruction(site)
            if op.value != Const(0, "number"):
                if owner != fid or site.block_id in seen:
                    return False
            elif self._lifecycle(owner, "init_call") and self._parameter(owner, op.base):
                # No normal init exit may bypass the reset.
                reached = _reachable(fn, stop=site.block_id)
                initialized |= not any(not fn.blocks[k].successors() for k in reached)
        return initialized and all(
            self._instruction(s) is write
            or (
                self._lifecycle(s.qfunc_id, "init_call")
                and self._instruction(s).value == Const(None, "nil")
            )
            for s in writes[write.field]
        )

    def _parameter(self, fid, base):
        return (
            base.name in self.functions[fid].params
            and not self.defs[fid, base]
            and self._runtime(fid, base, "ENV")
        )

    def _flags(self, fid, v, base, depth=10):
        """A conjunction of immutable flag reads, optionally copied or negated."""
        if depth <= 0 or not isinstance(v, Var) or v.is_global or v.is_upvalue:
            return None
        if v.name in self.functions[fid].captured_vars:
            return None
        defs = self.defs[fid, v]
        if len(defs) == 2 and v.is_temp and v.name.startswith("%and"):
            # In the two lowered arms, a truthy result requires both the
            # surviving left operand and the conditional right operand.
            terms = []
            for site in defs:
                op = self._instruction(site)
                if not isinstance(op, Assign):
                    return None
                part = self._flags(fid, op.src, base, depth - 1)
                if not part:
                    return None
                terms.extend(part)
            return terms
        if len(defs) != 1:
            return None
        op = self._instruction(defs[0])
        if isinstance(op, GetField) and op.base == base:
            return [(op.field, True, defs[0])]
        if isinstance(op, Assign):
            return self._flags(fid, op.src, base, depth - 1)
        if isinstance(op, UnaryOp) and op.op == "not":
            part = self._flags(fid, op.operand, base, depth - 1)
            if part and len(part) == 1:
                field, value, site = part[0]
                return [(field, not value, site)]
        return None

    def _feature_guard(self, site):
        """Inline gsub callbacks share the feature flags of the calling event."""
        read = self._instruction(site)
        helper = site.qfunc_id
        while helper in self.gsub:
            helper = self.gsub[helper]
        owner = self.functions[helper]
        if (
            owner.has_degraded_control_flow
            or helper in self.escaped
            or len(self.callers[helper]) != 1
            or read.base.owner_func != owner.func_id
            or read.base.name not in owner.params
        ):
            return
        slot = owner.params.index(read.base.name)
        if self.defs[helper, Var(read.base.name, owner_func=owner.func_id)]:
            return
        invoke = self.callers[helper][0]
        event = invoke.qfunc_id
        call = self._instruction(invoke)
        if (
            self.functions[event].has_degraded_control_flow
            or self.pts.external_calls.get(invoke)
            or not self._lifecycle(event, "func_call")
            or slot >= len(call.args)
            or not isinstance(env := call.args[slot], Var)
            or not self._parameter(event, env)
        ):
            return
        fn = self.functions[event]
        known = set()
        for block in fn.blocks:
            term = block.terminator
            if isinstance(term, Branch) and term.true_target != term.false_target:
                flags = self._flags(event, term.cond, env)
                if flags and invoke.block_id not in _reachable(
                    fn, omit=(block.id, term.true_target)
                ):
                    known.update((f, v) for f, v, _ in flags)
        if not known:
            return
        obj = next(iter(self.pts.points_to(event, env)))
        writes = self.stores[obj] if obj not in self.unstable else None
        if not writes or len(writes[read.field]) != 2:
            return
        reset, build = writes[read.field]
        init = build.qfunc_id
        if (
            self.functions[init].has_degraded_control_flow
            or reset.qfunc_id != init
            or not self._lifecycle(init, "init_call")
        ):
            return
        fn = self.functions[init]
        store = self._instruction(build)
        block = fn.blocks[build.block_id]
        preds = fn.predecessors()[block.id]
        if (
            not self._parameter(init, store.base)
            or self._instruction(reset).value != Const(None, "nil")
            or build.inst_idx != 1
            or len(preds) != 1
            or not isinstance(block.instructions[0], NewTable)
            or store.value != block.instructions[0].dst
        ):
            return
        guard = fn.blocks[preds[0]]
        term = guard.terminator
        if (
            not isinstance(term, Branch)
            or term.true_target != block.id
            or term.false_target == block.id
        ):
            return
        # If the flags hold, every normal exit must go through the allocation.
        reached = _reachable(fn, stop=block.id, omit=(guard.id, term.false_target))
        flags = self._flags(init, term.cond, store.base)
        if (
            not flags
            or any(not fn.blocks[k].successors() for k in reached)
            or reset.block_id in _reachable(fn, start=block.id)
        ):
            return
        for field, truth, load in flags:
            if (field, truth) not in known or len(writes[field]) != 1:
                return
            definition = writes[field][0]
            if (
                definition.qfunc_id != init
                or self._instruction(definition).base != store.base
                or load.block_id in _reachable(fn, stop=definition.block_id)
                or load.block_id == definition.block_id
                and load.inst_idx <= definition.inst_idx
                or definition.block_id in _reachable(fn, start=block.id)
            ):
                return
        self.safe_reads.add((site.qfunc_id, site.block_id, site.inst_idx))


def _reachable(fn, *, start=None, stop=None, omit=None):
    pending = [fn.entry_id if start is None else start]
    seen = set()
    while pending:
        current = pending.pop()
        if current != stop and current not in seen:
            seen.add(current)
            pending.extend(i for i in fn.blocks[current].successors() if (current, i) != omit)
    return seen

"""Hot-path blocking I/O reachability, control-dependence lazy-load exemption, and filter streaming checks."""

from __future__ import annotations

from collections import defaultdict, deque

from rimeguard.analysis.models import Category, Diagnostic, RuleConfig, Severity, load_rules
from rimeguard.analysis.points_to import (
    CallSiteId,
    PointsToResult,
    TableObj,
    VarKey,
    qualify_func_id,
)
from rimeguard.frontend.harness import RIME_INPUT, argument_bindings
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Branch,
    Call,
    Const,
    FuncRef,
    GetField,
    IRFunction,
    Jump,
    NewTable,
    Operand,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
)

CacheSlot = VarKey | tuple[TableObj, str]

# Harness basic-block labels that represent the per-keystroke hot event loop
HOT_HARNESS_LABELS: frozenset[str] = frozenset(
    {"func_call", "hot_loop_body", "callbacks_dispatch"}
)


def _compute_post_dominators(fn: IRFunction) -> dict[int, set[int]]:
    """Compute post-dominator sets for each block in `fn` using a virtual EXIT (-1)."""
    virtual_exit = -1
    all_nodes = {bb.id for bb in fn.blocks} | {virtual_exit}

    succs: dict[int, list[int]] = {}
    for bb in fn.blocks:
        s = bb.successors()
        succs[bb.id] = s if s else [virtual_exit]
    succs[virtual_exit] = []

    pdom: dict[int, set[int]] = {n: set(all_nodes) for n in all_nodes}
    pdom[virtual_exit] = {virtual_exit}

    changed = True
    while changed:
        changed = False
        for bb in reversed(fn.blocks):
            b = bb.id
            if not succs[b]:
                new_set = {b}
            else:
                inter = set.intersection(*(pdom[s] for s in succs[b]))
                new_set = {b} | inter
            if new_set != pdom[b]:
                pdom[b] = new_set
                changed = True
    return pdom


def _control_dependence_guards(fn: IRFunction, target_bb_id: int) -> list[tuple[int, int]]:
    """Return list of `(branch_bb_id, guarded_branch_entry_id)` that `target_bb_id` is control-dependent on.

    Block Y is control-dependent on branch block B via successor S if:
      - Y does NOT post-dominate B (so B can bypass Y), and
      - Y is reachable from S without passing through B's other branch bypass, or Y post-dominates S.
    We also transitively collect enclosing branch guards (for nested `if` blocks).
    """
    pdom = _compute_post_dominators(fn)
    guards: list[tuple[int, int]] = []
    visited_targets: set[int] = set()
    queue: deque[int] = deque([target_bb_id])

    while queue:
        y = queue.popleft()
        if y in visited_targets:
            continue
        visited_targets.add(y)

        for bb in fn.blocks:
            if not isinstance(bb.terminator, Branch):
                continue
            b = bb.id
            if b == y or y in pdom.get(b, set()):
                continue
            # Check if one successor of B leads to Y while B itself is not post-dominated by Y
            t_succ = bb.terminator.true_target
            f_succ = bb.terminator.false_target
            for succ in (t_succ, f_succ):
                if y in pdom.get(succ, set()) and (b, succ) not in guards:
                    guards.append((b, succ))
                    queue.append(b)
    return guards


def _is_definitely_truthy_const(op: Operand) -> bool:
    return isinstance(op, FuncRef) or (
        isinstance(op, Const)
        and op.kind != "nil"
        and not (op.kind == "bool" and op.value is False)
    )


def _falsy_cache_guard(
    fn: IRFunction, branch_bb_id: int, guarded_entry_id: int
) -> Var | GetField | None:
    """Find a persistent slot whose truthy value rules out the selected branch."""
    bb = fn.blocks[branch_bb_id]
    branch = bb.terminator
    if not isinstance(branch, Branch) or branch.true_target == branch.false_target:
        return None

    truthy = branch.true_target == guarded_entry_id
    operand = branch.cond
    # Follow same-block copies and tests back to the cache read. Intervening
    # writes or calls can make an earlier snapshot differ from the cache.
    remaining = len(bb.instructions)
    while isinstance(operand, Var):
        if operand.is_upvalue:
            return operand if not truthy else None
        if operand.is_global:
            return None
        while remaining:
            remaining -= 1
            inst = bb.instructions[remaining]
            if getattr(inst, "dst", None) == operand:
                break
            if isinstance(inst, (Call, SetField, SetIndex)) or (
                isinstance(inst, Assign) and (inst.dst.is_upvalue or inst.dst.is_global)
            ):
                return None
        else:
            return None

        if isinstance(inst, Assign):
            operand = inst.src
        elif isinstance(inst, UnaryOp) and inst.op == "not":
            operand = inst.operand
            truthy = not truthy
        elif isinstance(inst, BinaryOp) and inst.op in ("==", "~="):
            left, right = inst.left, inst.right
            if isinstance(left, Const):
                left, right = right, left
            # The selected branch must require equality with nil or false.
            if (
                truthy != (inst.op == "==")
                or not isinstance(right, Const)
                or _is_definitely_truthy_const(right)
            ):
                return None
            operand = left
            truthy = False
        elif isinstance(inst, GetField):
            if (
                not truthy
                and isinstance(inst.base, Var)
                and inst.base.name == "env"
                and inst.base.name in fn.params
                and not inst.base.is_upvalue
                and not inst.base.is_global
            ):
                return inst
            return None
        else:
            return None
    return None


# Standard Lua I/O calls do not modify the Lua cache bindings.
_CACHE_PRESERVING_IO = frozenset({"io.open", "io.lines", "io.popen", "os.execute"})


def _cache_prevents_repeat_io(
    fn: IRFunction,
    qfid: str,
    pts: PointsToResult,
    cache: Var | GetField,
    branch_bb_id: int,
    guarded_entry_id: int,
    target_bb_id: int,
) -> bool:
    """Prove the cached state survives this invocation and rules out later I/O."""
    branch = fn.blocks[branch_bb_id].terminator
    assert isinstance(branch, Branch)
    bypass = (
        branch.false_target if guarded_entry_id == branch.true_target else branch.true_target
    )

    if isinstance(cache, GetField):
        assert isinstance(cache.base, Var)
        env_objects = pts.points_to(qfid, cache.base)
        if not env_objects or any(
            not isinstance(obj, TableObj) or not obj.site_id.startswith("ENV_SITE@")
            for obj in env_objects
        ):
            return False
        if any(
            getattr(inst, "dst", None) == cache.base
            or cache.base in getattr(inst, "dsts", ())
            for bb in fn.blocks
            for inst in bb.instructions
        ):
            return False

    def transfer(bb_id: int, cached: bool) -> bool:
        truthy_vars: set[Var] = set()
        for idx, inst in enumerate(fn.blocks[bb_id].instructions):
            if isinstance(inst, NewTable):
                truthy_vars.add(inst.dst)
            elif isinstance(inst, Assign):
                truthy = _is_definitely_truthy_const(inst.src) or (
                    isinstance(inst.src, Var) and inst.src in truthy_vars
                )
                if truthy:
                    truthy_vars.add(inst.dst)
                else:
                    truthy_vars.discard(inst.dst)
                if inst.dst == cache:
                    cached = truthy
            elif isinstance(inst, (SetField, SetIndex)) and isinstance(cache, GetField):
                if isinstance(inst, SetField) and inst.field != cache.field:
                    continue
                # A write through a possible alias or dynamic key can clear the
                # cache. Only a direct write can establish its truthiness.
                cached = (
                    isinstance(inst, SetField)
                    and inst.base == cache.base
                    and (
                        _is_definitely_truthy_const(inst.value)
                        or (isinstance(inst.value, Var) and inst.value in truthy_vars)
                    )
                )
            else:
                dst = getattr(inst, "dst", None)
                if isinstance(dst, Var):
                    truthy_vars.discard(dst)
                if isinstance(inst, Call):
                    truthy_vars.difference_update(inst.dsts)
                    site = CallSiteId(qfunc_id=qfid, block_id=bb_id, inst_idx=idx)
                    external = pts.external_calls.get(site, set())
                    if (
                        not external
                        or not external.issubset(_CACHE_PRESERVING_IO)
                        or pts.call_targets.get(site)
                    ):
                        cached = False
                        truthy_vars = {
                            var
                            for var in truthy_vars
                            if not var.is_global
                            and not var.is_upvalue
                            and var.name not in fn.captured_vars
                        }
        return cached

    def verify(entry: int, cached: bool, io_seen: bool) -> bool:
        # Merge cache facts only between paths with the same I/O history.
        initial = (entry, io_seen)
        facts = {initial: cached}
        worklist = deque([initial])
        reached_exit = False
        while worklist:
            bb_id, seen = state = worklist.popleft()
            if bb_id == target_bb_id:
                if seen:
                    return False
                seen = True

            cached = transfer(bb_id, facts[state])
            term = fn.blocks[bb_id].terminator
            if bb_id == branch_bb_id:
                if not cached:
                    return False
                successors = [bypass]
            elif isinstance(term, Branch) and isinstance(term.cond, Const):
                successors = [
                    term.true_target if _is_definitely_truthy_const(term.cond) else term.false_target
                ]
            else:
                successors = fn.successors(bb_id)
            if not successors:
                if not cached:
                    return False
                reached_exit = True
            for successor in successors:
                next_state = (successor, seen)
                previous = facts.get(next_state)
                merged = cached if previous is None else previous and cached
                if previous != merged:
                    facts[next_state] = merged
                    worklist.append(next_state)
        return reached_exit

    # The I/O arm must establish the cache on every exit. On the next
    # invocation, the cache must survive the prefix and the bypass path.
    return verify(guarded_entry_id, False, False) and verify(fn.entry_id, True, True)


class HotPathAnalyzer:
    """Detects blocking I/O on keystroke hot paths (with lazy-load exemption) and filter eager buffering."""

    def __init__(
        self,
        pts_result: PointsToResult,
        rules: RuleConfig | None = None,
        *,
        lazy_load_exemption: bool = True,
    ) -> None:
        self.pts = pts_result
        self.program = pts_result.program
        self.rules = rules or load_rules()
        self.lazy_load_exemption = lazy_load_exemption
        self._yield_capable_funcs: set[str] = self._compute_yield_capable_funcs()

    def _compute_yield_capable_funcs(self) -> set[str]:
        """Find all functions that directly or transitively invoke `yield`."""
        direct: set[str] = set()
        for site, exts in self.pts.external_calls.items():
            if any(e in self.rules.yield_functions for e in exts):
                direct.add(site.qfunc_id)

        # Reverse call graph BFS
        rev_cg: dict[str, set[str]] = {}
        for caller, callees in self.pts.call_graph.items():
            for callee in callees:
                rev_cg.setdefault(callee, set()).add(caller)

        capable = set(direct)
        queue: deque[str] = deque(direct)
        while queue:
            cur = queue.popleft()
            for caller in rev_cg.get(cur, ()):
                if caller not in capable:
                    capable.add(caller)
                    queue.append(caller)
        return capable

    def _discover_hot_roots(self) -> tuple[list[str], set[str]]:
        """Identify hot-path roots and the subset invoked with the Rime input argument."""
        roots = set(self.pts.connect_callbacks)
        input_roots: set[str] = set()
        modeled_modules: set[str] = set()

        for qfid, fn in self.program.functions.items():
            if not fn.is_synthetic:
                continue
            for bb in fn.blocks:
                if bb.label not in HOT_HARNESS_LABELS:
                    continue
                for idx, inst in enumerate(bb.instructions):
                    if not isinstance(inst, Call):
                        continue
                    site = CallSiteId(qfunc_id=qfid, block_id=bb.id, inst_idx=idx)
                    targets = self.pts.call_targets.get(site, ())
                    roots.update(targets)
                    if targets and inst.args and inst.args[0] == RIME_INPUT:
                        input_roots.update(targets)
                        modeled_modules.add(self.program.func_to_module[qfid])

        # Resolve each unmodeled module's entry independently of notifier callbacks.
        for mod_key, module in self.program.modules.items():
            if mod_key in modeled_modules:
                continue
            for fn in module.functions.values():
                if fn.is_synthetic:
                    continue
                named_entry = fn.name in self.rules.hot_functions or any(
                    fn.name.endswith((f".{name}", f":{name}"))
                    for name in self.rules.hot_functions
                )
                if fn.func_id == module.exported_func_id or named_entry:
                    input_roots.add(qualify_func_id(mod_key, fn.func_id))
        return sorted(roots | input_roots), input_roots

    def _input_stream_iterators(self, input_roots: set[str]) -> set[CallSiteId]:
        """Track the input stream through local copies and resolved call arguments."""
        incoming: dict[tuple[str, int], set[Var]] = {}
        pending: deque[tuple[str, int]] = deque()

        def propagate(qfid: str, block_id: int, aliases: set[Var]) -> None:
            if not aliases:
                return
            block = (qfid, block_id)
            known = incoming.setdefault(block, set())
            if not aliases.issubset(known):
                known.update(aliases)
                pending.append(block)

        for qfid in sorted(input_roots):
            fn = self.program.functions[qfid]
            input_index = int(fn.is_method)
            if input_index < len(fn.params):
                param = Var(fn.params[input_index], owner_func=fn.func_id)
                propagate(qfid, fn.entry_id, {param})

        iterator_sites: set[CallSiteId] = set()
        while pending:
            qfid, block_id = pending.popleft()
            bb = self.program.functions[qfid].blocks[block_id]
            aliases = incoming[qfid, block_id].copy()
            for idx, inst in enumerate(bb.instructions):
                if isinstance(inst, Call):
                    site = CallSiteId(qfid, block_id, idx)
                    exts = self.pts.external_calls.get(site, ())
                    if inst.receiver in aliases and any(
                        api in self.rules.streaming_iterators
                        or api.removeprefix("*:") in self.rules.streaming_iterators
                        for api in exts
                    ):
                        iterator_sites.add(site)

                    args = inst.args
                    if "xpcall" in exts:
                        args = args[2:]
                    elif "pcall" in exts:
                        args = args[1:]
                    for target in self.pts.call_targets.get(site, ()):
                        callee = self.program.functions[target]
                        stream_args = {
                            Var(param, owner_func=callee.func_id)
                            for param, arg in argument_bindings(callee, args)
                            if arg in aliases
                        }
                        propagate(target, callee.entry_id, stream_args)
                    aliases.difference_update(inst.dsts)
                elif isinstance(inst, Assign) and inst.src in aliases:
                    aliases.add(inst.dst)
                elif isinstance(dst := getattr(inst, "dst", None), Var):
                    aliases.discard(dst)

            for successor in bb.successors():
                propagate(qfid, successor, aliases)
        return iterator_sites

    def _compute_hot_paths(self, roots: list[str]) -> dict[str, list[str]]:
        """BFS over Call Graph from hot roots, returning shortest call chain to each reachable func."""
        paths: dict[str, list[str]] = {}
        queue: deque[str] = deque()
        for r in roots:
            if r not in paths:
                paths[r] = [r]
                queue.append(r)

        while queue:
            cur = queue.popleft()
            for nxt in sorted(self.pts.call_graph.get(cur, ())):
                if nxt not in paths:
                    paths[nxt] = [*paths[cur], nxt]
                    queue.append(nxt)
        return paths

    def _matches_blocking_op(self, exts: set[str]) -> str | None:
        for ext in sorted(exts):
            if ext in self.rules.hotpath_blocking_ops:
                return ext
            if ext == "*:read" and "file:read" in self.rules.hotpath_blocking_ops:
                return "file:read"
        return None

    def _cache_writers(self, hot_functions: dict[str, list[str]]) -> dict[CacheSlot, set[str]]:
        """Index cache writes that can occur between successive hot callbacks."""
        writers: dict[CacheSlot, set[str]] = defaultdict(set)
        for qfid in hot_functions:
            fn = self.program.functions[qfid]
            for bb in fn.blocks:
                for inst in bb.instructions:
                    if isinstance(inst, (SetField, SetIndex)) and isinstance(inst.base, Var):
                        if _is_definitely_truthy_const(inst.value):
                            continue
                        field = inst.field if isinstance(inst, SetField) else "*"
                        for obj in self.pts.points_to(qfid, inst.base):
                            if isinstance(obj, TableObj):
                                writers[(obj, field)].add(qfid)
                    else:
                        if isinstance(inst, Assign) and _is_definitely_truthy_const(inst.src):
                            continue
                        dsts = inst.dsts if isinstance(inst, Call) else (getattr(inst, "dst", None),)
                        for dst in dsts:
                            if isinstance(dst, Var) and (dst.is_upvalue or dst.name in fn.captured_vars):
                                writers[self.pts.var_key(qfid, dst)].add(qfid)
        return writers

    def _check_lazy_load_guard(
        self, qfid: str, fn: IRFunction, target_bb_id: int, writers: dict[CacheSlot, set[str]]
    ) -> str | None:
        """Return persistent state name if `target_bb_id` is guarded by a lazy-load cache check."""
        if fn.has_degraded_control_flow:
            return None
        for branch_bb_id, guarded_entry_id in _control_dependence_guards(fn, target_bb_id):
            cache = _falsy_cache_guard(fn, branch_bb_id, guarded_entry_id)
            if cache is None:
                continue
            if isinstance(cache, Var):
                slots = [self.pts.var_key(qfid, cache)]
            else:
                slots = [
                    (obj, field) for obj in self.pts.points_to(qfid, cache.base)
                    if isinstance(obj, TableObj) for field in (cache.field, "*")
                ]
            if any(writers.get(slot, set()) - {qfid} for slot in slots):
                continue
            if _cache_prevents_repeat_io(
                fn, qfid, self.pts, cache, branch_bb_id, guarded_entry_id, target_bb_id
            ):
                return f"env.{cache.field}" if isinstance(cache, GetField) else f"upvalue:{cache.name}"
        return None

    def _check_filter_streaming_break(
        self, qfid: str, fn: IRFunction, input_iterators: set[CallSiteId]
    ) -> list[Diagnostic]:
        """Detect eager buffering of the Rime input stream before calling `yield`."""
        diags: list[Diagnostic] = []

        for bb in fn.blocks:
            if not isinstance(bb.terminator, Jump):
                continue

            header_id = bb.terminator.target
            header_bb = fn.blocks[header_id]
            if header_bb.label != "for_in_header" or not isinstance(header_bb.terminator, Branch):
                continue

            # Match the iterator consumed by the loop, including copies in its preheader.
            if not header_bb.instructions or not isinstance(header_bb.instructions[0], Call):
                continue
            iterator = header_bb.instructions[0].callee
            iter_site: CallSiteId | None = None
            for idx in reversed(range(len(bb.instructions))):
                inst = bb.instructions[idx]
                if isinstance(inst, Call) and iterator in inst.dsts:
                    if iterator == inst.dsts[0]:
                        iter_site = CallSiteId(qfid, bb.id, idx)
                    break
                if getattr(inst, "dst", None) == iterator:
                    if not isinstance(inst, Assign):
                        break
                    iterator = inst.src

            if iter_site is None or iter_site not in input_iterators:
                continue
            iter_idx = iter_site.inst_idx
            iter_inst = bb.instructions[iter_idx]

            body_entry_id = header_bb.terminator.true_target
            exit_id = header_bb.terminator.false_target

            # Collect all blocks belonging to the loop body (stopping at header_id and exit_id)
            loop_blocks: set[int] = set()
            q: deque[int] = deque([body_entry_id])
            while q:
                cur = q.popleft()
                if cur in loop_blocks or cur in (header_id, exit_id):
                    continue
                loop_blocks.add(cur)
                for nxt in fn.successors(cur):
                    if nxt not in loop_blocks and nxt not in (header_id, exit_id):
                        q.append(nxt)

            has_yield_in_loop = False
            has_buffer_write = False
            has_bounded_break = False

            for lb_id in loop_blocks:
                lbb = fn.blocks[lb_id]
                # Early `break` inside loop indicates bounded buffering
                if isinstance(lbb.terminator, Jump) and lbb.terminator.target == exit_id:
                    has_bounded_break = True
                for i_idx, inst in enumerate(lbb.instructions):
                    if isinstance(inst, SetIndex):
                        has_buffer_write = True
                    elif isinstance(inst, Call):
                        site = CallSiteId(qfunc_id=qfid, block_id=lb_id, inst_idx=i_idx)
                        exts = self.pts.external_calls.get(site, set())
                        targets = self.pts.call_targets.get(site, set())
                        if any(e in self.rules.yield_functions for e in exts) or any(
                            t in self._yield_capable_funcs for t in targets
                        ):
                            has_yield_in_loop = True
                        if "table.insert" in exts:
                            has_buffer_write = True

            if has_yield_in_loop or not has_buffer_write:
                continue

            # Check whether `yield` is invoked AFTER the loop exits
            post_blocks: set[int] = set()
            pq: deque[int] = deque([exit_id])
            has_yield_after_loop = False
            while pq:
                cur = pq.popleft()
                if cur in post_blocks:
                    continue
                post_blocks.add(cur)
                pbb = fn.blocks[cur]
                for i_idx, inst in enumerate(pbb.instructions):
                    if isinstance(inst, Call):
                        site = CallSiteId(qfunc_id=qfid, block_id=cur, inst_idx=i_idx)
                        exts = self.pts.external_calls.get(site, set())
                        targets = self.pts.call_targets.get(site, set())
                        if any(e in self.rules.yield_functions for e in exts) or any(
                            t in self._yield_capable_funcs for t in targets
                        ):
                            has_yield_after_loop = True
                            break
                if has_yield_after_loop:
                    break
                for nxt in fn.successors(cur):
                    if nxt not in post_blocks:
                        pq.append(nxt)

            if has_yield_after_loop:
                if has_bounded_break:
                    diags.append(
                        Diagnostic(
                            rule_id="PERF_FILTER_BOUNDED_BUFFER",
                            category=Category.PERF,
                            severity=Severity.LOW,
                            message=(
                                "Filter buffers candidates from its input stream before `yield` "
                                "(bounded by early `break`)"
                            ),
                            qfunc_id=qfid,
                            block_id=bb.id,
                            inst_idx=iter_idx,
                            span=iter_inst.span,
                            trace=[f"{qfid} (BB{bb.id}): {iter_inst.pretty()}"],
                            tags=["streaming-buffer", "bounded"],
                        )
                    )
                else:
                    diags.append(
                        Diagnostic(
                            rule_id="PERF_FILTER_BUFFERING",
                            category=Category.PERF,
                            severity=Severity.HIGH,
                            message=(
                                "Filter buffers candidates while consuming the full input stream "
                                "before calling `yield`"
                            ),
                            qfunc_id=qfid,
                            block_id=bb.id,
                            inst_idx=iter_idx,
                            span=iter_inst.span,
                            trace=[f"{qfid} (BB{bb.id}): {iter_inst.pretty()}"],
                            tags=["streaming-break", "hotpath"],
                        )
                    )

        return diags

    def analyze(self) -> list[Diagnostic]:
        """Run hot-path blocking I/O and filter streaming-break analyses."""
        roots, input_roots = self._discover_hot_roots()
        input_iterators = self._input_stream_iterators(input_roots)
        hot_paths = self._compute_hot_paths(roots)
        writers = self._cache_writers(hot_paths) if self.lazy_load_exemption else {}
        diags: list[Diagnostic] = []

        for qfid, call_chain in hot_paths.items():
            fn = self.program.functions.get(qfid)
            if fn is None or fn.is_synthetic:
                continue

            # 1. Check blocking I/O operations inside hot-path reachable functions
            for bb in fn.blocks:
                for idx, inst in enumerate(bb.instructions):
                    if not isinstance(inst, Call):
                        continue
                    site = CallSiteId(qfunc_id=qfid, block_id=bb.id, inst_idx=idx)
                    exts = self.pts.external_calls.get(site, set())
                    blocking_op = self._matches_blocking_op(exts)
                    if blocking_op is None:
                        continue

                    # A helper's cache can still be invalidated by its caller.
                    # The proof covers the hot callback through its own exit.
                    guard_state = (
                        self._check_lazy_load_guard(qfid, fn, bb.id, writers)
                        if (self.lazy_load_exemption and len(call_chain) == 1)
                        else None
                    )
                    trace = [*call_chain, f"BB{bb.id}: {inst.pretty()}"]
                    if guard_state is not None:
                        diags.append(
                            Diagnostic(
                                rule_id="PERF_LAZY_LOAD_EXEMPT",
                                category=Category.PERF,
                                severity=Severity.INFO,
                                message=(
                                    f"Blocking op `{blocking_op}` on hot path is guarded by "
                                    f"lazy-load cache `{guard_state}` (exempted)"
                                ),
                                qfunc_id=qfid,
                                block_id=bb.id,
                                inst_idx=idx,
                                span=inst.span,
                                trace=trace,
                                tags=["hotpath", "lazy-load-exempt", guard_state],
                            )
                        )
                    else:
                        diags.append(
                            Diagnostic(
                                rule_id="PERF_HOTPATH_IO",
                                category=Category.PERF,
                                severity=Severity.HIGH,
                                message=(
                                    f"Unchecked blocking operation `{blocking_op}` reachable "
                                    f"from keystroke hot path"
                                ),
                                qfunc_id=qfid,
                                block_id=bb.id,
                                inst_idx=idx,
                                span=inst.span,
                                trace=trace,
                                tags=["hotpath", "blocking-io"],
                            )
                        )

            # 2. Check filter eager-buffering anti-pattern
            diags.extend(self._check_filter_streaming_break(qfid, fn, input_iterators))

        return diags


def analyze_hotpath(
    pts_result: PointsToResult,
    rules: RuleConfig | None = None,
    *,
    lazy_load_exemption: bool = True,
) -> list[Diagnostic]:
    """Run hot-path blocking I/O and filter streaming-break analysis over a Program."""
    return HotPathAnalyzer(
        pts_result,
        rules=rules,
        lazy_load_exemption=lazy_load_exemption,
    ).analyze()

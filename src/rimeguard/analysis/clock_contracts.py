"""Must-propagation of current timestamps and decimal dates through Lua locals."""

from __future__ import annotations

from collections import defaultdict, deque

from rimeguard.analysis.points_to import CallSiteId, PointsToResult
from rimeguard.analysis.string_shapes import date_digits
from rimeguard.frontend.ir import Assign, Call, Const, GetField, Operand, Var


def _arguments(
    pts: PointsToResult,
    private: set[str],
    sources: set[CallSiteId],
    *,
    queries: set[CallSiteId] | None = None,
) -> tuple[dict[CallSiteId, set[int]], dict[str, set[str]]]:
    """Intersect facts at CFG joins and at every known call of a private helper.

    Inputs start unknown. Each proved parameter can enable another pass over
    its callee. A recursive caller cannot bootstrap its own input contract.
    """
    clock = queries is not None
    functions = pts.program.functions
    sites = defaultdict(set)
    for site, targets in pts.call_targets.items():
        for target in targets & private:
            sites[target].add(site)
    params: dict[str, set[str]] = {}
    arguments: dict[CallSiteId, set[int]] = {}
    pending = {site.qfunc_id for site in sources}
    if queries is not None:
        # A caller passing nil may have no os.time() calls of its own.
        pending.update(site.qfunc_id for site in queries)
        pending.update(site.qfunc_id for group in sites.values() for site in group)

    while pending:
        fid = pending.pop()
        fn = functions[fid]
        if fn.has_degraded_control_flow or fn.is_synthetic:
            continue
        entry = {
            Var(name, owner_func=fn.func_id)
            for name in params.get(fid, ())
            if name not in fn.captured_vars
        }
        incoming = {fn.entry_id: entry}
        todo = deque([fn.entry_id])
        supplied: dict[CallSiteId, set[int]] = {}
        while todo:
            block = fn.blocks[todo.popleft()]
            known = incoming[block.id].copy()

            def proven(value: Operand, known=known) -> bool:
                return value in known or (
                    clock and isinstance(value, Const) and value.kind == "nil"
                )

            for i, op in enumerate(block.instructions):
                good = False
                if isinstance(op, Call):
                    site = CallSiteId(fid, block.id, i)
                    targets = pts.call_targets.get(site, set()) & private
                    if targets or (queries and site in queries):
                        args = {k for k, arg in enumerate(op.args) if proven(arg)}
                        if clock and not op.args:
                            # No trailing call or vararg can supply an extra value.
                            for target in targets:
                                args.update(range(len(functions[target].params)))
                        supplied[site] = args
                    known.difference_update(op.dsts)
                    if not op.dsts:
                        continue
                    dst = op.dsts[0]
                    good = site in sources
                elif hasattr(op, "dst"):
                    dst = op.dst
                    good = isinstance(op, Assign) and proven(op.src)
                    known.discard(dst)
                else:
                    continue
                if good and not (dst.is_global or dst.is_upvalue or dst.name in fn.captured_vars):
                    known.add(dst)
            for succ in block.successors():
                if succ not in incoming:
                    incoming[succ] = known.copy()
                    todo.append(succ)
                elif not incoming[succ] <= known:
                    incoming[succ] &= known
                    todo.append(succ)

        # Do not publish intermediate loop facts while the CFG is converging.
        arguments.update(supplied)
        for site, indices in supplied.items():
            if not indices:
                continue
            for target in pts.call_targets.get(site, set()) & private:
                names = functions[target].params
                if len(names) != len(set(names)):
                    continue
                for index in indices:
                    if (
                        index >= len(names)
                        or names[index] in params.get(target, ())
                        or names[index] in functions[target].captured_vars
                    ):
                        continue
                    if all(index in arguments.get(s, ()) for s in sites[target]):
                        params.setdefault(target, set()).add(names[index])
                        pending.add(target)
    return arguments, params


def current_date_calls(
    pts: PointsToResult, private_helpers: set[str], rebound: set[str]
) -> set[CallSiteId]:
    """Standard os.date calls whose optional timestamp is absent, nil or current."""
    if not pts.converged or pts.external_fields_truncated or rebound & {"os", "os.date"}:
        return set()
    dates = set()
    clocks = set()
    candidates = set()
    direct = {}
    for site, names in pts.external_calls.items():
        if names not in ({"os.time"}, {"os.date"}) or pts.call_targets.get(site):
            continue
        fn = pts.program.functions[site.qfunc_id]
        block = fn.blocks[site.block_id]
        call = block.instructions[site.inst_idx]
        if fn.has_degraded_control_flow or not isinstance(call, Call):
            continue
        if site.qfunc_id not in direct:
            direct[site.qfunc_id] = {
                op.dst: f"os.{op.field}"
                for bb in fn.blocks
                for op in bb.instructions
                if isinstance(op, GetField)
                and op.dst.is_temp
                and op.base == Var("os", is_global=True)
            }
        if direct[site.qfunc_id].get(call.callee) not in names:
            continue
        if "os.time" in names:
            if not call.args and "os.time" not in rebound:
                clocks.add(site)
        elif len(call.args) == 1 and isinstance(call.args[0], Const):
            dates.add(site)
        elif len(call.args) == 2:
            candidates.add(site)
    if candidates:
        arguments, _ = _arguments(pts, private_helpers, clocks, queries=candidates)
        dates.update(site for site in candidates if 1 in arguments.get(site, ()))
    return dates


def date_params(
    pts: PointsToResult, private_helpers: set[str], current_dates: set[CallSiteId]
) -> dict[str, set[str]]:
    """Parameters receiving a nonempty decimal date string at every call."""
    sources = set()
    for site in current_dates:
        fn = pts.program.functions[site.qfunc_id]
        call = fn.blocks[site.block_id].instructions[site.inst_idx]
        fmt = call.args[0]
        if isinstance(fmt, Const) and fmt.kind == "string" and date_digits(fmt.value, current=True):
            sources.add(site)
    return _arguments(pts, private_helpers, sources)[1]

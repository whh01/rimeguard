"""Local control and data-flow proofs for Nil analysis on complete IR."""

from collections import Counter, defaultdict
from dataclasses import fields

from rimeguard.analysis.points_to import CallSiteId, PointsToResult, TableObj, qualify_func_id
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
    SetField,
    SetIndex,
    Var,
)


def unused_local_functions(pts: PointsToResult) -> set[str]:
    """Exclude only local definitions whose binding never occurs again, even as data."""
    unused = set()
    for mod_key, mod in pts.program.modules.items():
        top = mod.functions[mod.top_level_id]
        if (
            mod.syntax_error_count
            or mod.unsupported_count
            or mod.degraded_control_flow_count
            or not mod.harness_id
            or mod.exported_kind in {"none", "unknown"}
        ):
            continue
        candidates = {}
        occurrences = Counter()
        for block in top.blocks:
            for op in [*block.instructions, block.terminator]:
                if op is None:
                    continue
                if (
                    isinstance(op, Assign)
                    and isinstance(op.src, FuncRef)
                    and not op.dst.is_global
                    and not op.dst.is_temp
                    and op.dst.name not in top.captured_vars
                ):
                    candidates[op.dst] = qualify_func_id(mod_key, op.src.func_id)
                for field in fields(op):
                    value = getattr(op, field.name)
                    for item in value if isinstance(value, tuple) else (value,):
                        if isinstance(item, Var):
                            occurrences[item] += 1
        unused.update(fid for v, fid in candidates.items() if occurrences[v] == 1)
    for targets in pts.call_targets.values():
        unused.difference_update(targets)
    return unused


def nonempty_loop_guards(fn: IRFunction) -> dict[int, str]:
    """Prove that an ascending loop takes zero trips when a tested local is nil.

    Follow the false edge of the test through short-circuit copies and literal
    arithmetic. The test must dominate the header, and the binding must be
    stable even across back edges. Keep the exit state unchanged.
    """
    heads = {bb.id for bb in fn.blocks if bb.label == "for_header"}
    if not heads or fn.has_degraded_control_flow:
        return {}
    counts = Counter(
        v
        for b in fn.blocks
        for op in b.instructions
        for v in (op.dsts if isinstance(op, Call) else (getattr(op, "dst", None),))
    )
    result = {}
    preds = fn.predecessors()
    for block in fn.blocks:
        test = block.terminator
        if not isinstance(test, Branch) or not isinstance(test.cond, Var):
            continue
        var = test.cond
        if (
            var.is_temp
            or var.is_global
            or var.is_upvalue
            or var.name in fn.captured_vars
            or counts[var] + (var.name in fn.params) != 1
        ):
            continue
        env = {var: Const(None, "nil")}
        current = test.false_target
        # Track every incoming edge to joins. Unknown conditions or unrelated
        # side effects end the proof. Only fold small exact Lua integers.
        for _ in range(16):
            bb = fn.blocks[current]

            def read(v, env=env):
                return v if isinstance(v, Const) else env.get(v)

            for op in bb.instructions:
                if isinstance(op, Assign):
                    value = read(op.src)
                elif isinstance(op, BinaryOp) and op.op in {"+", "-", "<="}:
                    a, b = read(op.left), read(op.right)
                    if not all(
                        x and x.kind == "number" and type(x.value) is int and abs(x.value) <= 2**30
                        for x in (a, b)
                    ):
                        break
                    if op.op == "<=":
                        value = Const(a.value <= b.value, "bool")
                    else:
                        value = Const(a.value + (b.value if op.op == "+" else -b.value), "number")
                else:
                    break
                if (
                    value is None
                    or op.dst.is_global
                    or op.dst.is_upvalue
                    or op.dst.name in fn.captured_vars
                ):
                    break
                env[op.dst] = value
            else:
                term = bb.terminator
                if isinstance(term, Jump):
                    current = term.target
                    continue
                if isinstance(term, Branch) and (value := read(term.cond)) is not None:
                    falsy = value.kind == "nil" or (value.kind == "bool" and value.value is False)
                    if current in heads:
                        if falsy and term.true_target != term.false_target:
                            # All paths into the loop must come through the
                            # same tested binding, including jumps to labels.
                            todo, seen = [current], {block.id}
                            while todo:
                                node = todo.pop()
                                if node not in seen:
                                    seen.add(node)
                                    todo.extend(preds[node])
                            if (
                                block.id == fn.entry_id or fn.entry_id not in seen
                            ) and term.false_target not in seen:
                                result[current] = var.name
                        break
                    current = term.false_target if falsy else term.true_target
                    continue
            break
    return result


def paired_fields(pts: PointsToResult, parse) -> set[tuple[str, int, int]]:
    """Simultaneous string captures are either both present or both absent.

    Every store to either field must be a paired capture or an adjacent
    two-field reset. Only transfer within the immediate, read-only branch.
    """
    if not pts.converged:
        return set()
    writes = defaultdict(set)
    dynamic = set()
    captures = set()
    resets = defaultdict(set)
    reads = []
    for fid, fn in pts.program.functions.items():
        if fn.is_synthetic:
            continue
        for b in fn.blocks:
            ops = b.instructions
            for i, op in enumerate(ops):
                if isinstance(op, (SetField, SetIndex)) and isinstance(op.base, Var):
                    objects = pts.points_to(fid, op.base)
                    if (
                        isinstance(op, SetIndex)
                        or len(objects) != 1
                        or fn.has_degraded_control_flow
                    ):
                        dynamic.update(objects)
                        continue
                    obj = next(iter(objects))
                    if not isinstance(obj, TableObj) or not obj.site_id.startswith("ENV_SITE@"):
                        continue
                    writes[obj, op.field].add((fid, b.id, i))
                    if (
                        i
                        and isinstance(prev := ops[i - 1], SetField)
                        and prev.base == op.base
                        and op.value == prev.value == Const(None, "nil")
                    ):
                        resets[obj, prev.field, op.field].add((fid, b.id, i - 1))
                        resets[obj, op.field, prev.field].add((fid, b.id, i))
                if not isinstance(op, Call):
                    continue
                site = CallSiteId(fid, b.id, i)
                names = pts.external_calls.get(site, ())
                if names or not pts.call_targets.get(site):
                    for arg in op.args:
                        if isinstance(arg, Var):
                            dynamic.update(pts.points_to(fid, arg))
                if (
                    names not in ({"string.match"}, {"*:match"})
                    or pts.call_targets.get(site)
                    or len(op.dsts) != 2
                    or len(op.args) != 2
                    or i + 2 >= len(ops)
                    or not isinstance(op.args[1], Const)
                    or op.args[1].kind != "string"
                    or len(parse(op.args[1].value) or ()) != 2
                ):
                    continue
                if isinstance(op.receiver, Var) and pts.points_to(fid, op.receiver):
                    continue
                x, y = ops[i + 1 : i + 3]
                if (
                    not isinstance(x, SetField)
                    or not isinstance(y, SetField)
                    or (x.value, y.value) != op.dsts
                    or not all(d.is_temp for d in op.dsts)
                    or x.base != y.base
                    or not isinstance(x.base, Var)
                    or x.field == y.field
                ):
                    continue
                for obj in pts.points_to(fid, x.base):
                    if isinstance(obj, TableObj) and obj.site_id.startswith("ENV_SITE@"):
                        captures.add((obj, x.field, y.field, fid, b.id, i))
            if (
                ops
                and isinstance(b.terminator, Branch)
                and isinstance(ops[-1], GetField)
                and ops[-1].dst == b.terminator.cond
                and isinstance(ops[-1].base, Var)
            ):
                reads.append((fid, b))
    pairs = set()
    for obj, x, y, fid, block, i in captures:
        if (
            obj in dynamic
            or writes[obj, x] - resets[obj, x, y] != {(fid, block, i + 1)}
            or writes[obj, y] - resets[obj, y, x] != {(fid, block, i + 2)}
        ):
            continue
        pairs.update(((obj, x, y), (obj, y, x)))
    safe = set()
    if not pairs:
        return safe
    for fid, b in reads:
        fn = pts.program.functions[fid]
        guard = b.instructions[-1]
        objects = pts.points_to(fid, guard.base)
        if len(objects) != 1 or fn.has_degraded_control_flow:
            continue
        obj = next(iter(objects))
        target = b.terminator.true_target
        if target == b.terminator.false_target or fn.predecessors()[target] != [b.id]:
            continue
        for i, op in enumerate(fn.blocks[target].instructions):
            if not isinstance(op, GetField):
                break
            if op.base == guard.base and (obj, guard.field, op.field) in pairs:
                safe.add((fid, target, i))
    return safe

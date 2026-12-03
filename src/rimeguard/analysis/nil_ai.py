"""Flow- and branch-sensitive Nil abstract interpretation over {BOTTOM, NIL, NON_NIL, MAYBE_NIL}."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum

from rimeguard.analysis.models import Category, Diagnostic, RuleConfig, Severity, load_rules
from rimeguard.analysis.points_to import CallSiteId, PointsToResult, TableObj
from rimeguard.frontend.ir import (
    Assign,
    BasicBlock,
    BinaryOp,
    Branch,
    Call,
    Const,
    FuncRef,
    GetField,
    GetIndex,
    Instruction,
    IRFunction,
    NewTable,
    Operand,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
    Vararg,
)

# Operators that raise a runtime error in Lua when applied to `nil`
NIL_UNSAFE_BINOPS: frozenset[str] = frozenset(
    {"..", "+", "-", "*", "/", "//", "%", "^", "<", "<=", ">", ">="}
)
NIL_UNSAFE_UNOPS: frozenset[str] = frozenset({"#", "-"})


class NilVal(Enum):
    """4-element Nil abstract lattice."""

    BOTTOM = 0
    NIL = 1
    NON_NIL = 2
    MAYBE_NIL = 3

    def join(self, other: NilVal) -> NilVal:
        if self is NilVal.BOTTOM:
            return other
        if other is NilVal.BOTTOM:
            return self
        if self is other:
            return self
        return NilVal.MAYBE_NIL


@dataclass(frozen=True)
class _CondFact:
    kind: str  # "not" | "eq_nil" | "neq_nil"
    var_name: str


@dataclass
class _NilState:
    """Abstract store at a program point: variable -> NilVal, plus nullable origin descriptions."""

    values: dict[str, NilVal]
    origins: dict[str, str]
    cond_facts: dict[str, _CondFact]
    field_vals: dict[tuple[str, str], tuple[NilVal, str | None]] = field(default_factory=dict)

    def copy(self) -> _NilState:
        return _NilState(
            values=dict(self.values),
            origins=dict(self.origins),
            cond_facts=dict(self.cond_facts),
            field_vals=dict(self.field_vals),
        )

    def join_from(
        self, other: _NilState, initial_fields: dict[tuple[str, str], tuple[NilVal, str]]
    ) -> bool:
        """In-place lattice join. Returns True if any variable value or origin changed."""
        changed = False
        all_keys = set(self.values) | set(other.values)
        for k in all_keys:
            v1 = self.values.get(k, NilVal.BOTTOM)
            v2 = other.values.get(k, NilVal.BOTTOM)
            joined = v1.join(v2)
            if joined != v1:
                self.values[k] = joined
                changed = True
            # Preserve nullable origin if either branch introduced one and joined is nullable
            if joined in (NilVal.NIL, NilVal.MAYBE_NIL):
                o1 = self.origins.get(k)
                o2 = other.origins.get(k)
                merged_origin = o1 or o2
                if merged_origin and merged_origin != o1:
                    self.origins[k] = merged_origin
                    changed = True
            elif k in self.origins:
                del self.origins[k]
                changed = True

        # Join tracked table-field Nil states (used for init -> func field summary)
        for fk in set(self.field_vals) | set(other.field_vals):
            default = initial_fields.get(fk, (NilVal.NON_NIL, None))
            fv1, fo1 = self.field_vals.get(fk, default)
            fv2, fo2 = other.field_vals.get(fk, default)
            fjoined = fv1.join(fv2)
            forig = (fo1 or fo2) if fjoined in (NilVal.NIL, NilVal.MAYBE_NIL) else None
            if (fjoined, forig) != self.field_vals.get(fk):
                self.field_vals[fk] = (fjoined, forig)
                changed = True

        # Keep cond_facts only if identical on both incoming edges
        if self.cond_facts:
            for k in list(self.cond_facts):
                if other.cond_facts.get(k) != self.cond_facts[k]:
                    del self.cond_facts[k]
                    changed = True
        return changed


def _is_nil_const(op: Operand) -> bool:
    return isinstance(op, Const) and op.kind == "nil"


class NilAbstractInterpreter:
    """Flow- and branch-sensitive intraprocedural Nil AI enriched with Points-to info."""

    def __init__(
        self,
        pts_result: PointsToResult,
        rules: RuleConfig | None = None,
        *,
        branch_refinement: bool = True,
    ) -> None:
        self.pts = pts_result
        self.program = pts_result.program
        self.rules = rules or load_rules()
        self.branch_refinement = branch_refinement
        self._init_targets = {
            target for site, targets in self.pts.call_targets.items()
            if self.program.functions[site.qfunc_id].is_synthetic
            and self.program.functions[site.qfunc_id].blocks[site.block_id].label == "init_call"
            for target in targets
        }
        # Fields written with nullable values in `init` / `<top>` (e.g., `env.f = io.open(...)`)
        self._init_nullable_fields: dict[tuple[str, str], tuple[NilVal, str]] = {}

    def _is_init_like(self, qfid: str, fn: IRFunction) -> bool:
        return (
            qfid in self._init_targets
            or fn.name == "<top>"
            or fn.name == "init"
            or fn.name.endswith(".init")
            or fn.name.endswith(":init")
        )

    def analyze(self) -> list[Diagnostic]:
        """Analyze every non-synthetic IRFunction (running init functions first to summarize env.* nilness)."""
        diagnostics: list[Diagnostic] = []
        init_funcs = [
            (qfid, fn)
            for qfid, fn in self.program.functions.items()
            if not fn.is_synthetic and self._is_init_like(qfid, fn)
        ]
        other_funcs = [
            (qfid, fn)
            for qfid, fn in self.program.functions.items()
            if not fn.is_synthetic and not self._is_init_like(qfid, fn)
        ]

        for qfid, fn in init_funcs:
            diagnostics.extend(self._analyze_function(qfid, fn, record_field_writes=True))
        for qfid, fn in other_funcs:
            diagnostics.extend(self._analyze_function(qfid, fn, record_field_writes=False))
        return diagnostics

    def _is_nullable_api(self, call_site: CallSiteId, inst: Call) -> str | None:
        """Return API label if `inst` calls a configured nullable API, else None."""
        exts = self.pts.external_calls.get(call_site, set())
        for ext in exts:
            if ext in self.rules.nil_nullable_apis:
                return ext
            # Match method form `*:get_string` against `get_string`
            if ext.startswith("*:"):
                mname = ext[2:]
                if mname in self.rules.nil_nullable_apis:
                    return ext
            elif "." in ext:
                tail = ext.rsplit(".", 1)[-1]
                if ext in self.rules.nil_nullable_apis:
                    return ext
                if tail in self.rules.nil_nullable_apis and ext.startswith("string."):
                    return ext
        if inst.is_method and inst.method_name and inst.method_name in self.rules.nil_nullable_apis:
            return f"*:{inst.method_name}"
        return None

    def _eval_operand(self, state: _NilState, op: Operand) -> tuple[NilVal, str | None]:
        if isinstance(op, Vararg):
            return NilVal.MAYBE_NIL, op.pretty()
        if isinstance(op, Const):
            return (NilVal.NIL, "nil literal") if op.kind == "nil" else (NilVal.NON_NIL, None)
        if isinstance(op, FuncRef):
            return (NilVal.NON_NIL, None)
        if isinstance(op, Var):
            val = state.values.get(op.name, NilVal.NON_NIL)
            origin = state.origins.get(op.name)
            return (val, origin)
        return (NilVal.NON_NIL, None)

    def _set_var(
        self,
        state: _NilState,
        name: str,
        val: NilVal,
        origin: str | None = None,
    ) -> None:
        state.values[name] = val
        if val in (NilVal.NIL, NilVal.MAYBE_NIL) and origin:
            state.origins[name] = origin
        else:
            state.origins.pop(name, None)
        state.cond_facts.pop(name, None)

    def _transfer_instruction(
        self,
        qfid: str,
        bb_id: int,
        inst_idx: int,
        inst: Instruction,
        state: _NilState,
        collect_diags: list[Diagnostic] | None,
    ) -> None:
        if isinstance(inst, NewTable):
            self._set_var(state, inst.dst.name, NilVal.NON_NIL)
            return

        if isinstance(inst, Assign):
            val, origin = self._eval_operand(state, inst.src)
            self._set_var(state, inst.dst.name, val, origin)
            return

        if isinstance(inst, UnaryOp):
            op_val, op_origin = self._eval_operand(state, inst.operand)
            if collect_diags is not None and inst.op in NIL_UNSAFE_UNOPS:
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_OP",
                    what=f"unary `{inst.op}` operand `{inst.operand.pretty()}`",
                    val=op_val,
                    origin=op_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
            self._set_var(state, inst.dst.name, NilVal.NON_NIL)
            if inst.op == "not" and isinstance(inst.operand, Var):
                state.cond_facts[inst.dst.name] = _CondFact("not", inst.operand.name)
            return

        if isinstance(inst, BinaryOp):
            l_val, l_origin = self._eval_operand(state, inst.left)
            r_val, r_origin = self._eval_operand(state, inst.right)
            if collect_diags is not None and inst.op in NIL_UNSAFE_BINOPS:
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_OP",
                    what=f"left operand `{inst.left.pretty()}` of `{inst.op}`",
                    val=l_val,
                    origin=l_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_OP",
                    what=f"right operand `{inst.right.pretty()}` of `{inst.op}`",
                    val=r_val,
                    origin=r_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
            self._set_var(state, inst.dst.name, NilVal.NON_NIL)
            if inst.op in ("==", "~="):
                fact_kind = "eq_nil" if inst.op == "==" else "neq_nil"
                if isinstance(inst.left, Var) and _is_nil_const(inst.right):
                    state.cond_facts[inst.dst.name] = _CondFact(fact_kind, inst.left.name)
                elif isinstance(inst.right, Var) and _is_nil_const(inst.left):
                    state.cond_facts[inst.dst.name] = _CondFact(fact_kind, inst.right.name)
            return

        if isinstance(inst, GetField):
            base_val, base_origin = self._eval_operand(state, inst.base)
            # Skip synthetic `%mfn` method-lookup GetField; the immediately following NIL_CALL reports it once
            if collect_diags is not None and not inst.dst.name.startswith("%mfn"):
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_DEREF",
                    what=f"table `{inst.base.pretty()}` when reading `.{inst.field}`",
                    val=base_val,
                    origin=base_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
            # Inherit nullable field state written in `init` (e.g. `env.f = io.open(...)`)
            res_val = NilVal.BOTTOM
            res_origin: str | None = None
            if isinstance(inst.base, Var):
                objs = self.pts.points_to(qfid, inst.base)
                for o in objs:
                    if isinstance(o, TableObj):
                        key = (o.site_id, inst.field)
                        f_val, f_orig = state.field_vals.get(
                            key, self._init_nullable_fields.get(key, (NilVal.NON_NIL, None))
                        )
                        res_val = res_val.join(f_val)
                        if f_orig and (res_origin is None or f_orig < res_origin):
                            res_origin = f_orig
            if res_val is NilVal.BOTTOM:
                res_val = NilVal.NON_NIL
            self._set_var(state, inst.dst.name, res_val, res_origin)
            return

        if isinstance(inst, SetField):
            base_val, base_origin = self._eval_operand(state, inst.base)
            if collect_diags is not None:
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_DEREF",
                    what=f"table `{inst.base.pretty()}` when writing `.{inst.field}`",
                    val=base_val,
                    origin=base_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
            if isinstance(inst.base, Var):
                v_val, v_orig = self._eval_operand(state, inst.value)
                objects = self.pts.points_to(qfid, inst.base)
                for obj in objects:
                    if isinstance(obj, TableObj):
                        key = (obj.site_id, inst.field)
                        value = v_val
                        origin = v_orig
                        if len(objects) > 1:
                            prior, prior_origin = state.field_vals.get(
                                key, self._init_nullable_fields.get(key, (NilVal.NON_NIL, None))
                            )
                            value = prior.join(value)
                            origin = origin or prior_origin
                        state.field_vals[key] = (value, origin)
            return

        if isinstance(inst, GetIndex):
            base_val, base_origin = self._eval_operand(state, inst.base)
            if collect_diags is not None:
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_DEREF",
                    what=f"table `{inst.base.pretty()}` when indexing `[...]`",
                    val=base_val,
                    origin=base_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
            self._set_var(state, inst.dst.name, NilVal.NON_NIL)
            return

        if isinstance(inst, SetIndex):
            base_val, base_origin = self._eval_operand(state, inst.base)
            if collect_diags is not None:
                self._check_deref(
                    collect_diags,
                    rule_id="NIL_DEREF",
                    what=f"table `{inst.base.pretty()}` when writing index `[...]`",
                    val=base_val,
                    origin=base_origin,
                    qfid=qfid,
                    bb_id=bb_id,
                    inst_idx=inst_idx,
                    inst=inst,
                )
            return

        if isinstance(inst, Call):
            site = CallSiteId(qfunc_id=qfid, block_id=bb_id, inst_idx=inst_idx)
            # Check receiver/callee nilness
            if collect_diags is not None:
                if inst.is_method and inst.receiver is not None:
                    r_val, r_origin = self._eval_operand(state, inst.receiver)
                    self._check_deref(
                        collect_diags,
                        rule_id="NIL_CALL",
                        what=f"receiver `{inst.receiver.pretty()}` of method `:{inst.method_name}`",
                        val=r_val,
                        origin=r_origin,
                        qfid=qfid,
                        bb_id=bb_id,
                        inst_idx=inst_idx,
                        inst=inst,
                    )
                else:
                    c_val, c_origin = self._eval_operand(state, inst.callee)
                    self._check_deref(
                        collect_diags,
                        rule_id="NIL_CALL",
                        what=f"callee `{inst.callee.pretty()}`",
                        val=c_val,
                        origin=c_origin,
                        qfid=qfid,
                        bb_id=bb_id,
                        inst_idx=inst_idx,
                        inst=inst,
                    )

            # `assert(x)` refines `x` to NON_NIL on the fall-through path
            exts = self.pts.external_calls.get(site, set())
            if "assert" in exts and inst.args and isinstance(inst.args[0], Var):
                self._set_var(state, inst.args[0].name, NilVal.NON_NIL)

            # Check if this call is a nullable API
            nullable_api = self._is_nullable_api(site, inst)
            for idx, dst in enumerate(inst.dsts):
                if idx == 0 and nullable_api is not None:
                    self._set_var(state, dst.name, NilVal.MAYBE_NIL, origin=f"{nullable_api}()")
                else:
                    self._set_var(state, dst.name, NilVal.NON_NIL)

    def _refine_branch(
        self,
        term: Branch,
        state: _NilState,
    ) -> tuple[_NilState | None, _NilState | None]:
        """Produce refined (true_state, false_state) for a conditional Branch."""
        t_state = state.copy()
        f_state = state.copy()

        cond = term.cond
        if isinstance(cond, Const):
            if cond.kind == "nil" or (cond.kind == "bool" and cond.value is False):
                return (None, f_state)
            return (t_state, None)

        if isinstance(cond, Var):
            fact = state.cond_facts.get(cond.name)
            if fact is not None:
                cur_val = state.values.get(fact.var_name, NilVal.MAYBE_NIL)
                if fact.kind == "not":
                    # `if not x then` -> False branch guarantees `x` is truthy => NON_NIL
                    if cur_val is NilVal.NIL:
                        f_state = None
                    else:
                        self._set_var(f_state, fact.var_name, NilVal.NON_NIL)
                elif fact.kind == "eq_nil":
                    # `if x == nil then` -> True: NIL, False: NON_NIL
                    if cur_val is NilVal.NON_NIL:
                        t_state = None
                    else:
                        self._set_var(t_state, fact.var_name, NilVal.NIL, origin=f"{fact.var_name} == nil")
                    if cur_val is NilVal.NIL:
                        f_state = None
                    else:
                        self._set_var(f_state, fact.var_name, NilVal.NON_NIL)
                elif fact.kind == "neq_nil":
                    # `if x ~= nil then` -> True: NON_NIL, False: NIL
                    if cur_val is NilVal.NIL:
                        t_state = None
                    else:
                        self._set_var(t_state, fact.var_name, NilVal.NON_NIL)
                    if cur_val is NilVal.NON_NIL:
                        f_state = None
                    else:
                        self._set_var(f_state, fact.var_name, NilVal.NIL, origin=f"{fact.var_name} ~= nil (false)")
            else:
                # Plain `if x then` / `x or default` / `x and x.f` -> True branch guarantees NON_NIL
                cur_val = state.values.get(cond.name, NilVal.MAYBE_NIL)
                if cur_val is NilVal.NIL:
                    t_state = None
                else:
                    self._set_var(t_state, cond.name, NilVal.NON_NIL)

        return (t_state, f_state)

    def _check_deref(
        self,
        diags: list[Diagnostic],
        *,
        rule_id: str,
        what: str,
        val: NilVal,
        origin: str | None,
        qfid: str,
        bb_id: int,
        inst_idx: int,
        inst: Instruction,
    ) -> None:
        if val is NilVal.NIL:
            src_note = f" (origin: {origin})" if origin else ""
            diags.append(
                Diagnostic(
                    rule_id=rule_id,
                    category=Category.NIL,
                    severity=Severity.HIGH,
                    message=f"Definite nil dereference on {what}{src_note}",
                    qfunc_id=qfid,
                    block_id=bb_id,
                    inst_idx=inst_idx,
                    span=inst.span,
                    trace=[f"{qfid} (BB{bb_id}): {inst.pretty()}"],
                    tags=["definite-nil"],
                )
            )
        elif val is NilVal.MAYBE_NIL and origin is not None:
            diags.append(
                Diagnostic(
                    rule_id=rule_id,
                    category=Category.NIL,
                    severity=Severity.MEDIUM,
                    message=f"Potential nil dereference on {what} without nil guard (origin: {origin})",
                    qfunc_id=qfid,
                    block_id=bb_id,
                    inst_idx=inst_idx,
                    span=inst.span,
                    trace=[f"origin: {origin}", f"{qfid} (BB{bb_id}): {inst.pretty()}"],
                    tags=["maybe-nil"],
                )
            )

    def _analyze_function(
        self,
        qfid: str,
        fn: IRFunction,
        *,
        record_field_writes: bool = False,
    ) -> list[Diagnostic]:
        if not fn.blocks:
            return []

        entry_state = _NilState(
            values={p: NilVal.NON_NIL for p in fn.params},
            origins={},
            cond_facts={},
        )
        in_states: dict[int, _NilState] = {fn.entry_id: entry_state}
        worklist: deque[int] = deque([fn.entry_id])
        in_queue: set[int] = {fn.entry_id}

        # Fixed-point worklist iteration
        while worklist:
            bb_id = worklist.popleft()
            in_queue.discard(bb_id)
            bb: BasicBlock = fn.blocks[bb_id]
            state = in_states[bb_id].copy()

            for idx, inst in enumerate(bb.instructions):
                self._transfer_instruction(qfid, bb_id, idx, inst, state, collect_diags=None)

            term = bb.terminator
            if isinstance(term, Branch):
                if self.branch_refinement:
                    t_state, f_state = self._refine_branch(term, state)
                else:
                    t_state, f_state = state.copy(), state.copy()
                outgoing = [(term.true_target, t_state), (term.false_target, f_state)]
            else:
                outgoing = [(succ, state) for succ in bb.successors()]

            for succ_id, out_state in outgoing:
                if out_state is None:
                    continue
                if succ_id not in in_states:
                    in_states[succ_id] = out_state.copy()
                    if succ_id not in in_queue:
                        worklist.append(succ_id)
                        in_queue.add(succ_id)
                elif (
                    in_states[succ_id].join_from(out_state, self._init_nullable_fields)
                    and succ_id not in in_queue
                ):
                    worklist.append(succ_id)
                    in_queue.add(succ_id)

        # Final pass over converged IN states to collect diagnostics (no duplicate alerts)
        diags: list[Diagnostic] = []
        seen_sites: set[tuple[int, int, str]] = set()
        exit_field_summary: dict[tuple[str, str], tuple[NilVal, str | None]] = {}

        for bb in fn.blocks:
            if bb.id not in in_states:
                continue
            state = in_states[bb.id].copy()
            for idx, inst in enumerate(bb.instructions):
                before = len(diags)
                self._transfer_instruction(qfid, bb.id, idx, inst, state, collect_diags=diags)
                if len(diags) > before:
                    # Deduplicate identical instruction diagnostics
                    kept: list[Diagnostic] = []
                    for d in diags[before:]:
                        key = (d.block_id, d.inst_idx, d.rule_id)
                        if key not in seen_sites:
                            seen_sites.add(key)
                            kept.append(d)
                    diags[before:] = kept
            # Record final field states at function exits (overwrite-aware)
            if record_field_writes and not bb.successors():
                for fk, (fv, fo) in state.field_vals.items():
                    if fk not in exit_field_summary:
                        exit_field_summary[fk] = (fv, fo)
                    else:
                        prev_v, prev_o = exit_field_summary[fk]
                        joined = prev_v.join(fv)
                        orig = (prev_o or fo) if joined in (NilVal.NIL, NilVal.MAYBE_NIL) else None
                        exit_field_summary[fk] = (joined, orig)

        if record_field_writes:
            for fk, (fv, fo) in exit_field_summary.items():
                if fv in (NilVal.NIL, NilVal.MAYBE_NIL) and fo is not None:
                    self._init_nullable_fields[fk] = (fv, fo)
                else:
                    self._init_nullable_fields.pop(fk, None)
        return diags


def analyze_nil(
    pts_result: PointsToResult,
    rules: RuleConfig | None = None,
    *,
    branch_refinement: bool = True,
) -> list[Diagnostic]:
    """Run branch-sensitive Nil abstract interpretation over a Program."""
    return NilAbstractInterpreter(
        pts_result,
        rules=rules,
        branch_refinement=branch_refinement,
    ).analyze()

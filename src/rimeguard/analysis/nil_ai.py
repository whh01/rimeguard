"""Flow- and branch-sensitive Nil abstract interpretation over {BOTTOM, NIL, NON_NIL, MAYBE_NIL}."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

from rimeguard.analysis.models import Category, Diagnostic, RuleConfig, Severity, load_rules
from rimeguard.analysis.points_to import CallSiteId, ExternalObj, FuncObj, PointsToResult, TableObj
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
    Return,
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

# Single decimal fields only. A leading ! selects UTC without changing the digits.
# Exclude locale-dependent names, composite formats, %Y and the *t table form.
_DECIMAL_DATE_FORMAT = re.compile(r"!?%[dHIjmMSUwWy]")

# Strictly guaranteed base-10 decimal Lua pattern bodies (never empty, always valid for tonumber())
_DIGIT_CLASS = r"(?:%d|\[0-9\])"
_INT_PART = rf"(?:{_DIGIT_CLASS}\+|{_DIGIT_CLASS}+)"
_SIGN_PART = r"(?:\[(?:\+-|-\+|%-\+|\+%-)\]\?|%-\?)?"
_GUARANTEED_DEC_PATTERN_RE = re.compile(rf"^{_SIGN_PART}{_INT_PART}(?:%\.{_INT_PART})?$")


def _is_guaranteed_decimal_pattern(body: str) -> bool:
    """Return True iff any string matching Lua pattern `body` is guaranteed valid for `tonumber()`."""
    return bool(body and _GUARANTEED_DEC_PATTERN_RE.match(body))


def _parse_lua_pattern_captures(pattern: str) -> list[str] | None:
    """Parse Lua pattern capture bodies `(...)` in opening order, or None if malformed."""
    captures: list[str] = []
    stack: list[tuple[int, int]] = []  # (capture_index, start_pos_after_open_paren)
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "%":
            if i + 1 >= n:
                return None
            nxt = pattern[i + 1]
            if nxt == "b":
                if i + 3 >= n:
                    return None
                i += 4
                continue
            i += 2
            continue
        if ch == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            while i < n and pattern[i] != "]":
                if pattern[i] == "%":
                    i += 2
                else:
                    i += 1
            if i >= n:
                return None
            i += 1
            continue
        if ch == "(":
            cap_idx = len(captures)
            captures.append("")
            stack.append((cap_idx, i + 1))
            i += 1
            continue
        if ch == ")":
            if not stack:
                return None
            cap_idx, start = stack.pop()
            captures[cap_idx] = pattern[start:i]
            i += 1
            continue
        i += 1
    if stack:
        return None
    return captures


def _pattern_capture_info(pattern: str, *, is_find: bool) -> tuple[int, set[int]]:
    """Return `(coupled_return_count, numeric_dst_indices)` for a constant Lua pattern."""
    captures = _parse_lua_pattern_captures(pattern)
    if captures is None:
        return (1, set())
    numeric_dsts: set[int] = set()
    if is_find:
        # string.find returns (start, end, cap1, cap2, ...)
        for cap_idx, body in enumerate(captures):
            if _is_guaranteed_decimal_pattern(body):
                numeric_dsts.add(cap_idx + 2)
        return (2 + len(captures), numeric_dsts)
    if not captures:
        stripped = pattern.removeprefix("^")
        if stripped.endswith("$") and not stripped.endswith("%$"):
            stripped = stripped[:-1]
        if _is_guaranteed_decimal_pattern(stripped):
            numeric_dsts.add(0)
        return (1, numeric_dsts)
    for cap_idx, body in enumerate(captures):
        if _is_guaranteed_decimal_pattern(body):
            numeric_dsts.add(cap_idx)
    return (len(captures), numeric_dsts)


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
    falsy_vars: set[str] = field(default_factory=set)
    truthy_vars: set[str] = field(default_factory=set)
    guarded_fields: set[tuple[str, str]] = field(default_factory=set)
    guarded_vars: set[str] = field(default_factory=set)
    truthy_field_implies: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    falsy_field_implies: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    exact_field_alias: dict[str, tuple[str, str]] = field(default_factory=dict)
    truthy_var_implies: dict[str, set[str]] = field(default_factory=dict)
    falsy_var_implies: dict[str, set[str]] = field(default_factory=dict)
    numeric_strs: set[str] = field(default_factory=set)

    def copy(self) -> _NilState:
        return _NilState(
            values=dict(self.values),
            origins=dict(self.origins),
            cond_facts=dict(self.cond_facts),
            field_vals=dict(self.field_vals),
            falsy_vars=set(self.falsy_vars),
            truthy_vars=set(self.truthy_vars),
            guarded_fields=set(self.guarded_fields),
            guarded_vars=set(self.guarded_vars),
            truthy_field_implies={k: set(v) for k, v in self.truthy_field_implies.items()},
            falsy_field_implies={k: set(v) for k, v in self.falsy_field_implies.items()},
            exact_field_alias=dict(self.exact_field_alias),
            truthy_var_implies={k: set(v) for k, v in self.truthy_var_implies.items()},
            falsy_var_implies={k: set(v) for k, v in self.falsy_var_implies.items()},
            numeric_strs=set(self.numeric_strs),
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

        # Join truthy implication maps using falsy_vars (and falsy implication maps using truthy_vars)
        # before updating falsy_vars / truthy_vars:
        # - If `v` is provably falsy on one edge, `v` being truthy after join must come from the other edge (`and`).
        # - If `v` is provably truthy on one edge, `v` being falsy after join must come from the other edge (`or`).
        prev_falsy = self.falsy_vars
        prev_truthy = self.truthy_vars
        for map_attr, excl_self, excl_other in (
            ("truthy_field_implies", prev_falsy, other.falsy_vars),
            ("truthy_var_implies", prev_falsy, other.falsy_vars),
            ("falsy_field_implies", prev_truthy, other.truthy_vars),
            ("falsy_var_implies", prev_truthy, other.truthy_vars),
        ):
            m1: dict[str, set] = getattr(self, map_attr)
            m2: dict[str, set] = getattr(other, map_attr)
            for v in list(set(m1) | set(m2)):
                e1 = v in excl_self
                e2 = v in excl_other
                if e2 and not e1:
                    merged = set(m1.get(v, ()))
                elif e1 and not e2:
                    merged = set(m2.get(v, ()))
                else:
                    merged = m1.get(v, set()) & m2.get(v, set())
                old = m1.get(v)
                if merged:
                    if merged != old:
                        m1[v] = merged
                        changed = True
                elif v in m1:
                    del m1[v]
                    changed = True

        # Intersect must-hold path sets across incoming edges
        for set_attr in ("falsy_vars", "truthy_vars", "guarded_fields", "guarded_vars", "numeric_strs"):
            s1: set = getattr(self, set_attr)
            s2: set = getattr(other, set_attr)
            merged_set = s1 & s2
            if merged_set != s1:
                setattr(self, set_attr, merged_set)
                changed = True

        # Keep exact_field_alias only if identical on both incoming edges
        if self.exact_field_alias:
            for k in list(self.exact_field_alias):
                if other.exact_field_alias.get(k) != self.exact_field_alias[k]:
                    del self.exact_field_alias[k]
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
        self._direct_dates: set[tuple[str, Var]] = set()
        self._rebound_builtins: set[str] = set()
        self._private_helpers: set[str] = self._collect_call_facts()
        self._entry_numeric_params: dict[str, set[str]] = {}

    def _collect_call_facts(self) -> set[str]:
        """Collect builtin references and identify local helpers with known, non-escaping callers."""
        candidates = {
            qfid
            for qfid, fn in self.program.functions.items()
            if not fn.is_synthetic and not self._is_init_like(qfid, fn)
        }
        escaped: set[str] = set()
        called_by_non_synth: set[str] = set()

        for site, targets in self.pts.call_targets.items():
            caller_fn = self.program.functions[site.qfunc_id]
            if caller_fn.is_synthetic:
                escaped.update(targets)
            else:
                called_by_non_synth.update(targets)

        def _mark_escaping(qfid: str, op: Operand) -> None:
            if isinstance(op, FuncRef):
                mod_key = qfid.split("::", 1)[0]
                escaped.add(f"{mod_key}::{op.func_id}")
                return
            if isinstance(op, Var):
                for obj in self.pts.points_to(qfid, op):
                    if isinstance(obj, FuncObj):
                        escaped.add(obj.qfunc_id)

        for qfid, fn in self.program.functions.items():
            if fn.is_synthetic:
                continue
            for bb in fn.blocks:
                for inst in bb.instructions:
                    # External fields do not participate in table points-to writes.
                    # A visible replacement (including through an alias) invalidates
                    # the standard library contract throughout this program.
                    if (
                        isinstance(inst, GetField) and inst.field == "date"
                        and isinstance(inst.base, Var) and inst.base.is_global
                        and inst.base.name == "os"
                    ):
                        self._direct_dates.add((qfid, inst.dst))
                    if isinstance(inst, (SetField, SetIndex)):
                        if (
                            isinstance(inst.base, Var)
                            and (isinstance(inst, SetIndex) or inst.field == "date")
                            and ExternalObj("os") in self.pts.points_to(qfid, inst.base)
                        ):
                            self._rebound_builtins.add("os")
                        if isinstance(inst.base, Var) and inst.base.name in {"_G", "_ENV"}:
                            if isinstance(inst, SetField):
                                self._rebound_builtins.add(inst.field)
                            else:
                                self._rebound_builtins.update(("os", "tonumber"))
                        _mark_escaping(qfid, inst.value)
                    elif isinstance(inst, Assign):
                        if inst.dst.name == "_ENV":
                            self._rebound_builtins.update(("os", "tonumber"))
                        if inst.dst.is_global:
                            self._rebound_builtins.add(inst.dst.name)
                            _mark_escaping(qfid, inst.src)
                    elif isinstance(inst, Call):
                        for arg in inst.args:
                            _mark_escaping(qfid, arg)
                if isinstance(bb.terminator, Return):
                    for rv in bb.terminator.values:
                        _mark_escaping(qfid, rv)

        return (candidates & called_by_non_synth) - escaped

    def _widen_mutated_init_nil_fields(self, other_funcs: list[tuple[str, IRFunction]]) -> None:
        """If a field initialized to literal `nil` is written non-nil in another function, widen to MAYBE_NIL."""
        mutated: set[tuple[str, str]] = set()
        for qfid, fn in other_funcs:
            for bb in fn.blocks:
                for inst in bb.instructions:
                    if isinstance(inst, SetField) and isinstance(inst.base, Var) and not _is_nil_const(inst.value):
                        for obj in self.pts.points_to(qfid, inst.base):
                            if isinstance(obj, TableObj):
                                mutated.add((obj.site_id, inst.field))
        for fk in mutated:
            existing = self._init_nullable_fields.get(fk)
            if existing is not None and existing[0] is NilVal.NIL:
                self._init_nullable_fields[fk] = (NilVal.MAYBE_NIL, existing[1])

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

        init_diags: list[Diagnostic] = []
        call_arg_records: dict[str, dict[CallSiteId, set[str]]] = {}
        for qfid, fn in init_funcs:
            init_diags.extend(
                self._analyze_function(
                    qfid, fn, record_field_writes=True, call_arg_records=call_arg_records
                )
            )

        self._widen_mutated_init_nil_fields(other_funcs)

        other_diags_by_fn: dict[str, list[Diagnostic]] = {}
        for qfid, fn in other_funcs:
            other_diags_by_fn[qfid] = self._analyze_function(
                qfid, fn, record_field_writes=False, call_arg_records=call_arg_records
            )

        # Propagate guaranteed numeric-string args into private non-escaping helpers (bounded fixed-point)
        if self._private_helpers and call_arg_records:
            for _ in range(4):
                changed_targets: list[str] = []
                for target_qfid in sorted(self._private_helpers):
                    records_by_site = call_arg_records.get(target_qfid)
                    if not records_by_site:
                        continue
                    record_list = list(records_by_site.values())
                    common = set(record_list[0])
                    for rec in record_list[1:]:
                        common &= rec
                    if common != self._entry_numeric_params.get(target_qfid, set()):
                        self._entry_numeric_params[target_qfid] = common
                        changed_targets.append(target_qfid)
                if not changed_targets:
                    break
                # Re-analyze only updated private helpers and update their outgoing call records
                for target_qfid in changed_targets:
                    fn = self.program.functions[target_qfid]
                    other_diags_by_fn[target_qfid] = self._analyze_function(
                        target_qfid,
                        fn,
                        record_field_writes=False,
                        call_arg_records=call_arg_records,
                    )

        diagnostics = list(init_diags)
        for qfid, _ in other_funcs:
            diagnostics.extend(other_diags_by_fn[qfid])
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
        state.truthy_field_implies.pop(name, None)
        state.falsy_field_implies.pop(name, None)
        state.exact_field_alias.pop(name, None)
        state.truthy_var_implies.pop(name, None)
        state.falsy_var_implies.pop(name, None)
        state.numeric_strs.discard(name)
        state.truthy_vars.discard(name)
        state.guarded_vars.discard(name)
        if val is NilVal.NIL:
            state.falsy_vars.add(name)
        else:
            state.falsy_vars.discard(name)
        # Overwriting `name` breaks any coupling from other vars -> `name`
        for other_set in state.truthy_var_implies.values():
            other_set.discard(name)
        for other_set in state.falsy_var_implies.values():
            other_set.discard(name)

    def _attach_active_guards(self, state: _NilState, dst_name: str) -> None:
        """Tag a newly computed value with the active enclosing branch guards."""
        if state.guarded_fields:
            state.truthy_field_implies.setdefault(dst_name, set()).update(state.guarded_fields)
            state.falsy_field_implies.setdefault(dst_name, set()).update(state.guarded_fields)
        if state.guarded_vars:
            gv = state.guarded_vars - {dst_name}
            if gv:
                state.truthy_var_implies.setdefault(dst_name, set()).update(gv)
                state.falsy_var_implies.setdefault(dst_name, set()).update(gv)

    def _refine_var_non_nil(
        self,
        state: _NilState,
        name: str,
        *,
        truthy: bool,
    ) -> None:
        """Refine `name` to NON_NIL without discarding its numeric-string or field-alias facts."""
        state.values[name] = NilVal.NON_NIL
        state.origins.pop(name, None)
        state.cond_facts.pop(name, None)
        state.falsy_vars.discard(name)
        if not name.startswith("%"):
            state.guarded_vars.add(name)
        if truthy:
            state.truthy_vars.add(name)
            for fk in state.truthy_field_implies.get(name, ()):
                state.field_vals[fk] = (NilVal.NON_NIL, None)
                state.guarded_fields.add(fk)
            for coupled in list(state.truthy_var_implies.get(name, ())):
                if state.values.get(coupled) in (NilVal.NIL, NilVal.MAYBE_NIL):
                    state.values[coupled] = NilVal.NON_NIL
                    state.origins.pop(coupled, None)
                    state.falsy_vars.discard(coupled)
                if not coupled.startswith("%"):
                    state.guarded_vars.add(coupled)
        else:
            fk = state.exact_field_alias.get(name)
            if fk is not None:
                state.field_vals[fk] = (NilVal.NON_NIL, None)
                state.guarded_fields.add(fk)

    def _refine_var_falsy(self, state: _NilState, name: str) -> None:
        """Apply facts known to hold when `name` evaluates to falsy (essential for `or` guards)."""
        state.falsy_vars.add(name)
        state.truthy_vars.discard(name)
        for fk in state.falsy_field_implies.get(name, ()):
            state.field_vals[fk] = (NilVal.NON_NIL, None)
            state.guarded_fields.add(fk)
        for coupled in list(state.falsy_var_implies.get(name, ())):
            if state.values.get(coupled) in (NilVal.NIL, NilVal.MAYBE_NIL):
                state.values[coupled] = NilVal.NON_NIL
                state.origins.pop(coupled, None)
                state.falsy_vars.discard(coupled)
            if not coupled.startswith("%"):
                state.guarded_vars.add(coupled)

    def _invalidate_field_aliases(self, state: _NilState, key: tuple[str, str]) -> None:
        """Invalidate variable -> field aliases after mutating `(site_id, field)`."""
        state.guarded_fields.discard(key)
        for mapping in (state.truthy_field_implies, state.falsy_field_implies):
            for v in list(mapping):
                s = mapping[v]
                if key in s:
                    s.discard(key)
                    if not s:
                        del mapping[v]
        for v in list(state.exact_field_alias):
            if state.exact_field_alias[v] == key:
                del state.exact_field_alias[v]

    def _transfer_instruction(
        self,
        qfid: str,
        bb_id: int,
        inst_idx: int,
        inst: Instruction,
        state: _NilState,
        collect_diags: list[Diagnostic] | None,
        call_arg_records: dict[str, dict[CallSiteId, set[str]]] | None = None,
    ) -> None:
        if isinstance(inst, NewTable):
            self._set_var(state, inst.dst.name, NilVal.NON_NIL)
            state.truthy_vars.add(inst.dst.name)
            self._attach_active_guards(state, inst.dst.name)
            return

        if isinstance(inst, Assign):
            val, origin = self._eval_operand(state, inst.src)
            src_falsy = (
                (isinstance(inst.src, Var) and inst.src.name in state.falsy_vars)
                or (
                    isinstance(inst.src, Const)
                    and (inst.src.kind == "nil" or (inst.src.kind == "bool" and inst.src.value is False))
                )
            )
            src_truthy = (
                (isinstance(inst.src, Var) and inst.src.name in state.truthy_vars)
                or (
                    isinstance(inst.src, Const)
                    and inst.src.kind != "nil"
                    and not (inst.src.kind == "bool" and inst.src.value is False)
                )
            )
            src_t_field = (
                set(state.truthy_field_implies[inst.src.name])
                if isinstance(inst.src, Var) and inst.src.name in state.truthy_field_implies
                else set()
            )
            src_f_field = (
                set(state.falsy_field_implies[inst.src.name])
                if isinstance(inst.src, Var) and inst.src.name in state.falsy_field_implies
                else set()
            )
            src_exact_alias = (
                state.exact_field_alias.get(inst.src.name)
                if isinstance(inst.src, Var)
                else None
            )
            src_t_var = (
                set(state.truthy_var_implies[inst.src.name])
                if isinstance(inst.src, Var) and inst.src.name in state.truthy_var_implies
                else set()
            )
            src_f_var = (
                set(state.falsy_var_implies[inst.src.name])
                if isinstance(inst.src, Var) and inst.src.name in state.falsy_var_implies
                else set()
            )
            src_numeric = (
                (isinstance(inst.src, Var) and inst.src.name in state.numeric_strs)
                or (isinstance(inst.src, Const) and inst.src.kind == "number")
            )
            self._set_var(state, inst.dst.name, val, origin)
            if src_falsy:
                state.falsy_vars.add(inst.dst.name)
            if src_truthy:
                state.truthy_vars.add(inst.dst.name)
            if src_t_field:
                state.truthy_field_implies[inst.dst.name] = src_t_field
            if src_f_field:
                state.falsy_field_implies[inst.dst.name] = src_f_field
            if src_exact_alias is not None:
                state.exact_field_alias[inst.dst.name] = src_exact_alias
            src_t_var.discard(inst.dst.name)
            if src_t_var:
                state.truthy_var_implies[inst.dst.name] = src_t_var
            src_f_var.discard(inst.dst.name)
            if src_f_var:
                state.falsy_var_implies[inst.dst.name] = src_f_var
            if src_numeric:
                state.numeric_strs.add(inst.dst.name)
            self._attach_active_guards(state, inst.dst.name)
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
            self._attach_active_guards(state, inst.dst.name)
            if inst.op == "not" and isinstance(inst.operand, Var):
                state.cond_facts[inst.dst.name] = _CondFact("not", inst.operand.name)
                # `not x` being falsy means `x` was truthy (needed when `not x` is inside an `or` chain)
                if not inst.operand.name.startswith("%"):
                    state.falsy_var_implies.setdefault(inst.dst.name, set()).add(inst.operand.name)
                if inst.operand.name in state.truthy_var_implies:
                    state.falsy_var_implies.setdefault(inst.dst.name, set()).update(
                        state.truthy_var_implies[inst.operand.name]
                    )
                if inst.operand.name in state.truthy_field_implies:
                    state.falsy_field_implies.setdefault(inst.dst.name, set()).update(
                        state.truthy_field_implies[inst.operand.name]
                    )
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
            self._attach_active_guards(state, inst.dst.name)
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
            table_objs: list[TableObj] = []
            if isinstance(inst.base, Var):
                objs = self.pts.points_to(qfid, inst.base)
                for o in objs:
                    if isinstance(o, TableObj):
                        table_objs.append(o)
                        key = (o.site_id, inst.field)
                        f_val, f_orig = state.field_vals.get(
                            key, self._init_nullable_fields.get(key, (NilVal.NON_NIL, None))
                        )
                        res_val = res_val.join(f_val)
                        if f_orig and (res_origin is None or f_orig < res_origin):
                            res_origin = f_orig
            if res_val is NilVal.BOTTOM:
                res_val = NilVal.NON_NIL
            base_implies = (
                set(state.truthy_field_implies[inst.base.name])
                if isinstance(inst.base, Var) and inst.base.name in state.truthy_field_implies
                else set()
            )
            self._set_var(state, inst.dst.name, res_val, res_origin)
            self._attach_active_guards(state, inst.dst.name)
            if len(table_objs) == 1:
                fk = (table_objs[0].site_id, inst.field)
                state.exact_field_alias[inst.dst.name] = fk
                base_implies.add(fk)
            if base_implies:
                state.truthy_field_implies.setdefault(inst.dst.name, set()).update(base_implies)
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
                        self._invalidate_field_aliases(state, key)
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

            # Record numeric-string actuals passed to private non-escaping helpers
            if call_arg_records is not None:
                targets = self.pts.call_targets.get(site, set())
                for target_qfid in targets:
                    if target_qfid not in self._private_helpers:
                        continue
                    target_fn = self.program.functions[target_qfid]
                    passed_numeric: set[str] = set()
                    for idx, param_name in enumerate(target_fn.params):
                        if idx >= len(inst.args):
                            break
                        arg = inst.args[idx]
                        if isinstance(arg, Vararg):
                            break
                        if (isinstance(arg, Const) and arg.kind == "number") or (
                            isinstance(arg, Var)
                            and state.values.get(arg.name, NilVal.NON_NIL) is NilVal.NON_NIL
                            and arg.name in state.numeric_strs
                        ):
                            passed_numeric.add(param_name)
                    call_arg_records.setdefault(target_qfid, {})[site] = passed_numeric

            # `assert(x)` refines `x` (and its implied field/var guards) to NON_NIL on fall-through
            exts = self.pts.external_calls.get(site, set())
            if "assert" in exts and inst.args and isinstance(inst.args[0], Var):
                self._refine_var_non_nil(state, inst.args[0].name, truthy=True)

            # Check if `tonumber(arg)` is guaranteed non-nil because `arg` is a non-nil decimal string/number
            is_guaranteed_tonumber = False
            # Explicit bases use integer-only syntax, unlike ordinary tonumber.
            if (
                exts == {"tonumber"} and not self.pts.call_targets.get(site)
                and "tonumber" not in self._rebound_builtins
                and isinstance(inst.callee, Var) and inst.callee.is_global
                and inst.callee.name == "tonumber" and len(inst.args) == 1
            ):
                arg0 = inst.args[0]
                is_guaranteed_tonumber = (isinstance(arg0, Const) and arg0.kind == "number") or (
                    isinstance(arg0, Var)
                    and state.values.get(arg0.name, NilVal.NON_NIL) is NilVal.NON_NIL
                    and arg0.name in state.numeric_strs
                )

            # Check for constant-pattern string.match / string.find numeric captures
            is_match_call = (
                "string.match" in exts
                or "*:match" in exts
                or (inst.is_method and inst.method_name == "match")
            )
            is_find_call = (
                "string.find" in exts
                or "*:find" in exts
                or (inst.is_method and inst.method_name == "find")
            )
            coupled_count = 1
            numeric_dst_indices: set[int] = set()
            # On normal return the standard os.date emits decimal digits
            # for these directives. Only its first return value has this fact.
            if (
                exts == {"os.date"} and self.pts.converged and not self.pts.call_targets.get(site)
                and "os" not in self._rebound_builtins
                and isinstance(inst.callee, Var) and (qfid, inst.callee) in self._direct_dates
                and 1 <= len(inst.args) <= 2 and isinstance(inst.args[0], Const)
                and inst.args[0].kind == "string" and isinstance(inst.args[0].value, str)
                and _DECIMAL_DATE_FORMAT.fullmatch(inst.args[0].value)
            ):
                numeric_dst_indices.add(0)
            if (is_match_call or is_find_call) and len(inst.args) >= 2:
                pat_arg = inst.args[1]
                if isinstance(pat_arg, Const) and pat_arg.kind == "string" and isinstance(pat_arg.value, str):
                    coupled_count, numeric_dst_indices = _pattern_capture_info(
                        pat_arg.value, is_find=is_find_call
                    )

            # Check if this call is a nullable API
            nullable_api = self._is_nullable_api(site, inst)
            if nullable_api == "tonumber" and is_guaranteed_tonumber:
                nullable_api = None

            coupled_names: list[str] = []
            for idx, dst in enumerate(inst.dsts):
                is_coupled_nullable = (
                    nullable_api is not None
                    and (is_match_call or is_find_call)
                    and idx < coupled_count
                )
                if (idx == 0 and nullable_api is not None) or is_coupled_nullable:
                    self._set_var(state, dst.name, NilVal.MAYBE_NIL, origin=f"{nullable_api}()")
                    if is_coupled_nullable:
                        coupled_names.append(dst.name)
                else:
                    self._set_var(state, dst.name, NilVal.NON_NIL)
                self._attach_active_guards(state, dst.name)
                if idx in numeric_dst_indices:
                    state.numeric_strs.add(dst.name)

            # Checking truthiness of any capture from the same match/find refines all its sibling captures
            if len(coupled_names) > 1:
                all_coupled = set(coupled_names)
                for name in coupled_names:
                    siblings = all_coupled - {name}
                    if siblings:
                        state.truthy_var_implies.setdefault(name, set()).update(siblings)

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
                    # `if not x then` -> True: cond is truthy & x is falsy; False: x is truthy => NON_NIL
                    t_state.truthy_vars.add(cond.name)
                    self._refine_var_falsy(t_state, fact.var_name)
                    if cur_val is NilVal.NIL:
                        f_state = None
                    else:
                        self._refine_var_non_nil(f_state, fact.var_name, truthy=True)
                        self._refine_var_falsy(f_state, cond.name)
                elif fact.kind == "eq_nil":
                    # `if x == nil then` -> True: NIL, False: NON_NIL
                    if cur_val is NilVal.NON_NIL:
                        t_state = None
                    else:
                        t_state.truthy_vars.add(cond.name)
                        fk = t_state.exact_field_alias.get(fact.var_name)
                        self._set_var(t_state, fact.var_name, NilVal.NIL, origin=f"{fact.var_name} == nil")
                        if fk is not None:
                            t_state.field_vals[fk] = (NilVal.NIL, f"{fact.var_name} == nil")
                    if cur_val is NilVal.NIL:
                        f_state = None
                    else:
                        self._refine_var_non_nil(f_state, fact.var_name, truthy=False)
                        self._refine_var_falsy(f_state, cond.name)
                elif fact.kind == "neq_nil":
                    # `if x ~= nil then` -> True: NON_NIL, False: NIL
                    if cur_val is NilVal.NIL:
                        t_state = None
                    else:
                        t_state.truthy_vars.add(cond.name)
                        self._refine_var_non_nil(t_state, fact.var_name, truthy=False)
                    if cur_val is NilVal.NON_NIL:
                        f_state = None
                    else:
                        self._refine_var_falsy(f_state, cond.name)
                        fk = f_state.exact_field_alias.get(fact.var_name)
                        self._set_var(
                            f_state, fact.var_name, NilVal.NIL, origin=f"{fact.var_name} ~= nil (false)"
                        )
                        if fk is not None:
                            f_state.field_vals[fk] = (NilVal.NIL, f"{fact.var_name} ~= nil (false)")
            else:
                # Plain `if x then` / `x or default` / `x and x.f` -> True: NON_NIL, False: falsy
                cur_val = state.values.get(cond.name, NilVal.MAYBE_NIL)
                if cur_val is NilVal.NIL:
                    t_state = None
                else:
                    self._refine_var_non_nil(t_state, cond.name, truthy=True)
                self._refine_var_falsy(f_state, cond.name)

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
        call_arg_records: dict[str, dict[CallSiteId, set[str]]] | None = None,
    ) -> list[Diagnostic]:
        if not fn.blocks:
            return []

        entry_state = _NilState(
            values={p: NilVal.NON_NIL for p in fn.params},
            origins={},
            cond_facts={},
            numeric_strs=set(self._entry_numeric_params.get(qfid, ())),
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
                self._transfer_instruction(
                    qfid,
                    bb.id,
                    idx,
                    inst,
                    state,
                    collect_diags=diags,
                    call_arg_records=call_arg_records,
                )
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

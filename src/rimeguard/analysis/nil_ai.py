"""Flow- and branch-sensitive Nil abstract interpretation over {BOTTOM, NIL, NON_NIL, MAYBE_NIL}."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

from rimeguard.analysis.clock_contracts import current_date_calls, date_params
from rimeguard.analysis.closure_guards import guarded_pcall_reads
from rimeguard.analysis.date_contracts import forced_break_headers, rematch_sites, validator_guards
from rimeguard.analysis.digit_flows import digit_conversions, matches_empty_prefix
from rimeguard.analysis.field_contracts import FieldContracts
from rimeguard.analysis.local_proofs import (
    nonempty_loop_guards,
    paired_fields,
    unused_local_functions,
)
from rimeguard.analysis.models import Category, Diagnostic, RuleConfig, Severity, load_rules
from rimeguard.analysis.points_to import CallSiteId, ExternalObj, FuncObj, PointsToResult, TableObj
from rimeguard.analysis.repeated_matches import repeated_matches
from rimeguard.analysis.sort_contracts import safe_sort_matches
from rimeguard.analysis.string_shapes import (
    bounded_patterns,
    date_digits,
    pattern_digits,
    slice_digits,
)
from rimeguard.analysis.value_contracts import infeasible_length_edges, infeasible_sign_edges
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

_MODELED_LIBRARIES = frozenset({"os", "string", "math", "table"})
_MODELED_GLOBALS = _MODELED_LIBRARIES | {"tonumber", "pcall", "type", "tostring", "pairs"}

# Operators that raise a runtime error in Lua when applied to `nil`
NIL_UNSAFE_BINOPS: frozenset[str] = frozenset(
    {"..", "+", "-", "*", "/", "//", "%", "^", "<", "<=", ">", ">=", "&", "|", "~", "<<", ">>"}
)
NIL_UNSAFE_UNOPS: frozenset[str] = frozenset({"#", "-", "~"})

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
    compositions: dict[str, str] = field(default_factory=dict)
    hex_strs: set[str] = field(default_factory=set)
    nonfalse_results: set[str] = field(default_factory=set)
    nullable_handles: set[str] = field(default_factory=set)
    numeric_strs: set[str] = field(default_factory=set)
    # Conditional lower bound: every non-nil value is an unsigned digit string.
    digit_lengths: dict[str, int] = field(default_factory=dict)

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
            compositions=dict(self.compositions),
            hex_strs=set(self.hex_strs),
            nonfalse_results=set(self.nonfalse_results),
            nullable_handles=set(self.nullable_handles),
            numeric_strs=set(self.numeric_strs),
            digit_lengths=self.digit_lengths.copy(),
        )

    def join_from(
        self, other: _NilState, initial_fields: dict[tuple[str, str], tuple[NilVal, str]]
    ) -> bool:
        """In-place lattice join. Returns True if any variable value or origin changed."""
        changed = False
        if not other.nullable_handles <= self.nullable_handles:
            self.nullable_handles.update(other.nullable_handles)
            changed = True
        # An explicit nil edge adds no non-nil alternatives. Unknown strings,
        # false, missing facts or a different kind of number destroy the bound.
        if self.digit_lengths or other.digit_lengths:
            for name in self.digit_lengths.keys() | other.digit_lengths.keys():
                left = self.digit_lengths.get(name, 0)
                right = other.digit_lengths.get(name, 0)
                if self.values.get(name) is NilVal.NIL:
                    bound = right
                elif other.values.get(name) is NilVal.NIL:
                    bound = left
                else:
                    bound = min(left, right)
                if bound != left:
                    if bound:
                        self.digit_lengths[name] = bound
                    else:
                        del self.digit_lengths[name]
                    changed = True
        # Preserve co-initialization: when flag can only be truthy on one
        # edge, locals definitely initialized on that edge are safe under flag.
        left_only: set[str] = set()
        right_only: set[str] = set()
        for k in self.values.keys() | other.values.keys():
            v1 = self.values.get(k, NilVal.BOTTOM)
            v2 = other.values.get(k, NilVal.BOTTOM)
            if v1 is not v2 and not k.startswith("%"):
                if v1 is NilVal.NON_NIL and v2 is not NilVal.BOTTOM:
                    left_only.add(k)
                elif v2 is NilVal.NON_NIL and v1 is not NilVal.BOTTOM:
                    right_only.add(k)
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
            keys = set(m1) | set(m2)
            if map_attr == "truthy_var_implies" and (left_only or right_only):
                keys.update(
                    k for k in excl_self ^ excl_other
                    if k in self.values and k in other.values and not k.startswith("%")
                )
            for v in keys:
                e1 = v in excl_self
                e2 = v in excl_other
                if e2 and not e1:
                    merged = set(m1.get(v, ()))
                elif e1 and not e2:
                    merged = set(m2.get(v, ()))
                else:
                    merged = m1.get(v, set()) & m2.get(v, set())
                if map_attr in ("truthy_var_implies", "falsy_var_implies"):
                    if e1 != e2:
                        merged.update(right_only if e1 else left_only)
                        merged.discard(v)
                    elif not e1:
                        merged.update(m1.get(v, set()) & right_only)
                        merged.update(m2.get(v, set()) & left_only)
                old = m1.get(v)
                if merged:
                    if merged != old:
                        m1[v] = merged
                        changed = True
                elif v in m1:
                    del m1[v]
                    changed = True

        # Intersect must-hold path sets across incoming edges
        for set_attr in ("falsy_vars", "truthy_vars", "guarded_fields", "guarded_vars",
                         "numeric_strs", "hex_strs", "nonfalse_results"):
            s1: set = getattr(self, set_attr)
            s2: set = getattr(other, set_attr)
            merged_set = s1 & s2
            if merged_set != s1:
                setattr(self, set_attr, merged_set)
                changed = True

        for name, token in list(self.compositions.items()):
            if other.compositions.get(name) != token:
                del self.compositions[name]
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
        self._decimal_iterators: set[tuple[str, Var]] = set()
        self._direct_dates: set[tuple[str, Var]] = set()
        self._direct_subs: set[tuple[str, Var]] = set()
        self._rebound_builtins: set[str] = set()
        self._private_helpers: set[str] = self._collect_call_facts()
        self._complete_points = self.pts.converged and not self.pts.external_fields_truncated
        self._bounded_patterns = (
            bounded_patterns(self.pts)
            if self._complete_points
            and self._rebound_builtins.isdisjoint({"string", "string.match", "string.sub"})
            else {}
        )
        refine = self._complete_points and branch_refinement
        self._guarded_reads = (
            guarded_pcall_reads(self.pts)
            if refine and "pcall" not in self._rebound_builtins
            else set()
        )
        self._unused = unused_local_functions(self.pts) if refine else set()
        self._current_dates = (
            current_date_calls(self.pts, self._private_helpers, self._rebound_builtins)
            if refine else set()
        )
        self._date_params = (
            date_params(self.pts, self._private_helpers, self._current_dates)
            if self._current_dates else {}
        )
        self._digit_conversions = (
            digit_conversions(
                self.pts, self._private_helpers, self._rebound_builtins, _parse_lua_pattern_captures
            )
            if refine else set()
        )
        self._repeated_matches = (
            repeated_matches(self.pts)
            if refine and self._rebound_builtins.isdisjoint({"string", "string.match", "string.gsub"})
            else {}
        )
        self._sort_matches = safe_sort_matches(self.pts, self._rebound_builtins) if refine else set()
        if refine and self._rebound_builtins.isdisjoint({"string", "string.match"}):
            self._guarded_reads.update(paired_fields(self.pts, _parse_lua_pattern_captures))
        self._field_contracts = FieldContracts(self.pts) if refine else None
        if self._field_contracts:
            self._guarded_reads.update(self._field_contracts.safe_reads)
        self._validator_guards = (
            validator_guards(self.pts, self._private_helpers, self._rebound_builtins)
            if refine else {}
        )
        self._rematch_sites = (
            rematch_sites(self.pts, _parse_lua_pattern_captures)
            if refine and self._rebound_builtins.isdisjoint({"string", "string.match"}) else set()
        )
        self._handle_returns: dict[str, set[int]] = {}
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
            if "_ENV" in fn.params:
                self._rebound_builtins.update(_MODELED_GLOBALS)
            for bb in fn.blocks:
                for inst_idx, inst in enumerate(bb.instructions):
                    # External fields do not participate in table points-to writes.
                    # A visible replacement (including through an alias) invalidates
                    # the standard library contract throughout this program.
                    if (
                        isinstance(inst, GetField) and isinstance(inst.base, Var)
                        and inst.base.is_global
                    ):
                        if inst.base.name == "os" and inst.field == "date":
                            self._direct_dates.add((qfid, inst.dst))
                        if inst.base.name == "string" and inst.field == "sub":
                            self._direct_subs.add((qfid, inst.dst))
                    if isinstance(inst, (SetField, SetIndex)):
                        if isinstance(inst.base, Var):
                            for obj in self.pts.points_to(qfid, inst.base):
                                if not isinstance(obj, ExternalObj) or obj.name not in _MODELED_LIBRARIES:
                                    continue
                                if isinstance(inst, SetIndex):
                                    self._rebound_builtins.add(obj.name)
                                elif obj.name == "os" and inst.field in {"date", "time"}:
                                    self._rebound_builtins.add("os")
                                else:
                                    # An unrelated library extension leaves standard methods intact.
                                    self._rebound_builtins.add(f"{obj.name}.{inst.field}")
                        if isinstance(inst.base, Var) and inst.base.name in {"_G", "_ENV"}:
                            if isinstance(inst, SetField):
                                self._rebound_builtins.add(inst.field)
                            else:
                                self._rebound_builtins.update(_MODELED_GLOBALS)
                        _mark_escaping(qfid, inst.value)
                    elif isinstance(inst, Assign):
                        if inst.dst.name == "_ENV":
                            self._rebound_builtins.update(_MODELED_GLOBALS)
                        # An alias of the global environment can replace any builtin.
                        if isinstance(inst.src, Var) and inst.src.name in {"_G", "_ENV"}:
                            self._rebound_builtins.update(_MODELED_GLOBALS)
                        if inst.dst.is_global:
                            self._rebound_builtins.add(inst.dst.name)
                            _mark_escaping(qfid, inst.src)
                    elif isinstance(inst, Call):
                        # Generic-for iterator temps have one compiler-generated
                        # definition. Only model nonempty decimal whole matches.
                        if (
                            inst.dsts and inst.dsts[0].name.startswith("%iter_fn")
                            and not self.pts.call_targets.get(CallSiteId(qfid, bb.id, inst_idx))
                            and inst.method_name == "gmatch" and len(inst.args) == 2
                            and isinstance(inst.args[1], Const) and inst.args[1].kind == "string"
                            and inst.args[1].value in ("%d", "%d+")
                        ):
                            self._decimal_iterators.add((qfid, inst.dsts[0]))
                        for dst in inst.dsts:
                            if dst.name == "_ENV":
                                self._rebound_builtins.update(_MODELED_GLOBALS)
                            if dst.is_global:
                                self._rebound_builtins.add(dst.name)
                        names = self.pts.external_calls.get(CallSiteId(qfid, bb.id, inst_idx), ())
                        for arg in inst.args:
                            if "rawset" in names and isinstance(arg, Var):
                                for obj in self.pts.points_to(qfid, arg):
                                    if isinstance(obj, ExternalObj) and obj.name in _MODELED_LIBRARIES:
                                        self._rebound_builtins.add(obj.name)
                            if isinstance(arg, Var) and arg.name in {"_G", "_ENV"}:
                                self._rebound_builtins.update(_MODELED_GLOBALS)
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

    def _summarize_handle_returns(self) -> None:
        """Propagate nullable io.open slots before analyzing init and its consumers."""
        returning = {
            fid for fid, fn in self.program.functions.items()
            if not fn.is_synthetic and any(
                isinstance(bb.terminator, Return) and bb.terminator.values for bb in fn.blocks
            )
        }
        callers: dict[str, set[str]] = {}
        for site, targets in self.pts.call_targets.items():
            if not self.program.functions[site.qfunc_id].is_synthetic:
                for target in targets:
                    callers.setdefault(target, set()).add(site.qfunc_id)
        # Each explicit slot can be added once. Revisit callers even in cycles.
        pending = {
            site.qfunc_id for site, names in self.pts.external_calls.items()
            if "io.open" in names and site.qfunc_id in callers
        }
        while pending:
            fid = pending.pop()
            before = len(self._handle_returns.get(fid, ()))
            self._analyze_function(fid, self.program.functions[fid], summarize_handles=True)
            if len(self._handle_returns.get(fid, ())) > before:
                pending.update(callers.get(fid, set()) & returning)

    def analyze(self) -> list[Diagnostic]:
        """Summarize initializers, then analyze potentially reachable user functions."""
        self._summarize_handle_returns()
        init_funcs = [
            (qfid, fn)
            for qfid, fn in self.program.functions.items()
            if not fn.is_synthetic and self._is_init_like(qfid, fn)
        ]
        other_funcs = [
            (qfid, fn)
            for qfid, fn in self.program.functions.items()
            if not fn.is_synthetic and qfid not in self._unused and not self._is_init_like(qfid, fn)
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

    @staticmethod
    def _forget_composition(state: _NilState, token: str) -> None:
        # A later guard on an old empty() result must not validate a new back().
        state.guarded_vars.discard(token)
        for mapping in (state.truthy_var_implies, state.falsy_var_implies):
            for facts in mapping.values():
                facts.discard(token)

    def _set_var(
        self,
        state: _NilState,
        name: str,
        val: NilVal,
        origin: str | None = None,
    ) -> None:
        if state.compositions:
            state.compositions.pop(name, None)
            token = "@composition:" + name
            if token in state.compositions.values():
                self._forget_composition(state, token)
                state.compositions = {k: v for k, v in state.compositions.items() if v != token}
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
        state.nullable_handles.discard(name)
        state.numeric_strs.discard(name)
        state.digit_lengths.pop(name, None)
        state.hex_strs.discard(name)
        state.nonfalse_results.discard(name)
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
        state.nullable_handles.discard(name)
        state.values[name] = NilVal.NON_NIL
        state.origins.pop(name, None)
        state.cond_facts.pop(name, None)
        state.falsy_vars.discard(name)
        if not name.startswith("%"):
            state.guarded_vars.add(name)
        # Successful string captures, positions and Rime segments cannot be false.
        if truthy or name in state.nonfalse_results:
            state.truthy_vars.add(name)
            for fk in state.truthy_field_implies.get(name, ()):
                state.field_vals[fk] = (NilVal.NON_NIL, None)
                state.guarded_fields.add(fk)
            for coupled in list(state.truthy_var_implies.get(name, ())):
                if state.values.get(coupled) in (NilVal.NIL, NilVal.MAYBE_NIL):
                    state.values[coupled] = NilVal.NON_NIL
                    state.nullable_handles.discard(coupled)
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
                state.nullable_handles.discard(coupled)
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

    def _digits(self, qfid: str, state: _NilState, op: Operand) -> int:
        if isinstance(op, Const) and op.kind == "string" and isinstance(op.value, str):
            return len(op.value) if op.value.isascii() and op.value.isdigit() else 0
        if isinstance(op, Var) and not (
            op.is_global or op.is_upvalue or op.name in self.program.functions[qfid].captured_vars
        ):
            return state.digit_lengths.get(op.name, 0)
        return 0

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
            digits = self._digits(qfid, state, inst.src)
            src_numeric = (
                (isinstance(inst.src, Var) and inst.src.name in state.numeric_strs)
                or (isinstance(inst.src, Const) and inst.src.kind == "number")
            )
            # Short-circuit lowering copies the surviving operand into a temp.
            # A truthy copy implies the source was non-nil until reassigned.
            if isinstance(inst.src, Var) and not (
                inst.src.is_temp or inst.src.is_global or inst.src.is_upvalue
            ):
                src_t_var.add(inst.src.name)
            composition = state.compositions.get(inst.src.name) if isinstance(inst.src, Var) else None
            hex_str = isinstance(inst.src, Var) and inst.src.name in state.hex_strs
            nonfalse = isinstance(inst.src, Var) and inst.src.name in state.nonfalse_results
            handle = isinstance(inst.src, Var) and inst.src.name in state.nullable_handles
            self._set_var(state, inst.dst.name, val, origin)
            if composition and composition != "@composition:" + inst.dst.name:
                state.compositions[inst.dst.name] = composition
            if hex_str and not (inst.dst.is_global or inst.dst.is_upvalue
                                  or inst.dst.name in self.program.functions[qfid].captured_vars):
                state.hex_strs.add(inst.dst.name)
            if nonfalse:
                state.nonfalse_results.add(inst.dst.name)
            if handle:
                state.nullable_handles.add(inst.dst.name)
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
            if digits:
                state.digit_lengths[inst.dst.name] = digits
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
                operand = inst.operand
                if not (
                    operand.is_global or operand.is_upvalue
                    or operand.name in self.program.functions[qfid].captured_vars
                ):
                    if operand.name in state.truthy_vars:
                        state.falsy_vars.add(inst.dst.name)
                    elif operand.name in state.falsy_vars:
                        state.truthy_vars.add(inst.dst.name)
                if operand.name in state.falsy_field_implies:
                    state.truthy_field_implies.setdefault(inst.dst.name, set()).update(
                        state.falsy_field_implies[operand.name]
                    )
                if operand.name in state.falsy_var_implies:
                    state.truthy_var_implies.setdefault(inst.dst.name, set()).update(
                        state.falsy_var_implies[operand.name]
                    )
                state.cond_facts[inst.dst.name] = _CondFact("not", operand.name)
                # `not x` being falsy means `x` was truthy (needed when `not x` is inside an `or` chain)
                if not operand.name.startswith("%"):
                    state.falsy_var_implies.setdefault(inst.dst.name, set()).add(operand.name)
                if operand.name in state.truthy_var_implies:
                    state.falsy_var_implies.setdefault(inst.dst.name, set()).update(
                        state.truthy_var_implies[operand.name]
                    )
                if operand.name in state.truthy_field_implies:
                    state.falsy_field_implies.setdefault(inst.dst.name, set()).update(
                        state.truthy_field_implies[operand.name]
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
                # Equality with a non-nil constant also proves that a capture
                # and every sibling from the same successful match exists.
                operand, literal = inst.left, inst.right
                if isinstance(operand, Const):
                    operand, literal = literal, operand
                if (isinstance(literal, Const) and literal.kind != "nil"
                        and isinstance(operand, Var) and operand.name in state.nonfalse_results):
                    facts = state.truthy_var_implies if inst.op == "==" else state.falsy_var_implies
                    facts.setdefault(inst.dst.name, set()).update(
                        {operand.name, *state.truthy_var_implies.get(operand.name, ())}
                    )
                subject = None
                if _is_nil_const(inst.right):
                    subject = inst.left
                elif _is_nil_const(inst.left):
                    subject = inst.right
                if isinstance(subject, Var):
                    state.cond_facts[inst.dst.name] = _CondFact(fact_kind, subject.name)
                    # Saved comparisons retain only non-nil implications. Lua false
                    # also satisfies ~= nil, so do not infer general truthiness.
                    if fact_kind == "eq_nil":
                        variables, fields = state.falsy_var_implies, state.falsy_field_implies
                    else:
                        variables, fields = state.truthy_var_implies, state.truthy_field_implies
                    if not (
                        subject.is_temp or subject.is_global or subject.is_upvalue
                        or subject.name in self.program.functions[qfid].captured_vars
                    ):
                        variables.setdefault(inst.dst.name, set()).add(subject.name)
                    alias = state.exact_field_alias.get(subject.name)
                    if alias is not None:
                        fields.setdefault(inst.dst.name, set()).add(alias)
                    if subject.name in state.nonfalse_results:
                        variables.setdefault(inst.dst.name, set()).update(
                            state.truthy_var_implies.get(subject.name, ())
                        )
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
            # The caller's guard applies to this read only. Later reads could
            # follow mutations, including side effects of a method call.
            if (qfid, bb_id, inst_idx) in self._guarded_reads:
                res_val, res_origin = NilVal.NON_NIL, None
            elif res_val is NilVal.BOTTOM:
                res_val = NilVal.NON_NIL
            base_implies = (
                set(state.truthy_field_implies[inst.base.name])
                if isinstance(inst.base, Var) and inst.base.name in state.truthy_field_implies
                else set()
            )
            self._set_var(state, inst.dst.name, res_val, res_origin)
            self._attach_active_guards(state, inst.dst.name)
            if inst.field == "composition" and isinstance(inst.base, Var) and self.pts.converged:
                state.compositions[inst.dst.name] = "@composition:" + inst.base.name
            if len(table_objs) == 1:
                fk = (table_objs[0].site_id, inst.field)
                state.exact_field_alias[inst.dst.name] = fk
                base_implies.add(fk)
            if base_implies:
                state.truthy_field_implies.setdefault(inst.dst.name, set()).update(base_implies)
            return

        if state.compositions and isinstance(inst, (SetField, SetIndex)):
            for token in set(state.compositions.values()):
                self._forget_composition(state, token)
            if isinstance(inst, SetIndex) or inst.field == "composition":
                state.compositions.clear()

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
            # Rime Composition is stable between read-only empty/back calls.
            # Treat all other calls as potential mutations (including aliases).
            token = None
            if state.compositions:
                if (
                    inst.is_method and inst.method_name in ("empty", "back")
                    and isinstance(inst.receiver, Var) and len(inst.args) == 1
                    and not self.pts.call_targets.get(site)
                ):
                    token = state.compositions.get(inst.receiver.name)
                if token is None:
                    for key in set(state.compositions.values()):
                        self._forget_composition(state, key)
                    state.compositions.clear()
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
            is_guaranteed_tonumber = site in self._digit_conversions
            # Explicit bases use integer-only syntax, unlike ordinary tonumber.
            if (
                exts == {"tonumber"} and not self.pts.call_targets.get(site)
                and "tonumber" not in self._rebound_builtins
                and isinstance(inst.callee, Var) and inst.callee.is_global
                and inst.callee.name == "tonumber" and len(inst.args) in (1, 2)
            ):
                arg0 = inst.args[0]
                is_guaranteed_tonumber |= (isinstance(arg0, Const) and arg0.kind == "number") or (
                    isinstance(arg0, Var)
                    and state.values.get(arg0.name, NilVal.NON_NIL) is NilVal.NON_NIL
                    and arg0.name in state.numeric_strs
                )

                if len(inst.args) == 2:
                    base = inst.args[1]
                    is_guaranteed_tonumber = (
                        isinstance(base, Const) and base.kind == "number" and base.value == 16
                        and isinstance(arg0, Var) and arg0.name in state.hex_strs
                        and state.values.get(arg0.name) is NilVal.NON_NIL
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
            # Even with a dynamic pattern, find returns both indices or neither.
            coupled_count = 2 if is_find_call else 1
            numeric_dst_indices: set[int] = set()
            digit_slots: dict[int, int] = {}
            if (
                isinstance(inst.callee, Var) and (qfid, inst.callee) in self._decimal_iterators
                and self.pts.converged and self._rebound_builtins.isdisjoint({"string", "string.gmatch"})
                and not self.pts.call_targets.get(site)
            ):
                numeric_dst_indices.add(0)
            # On normal return the standard os.date emits decimal digits
            # for these directives. Only its first return value has this fact.
            if (
                exts == {"os.date"} and self._complete_points and not self.pts.call_targets.get(site)
                and "os" not in self._rebound_builtins
                and isinstance(inst.callee, Var) and (qfid, inst.callee) in self._direct_dates
                and 1 <= len(inst.args) <= 2 and isinstance(inst.args[0], Const)
                and inst.args[0].kind == "string" and isinstance(inst.args[0].value, str)
            ):
                width = date_digits(inst.args[0].value, current=len(inst.args) == 1 or site in self._current_dates)
                if width:
                    digit_slots[0] = width
                    numeric_dst_indices.add(0)
            if (
                inst.args and (
                    (exts == {"*:sub"} and inst.is_method)
                    or (exts == {"string.sub"} and (qfid, inst.callee) in self._direct_subs)
                )
                and self._complete_points and not self.pts.call_targets.get(site)
                and self._rebound_builtins.isdisjoint({"string", "string.sub"})
                and self._eval_operand(state, inst.args[0])[0] is NilVal.NON_NIL
            ):
                width = slice_digits(self._digits(qfid, state, inst.args[0]), inst.args)
                if width:
                    digit_slots[0] = width
                    numeric_dst_indices.add(0)
            hex_slots: set[int] = set()
            always_matches = site in self._sort_matches
            if (is_match_call or is_find_call) and len(inst.args) >= 2:
                pat_arg = inst.args[1]
                literal = isinstance(pat_arg, Const) and pat_arg.kind == "string"
                pattern = pat_arg.value if literal else self._bounded_patterns.get(site)
                if isinstance(pattern, str):
                    coupled_count, numeric_dst_indices = _pattern_capture_info(
                        pattern, is_find=is_find_call
                    )
                    if (
                        is_match_call and self._complete_points and not self.pts.call_targets.get(site)
                        and self._rebound_builtins.isdisjoint({"string", "string.match"})
                    ):
                        if literal and len(inst.args) == 2:
                            # A Lua non-greedy dot capture can also match the empty string.
                            always_matches |= pattern in {"^%s*(.-)%s*$", "^(.*)$"}
                            if exts == {"string.match"}:
                                always_matches |= matches_empty_prefix(pattern)
                        bodies = _parse_lua_pattern_captures(pattern)
                        if bodies == [] and literal:
                            bodies = [pattern.removeprefix("^").removesuffix("$")]
                        for i, body in enumerate(bodies or ()):
                            if body in {"%x+", "%x"}:
                                hex_slots.add(i)
                            elif width := pattern_digits(body):
                                digit_slots[i] = width

            prior_match = self._repeated_matches.get(site)
            if prior_match and state.values.get(prior_match) is NilVal.NON_NIL:
                always_matches = True
            if site in self._rematch_sites and self._eval_operand(state, inst.args[0])[0] is NilVal.NON_NIL:
                always_matches = True
            # Check if this call is a nullable API
            nullable_api = self._is_nullable_api(site, inst)
            if always_matches or (nullable_api == "tonumber" and is_guaranteed_tonumber):
                nullable_api = None

            if self._field_contracts and site in self._field_contracts.safe_calls:
                nullable_api = None
            if token and inst.method_name == "back" and token in state.guarded_vars:
                nullable_api = None

            nullable_slots = {
                slot for callee in self.pts.call_targets.get(site, ())
                for slot in self._handle_returns.get(callee, ())
            }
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
                        state.nonfalse_results.add(dst.name)
                elif (
                    idx == 0 and isinstance(inst.callee, Var) and inst.callee.is_temp
                    and inst.callee.name.startswith("%iter_fn")
                ):
                    # Generic-for terminates on a nil first result. Both the loop
                    # body and the zero-iteration/exit edge must be reachable.
                    self._set_var(state, dst.name, NilVal.MAYBE_NIL)
                elif idx in nullable_slots:
                    self._set_var(
                        state, dst.name, NilVal.MAYBE_NIL,
                        origin=f"io.open() via return #{idx + 1} of {inst.callee.pretty()}",
                    )
                else:
                    self._set_var(state, dst.name, NilVal.NON_NIL)
                self._attach_active_guards(state, dst.name)
                if idx in nullable_slots or (idx == 0 and nullable_api == "io.open"):
                    state.nullable_handles.add(dst.name)
                if dst.is_global or dst.is_upvalue or dst.name in self.program.functions[qfid].captured_vars:
                    continue
                if idx in hex_slots:
                    state.hex_strs.add(dst.name)
                if idx in digit_slots:
                    state.digit_lengths[dst.name] = digit_slots[idx]
                if idx in numeric_dst_indices:
                    state.numeric_strs.add(dst.name)

            if token and inst.dsts and token in state.compositions.values():
                result = inst.dsts[0].name
                if inst.method_name == "empty":
                    state.falsy_var_implies.setdefault(result, set()).add(token)
                else:
                    state.truthy_var_implies.setdefault(result, set()).add(token)
                    state.nonfalse_results.add(result)

            if inst.dsts and site in self._validator_guards:
                state.truthy_var_implies.setdefault(inst.dsts[0].name, set()).update(
                    self._validator_guards[site]
                )
            if self._field_contracts and site in self._field_contracts.menu_calls and inst.dsts:
                token = "@composition:" + inst.receiver.name
                state.compositions[token] = token
                state.truthy_var_implies.setdefault(inst.dsts[0].name, set()).add(token)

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
        captured: set[str],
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

            # A local or short-circuit temp may already have a known truth value.
            # Propagating their impossible edge poisons later loop joins.
            stable = not (cond.is_global or cond.is_upvalue or cond.name in captured)
            if stable and cond.name in state.truthy_vars:
                f_state = None
            elif stable and cond.name in state.falsy_vars:
                t_state = None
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
        summarize_handles: bool = False,
        call_arg_records: dict[str, dict[CallSiteId, set[str]]] | None = None,
    ) -> list[Diagnostic]:
        if not fn.blocks:
            return []

        entry_state = _NilState(
            values={p: NilVal.NON_NIL for p in fn.params},
            origins={},
            cond_facts={},
            digit_lengths={name: 1 for name in self._date_params.get(qfid, ())},
            numeric_strs=set(self._entry_numeric_params.get(qfid, ())),
        )
        in_states: dict[int, _NilState] = {fn.entry_id: entry_state}
        worklist: deque[int] = deque([fn.entry_id])
        in_queue: set[int] = {fn.entry_id}

        impossible = infeasible_length_edges(fn) if self.branch_refinement else set()
        loop_guards = nonempty_loop_guards(fn) if self.branch_refinement else {}
        if self.branch_refinement and self._complete_points and "type" not in self._rebound_builtins:
            impossible.update(infeasible_sign_edges(fn))
        forced = forced_break_headers(fn) if self.branch_refinement else set()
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
                    t_state, f_state = self._refine_branch(term, state, fn.captured_vars)
                else:
                    t_state, f_state = state.copy(), state.copy()
                if t_state is not None and bb_id in loop_guards:
                    self._refine_var_non_nil(t_state, loop_guards[bb_id], truthy=True)
                if bb_id in forced:
                    f_state = None
                outgoing = [(term.true_target, t_state), (term.false_target, f_state)]
            else:
                outgoing = [(succ, state) for succ in bb.successors()]

            for succ_id, out_state in outgoing:
                if out_state is None or (bb_id, succ_id) in impossible:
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
            if summarize_handles and isinstance(bb.terminator, Return):
                for slot, value in enumerate(bb.terminator.values):
                    if isinstance(value, Var) and value.name in state.nullable_handles:
                        self._handle_returns.setdefault(qfid, set()).add(slot)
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
            # An exported table can be configured by its consumer before the
            # first callback, including functions that may also be init targets.
            exported = {
                obj.site_id
                for bb in fn.blocks if fn.name == "<top>" and isinstance(bb.terminator, Return)
                for value in bb.terminator.values[:1] if isinstance(value, Var)
                for obj in self.pts.points_to(qfid, value) if isinstance(obj, TableObj)
            }
            for fk, (fv, fo) in exit_field_summary.items():
                if fk[0] in exported and fv is NilVal.NIL:
                    fv = NilVal.MAYBE_NIL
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

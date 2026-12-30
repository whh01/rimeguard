"""Demand-driven Z3 SMT path refiner using sound over-approximate encoding.

Soundness discipline:
- Model Lua value tags (nil/bool/number/string/other), booleans, nilness, exact finite
  numeric/string comparisons, and copies in Z3.
- Preserve reachability for Lua metamethod-capable operations (`__lt`, `__le`, `__add`, `__len`,
  `__concat`, `__eq`), string-to-number coercions, integer overflow boundaries, and non-finite
  numbers by leaving unmodeled cases unconstrained.
- Separate local and captured/upvalue bindings. Model globals as implicit _ENV table accesses
  that can invoke __index / __newindex, even when consecutive accesses use the same name.
- Havoc mutable shared vars (globals, upvalues, closure-captured locals) across calls.
- Continue exploring loop back-edges past a target block inside a loop so later iterations are
  not missed; mark `truncated=True` whenever loop bounds or path budgets cut off reachable paths.
- Never prune (`PRUNED_UNSAT`) when control flow was degraded (e.g., `goto`/`label`), or when
  path enumeration was truncated, or when Z3 returns `unknown`.
"""

from __future__ import annotations

import json
import math
from collections import deque
from copy import copy
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import z3

from rimeguard.analysis.models import Category, Diagnostic
from rimeguard.analysis.points_to import Program
from rimeguard.frontend.ir import (
    Assign,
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
)

# Lua runtime type tags modeled in Z3
KIND_NIL = 0
KIND_BOOL = 1
KIND_NUM = 2
KIND_STR = 3
KIND_OTHER = 4

# Safe integer magnitude bound well within Lua 64-bit signed integer range (avoids wraparound unsoundness)
SAFE_ARITH_BOUND = 2**30

EnvKey = tuple[str, str]
_Path = list[tuple[int, bool | None]]


@dataclass
class _SymSlot:
    """Symbolic representation of a Lua value at one SSA version."""

    kind: z3.ArithRef
    is_nil: z3.BoolRef
    is_truthy: z3.BoolRef
    num: z3.ArithRef
    str_val: z3.SeqRef
    has_num: bool = False
    has_str: bool = False
    exact_num: bool = True  # False for non-finite floats (inf/nan) or unmodeled numeric ops
    is_exact_int: bool = False  # True ONLY for known exact integer values (safe for Z3 arithmetic)


@dataclass
class SMTStats:
    """Summary counters for Z3 path refinement (useful for ablation studies)."""

    checked: int = 0
    pruned_unsat: int = 0
    verified_sat: int = 0
    unknown: int = 0


@dataclass
class RefinementResult:
    """Partitioned diagnostics after SMT path refinement."""

    kept: list[Diagnostic] = field(default_factory=list)
    pruned: list[Diagnostic] = field(default_factory=list)
    stats: SMTStats = field(default_factory=SMTStats)


def _blocks_reaching_target(fn: IRFunction, target_bb: int) -> dict[int, int]:
    """Return shortest block-distance to `target_bb` for all blocks that can graph-reach it."""
    preds = fn.predecessors()
    dist: dict[int, int] = {target_bb: 0}
    q: deque[int] = deque([target_bb])
    while q:
        cur = q.popleft()
        next_d = dist[cur] + 1
        for p in preds.get(cur, ()):
            if p not in dist:
                dist[p] = next_d
                q.append(p)
    return dist


def _enumerate_bounded_paths(
    fn: IRFunction,
    target_bb: int,
    *,
    loop_bound: int = 2,
    max_paths: int = 32,
    max_steps: int = 4096,
) -> tuple[list[list[tuple[int, bool | None]]], bool]:
    """Enumerate CFG paths from `fn.entry_id` to `target_bb`.

    If `target_bb` lies inside a loop, exploration continues past `target_bb` so subsequent
    loop iterations re-entering `target_bb` are also checked (or flagged `truncated=True`
    when `loop_bound`, `max_paths`, or `max_steps` cuts off reachable exploration).
    """
    dist_to_target = _blocks_reaching_target(fn, target_bb)
    if fn.entry_id not in dist_to_target:
        return [], False

    paths: list[list[tuple[int, bool | None]]] = []
    truncated = False
    steps = 0

    stack: list[tuple[int, dict[int, int], list[tuple[int, bool | None]]]] = [
        (fn.entry_id, {fn.entry_id: 1}, [])
    ]

    while stack:
        if len(paths) >= max_paths or steps >= max_steps:
            truncated = True
            break
        steps += 1
        cur, visits, acc = stack.pop()
        if cur == target_bb:
            paths.append([*acc, (cur, None)])
            if len(paths) >= max_paths:
                # If ANY other unexplored paths remain on the stack or target_bb can re-enter itself,
                # we have not exhaustively checked all reachable paths -> MUST mark truncated.
                if stack or any(s in dist_to_target for s in fn.successors(cur)):
                    truncated = True
                break

        bb = fn.blocks[cur]
        term = bb.terminator
        if isinstance(term, Branch):
            next_edges = [
                (term.false_target, False),
                (term.true_target, True),
            ]
        else:
            next_edges = [(s, None) for s in bb.successors()]

        # Push farther successors first so DFS explores shortest paths to target_bb first.
        valid_edges = [
            (nxt, taken) for nxt, taken in next_edges if nxt in dist_to_target
        ]
        valid_edges.sort(key=lambda edge: dist_to_target[edge[0]], reverse=True)

        for nxt, taken in valid_edges:
            nxt_count = visits.get(nxt, 0)
            if nxt_count >= loop_bound:
                truncated = True
                continue
            new_visits = dict(visits)
            new_visits[nxt] = nxt_count + 1
            stack.append((nxt, new_visits, [*acc, (cur, taken)]))

    return paths, truncated


def _var_env_key(var: Var) -> EnvKey:
    """Disambiguate local, global, and captured/upvalue bindings with the same lexical name."""
    if var.is_global:
        return ("global", var.name)
    if var.is_upvalue:
        owner = var.owner_func or "<module>"
        return ("upvalue", f"{owner}::{var.name}")
    return ("local", var.name)


class _PathEncoder:
    """Encodes a single CFG path into over-approximate Z3 SSA constraints."""

    def __init__(self, solver: z3.Solver, fn: IRFunction) -> None:
        self.solver = solver
        self.fn = fn
        self._ver = 0
        self.env: dict[EnvKey, _SymSlot | None] = {}
        self.initial_inputs: dict[str, _SymSlot] = {}
        # Variables that may be mutated by side effects of any function call
        self.mutable_shared_vars: set[EnvKey] = {("local", name) for name in fn.captured_vars}

    def fork(self) -> _PathEncoder:
        """Fork SSA bindings at a branch. The caller scopes Z3 assertions with push/pop."""
        child = copy(self)
        child.env = self.env.copy()
        child.initial_inputs = self.initial_inputs.copy()
        child.mutable_shared_vars = self.mutable_shared_vars.copy()
        return child

    def _fresh_slot(self, tag: str, *, exact_num: bool = True) -> _SymSlot:
        self._ver += 1
        prefix = f"{tag}_{self._ver}"
        kind = z3.Int(f"{prefix}_kind")
        is_nil = z3.Bool(f"{prefix}_nil")
        is_truthy = z3.Bool(f"{prefix}_truthy")
        num = z3.Real(f"{prefix}_num")
        str_val = z3.String(f"{prefix}_str")

        # Lua 5.4 truthiness & type tag axioms
        self.solver.add(kind >= KIND_NIL, kind <= KIND_OTHER)
        self.solver.add(is_nil == (kind == KIND_NIL))
        self.solver.add(z3.Implies(kind == KIND_NIL, z3.Not(is_truthy)))
        self.solver.add(z3.Implies(kind >= KIND_NUM, is_truthy))

        return _SymSlot(
            kind=kind,
            is_nil=is_nil,
            is_truthy=is_truthy,
            num=num,
            str_val=str_val,
            exact_num=exact_num,
        )

    def _track_var_mutability(self, var: Var) -> EnvKey:
        key = _var_env_key(var)
        if var.is_global or var.is_upvalue:
            self.mutable_shared_vars.add(key)
        return key

    def get_var(self, var: Var) -> _SymSlot:
        if var.is_global:
            # _ENV[name] can return a different value each time. A local copy still
            # retains the slot from that particular read.
            self._havoc_shared_vars()
            slot = self._fresh_slot(var.name)
            self.initial_inputs.setdefault(f"global:{var.name}", slot)
            return slot
        key = self._track_var_mutability(var)
        slot = self.env.get(key)
        if slot is None and key in self.env:
            # Havoc is lazy: repeated writes before a read need no solver symbols.
            slot = self._fresh_slot(f"{key[1]}_havoc", exact_num=False)
            self.env[key] = slot
        elif slot is None:
            slot = self._fresh_slot(var.name)
            self.env[key] = slot
            if not var.name.startswith("%"):
                display = var.name if key[0] == "local" else f"{key[0]}:{var.name}"
                self.initial_inputs.setdefault(display, slot)
        return slot

    def _encode_numeric_const(self, value: float, slot: _SymSlot) -> None:
        self.solver.add(slot.kind == KIND_NUM, slot.is_truthy)
        if isinstance(value, int) and not isinstance(value, bool):
            self.solver.add(slot.num == z3.RealVal(value))
            slot.has_num = True
            slot.exact_num = True
            slot.is_exact_int = True
            return
        if isinstance(value, float) and math.isfinite(value):
            frac = Fraction(value)
            self.solver.add(slot.num == z3.RealVal(frac))
            slot.has_num = True
            slot.exact_num = True
            slot.is_exact_int = False
            return
        # Non-finite float (`inf`, `-inf`, `nan`, e.g., `1e999`, `0x1p1024`): leave `num` unconstrained
        slot.exact_num = False
        slot.is_exact_int = False

    def _havoc_shared_vars(self) -> None:
        """Invalidate constraints on all globals, upvalues, and closure-captured locals."""
        for shared_key in list(self.mutable_shared_vars):
            if shared_key in self.env:
                self.env[shared_key] = None

    def eval_operand(self, op: Operand) -> _SymSlot:
        if isinstance(op, Var):
            return self.get_var(op)
        if isinstance(op, Const):
            slot = self._fresh_slot("const")
            if op.kind == "nil":
                self.solver.add(slot.kind == KIND_NIL, z3.Not(slot.is_truthy))
            elif op.kind == "bool":
                self.solver.add(slot.kind == KIND_BOOL, slot.is_truthy == bool(op.value))
            elif op.kind == "number" and isinstance(op.value, (int, float)):
                self._encode_numeric_const(op.value, slot)
            elif op.kind == "string":
                self.solver.add(slot.kind == KIND_STR, slot.is_truthy)
                raw_bytes = op.raw_bytes
                if raw_bytes is None:
                    raw_bytes = str(op.value).encode("utf-8", errors="surrogatepass")
                # StringVal interprets some backslash escapes. Hex preserves exact Lua byte equality.
                self.solver.add(slot.str_val == z3.StringVal(raw_bytes.hex()))
                slot.has_str = True
            return slot
        if isinstance(op, FuncRef):
            slot = self._fresh_slot("fn")
            self.solver.add(slot.kind == KIND_OTHER, slot.is_truthy)
            return slot
        return self._fresh_slot("opaque", exact_num=False)

    def encode_instruction(self, inst: Instruction) -> None:
        if isinstance(inst, NewTable):
            key = self._track_var_mutability(inst.dst)
            slot = self._fresh_slot(inst.dst.name)
            self.solver.add(slot.kind == KIND_OTHER, slot.is_truthy)
            self.env[key] = slot
            return

        if isinstance(inst, Assign):
            src_slot = self.eval_operand(inst.src)
            if inst.dst.is_global:
                # __newindex can ignore the write or mutate shared bindings.
                self._havoc_shared_vars()
            else:
                self.env[self._track_var_mutability(inst.dst)] = src_slot
            return

        if isinstance(inst, UnaryOp):
            key = self._track_var_mutability(inst.dst)
            op_slot = self.eval_operand(inst.operand)
            dst_slot = self._fresh_slot(inst.dst.name)
            if inst.op == "not":
                self.solver.add(
                    dst_slot.kind == KIND_BOOL,
                    dst_slot.is_truthy == z3.Not(op_slot.is_truthy),
                )
            elif inst.op == "-" and op_slot.is_exact_int:
                # Only constrain negation on exact safe integers (avoids IEEE 754 / __unm / minint)
                safe = z3.And(
                    op_slot.kind == KIND_NUM,
                    op_slot.num >= -SAFE_ARITH_BOUND,
                    op_slot.num <= SAFE_ARITH_BOUND,
                )
                self.solver.add(
                    z3.Implies(
                        safe,
                        z3.And(
                            dst_slot.kind == KIND_NUM,
                            dst_slot.is_truthy,
                            dst_slot.num == -op_slot.num,
                        ),
                    )
                )
                dst_slot.has_num = True
                dst_slot.is_exact_int = True
            else:
                # Non-int `-`, `#` (`__len`), `~` (`__bnot`) may invoke metamethods with side effects
                if not isinstance(inst.operand, Const):
                    self._havoc_shared_vars()
                dst_slot.exact_num = False
            self.env[key] = dst_slot
            return

        if isinstance(inst, BinaryOp):
            key = self._track_var_mutability(inst.dst)
            l_slot = self.eval_operand(inst.left)
            r_slot = self.eval_operand(inst.right)
            dst_slot = self._fresh_slot(inst.dst.name)

            if inst.op in ("==", "~="):
                # `__eq` metamethod can fire only when neither side is a primitive constant
                if not isinstance(inst.left, Const) and not isinstance(inst.right, Const):
                    self._havoc_shared_vars()
                eq_expr = self._encode_equality(l_slot, r_slot)
                cond = eq_expr if inst.op == "==" else z3.Not(eq_expr)
                self.solver.add(dst_slot.kind == KIND_BOOL, dst_slot.is_truthy == cond)
            elif inst.op in ("<", "<=", ">", ">="):
                if not (isinstance(inst.left, Const) and isinstance(inst.right, Const)):
                    self._havoc_shared_vars()
                # Sound wrt Lua metamethods (`__lt`, `__le`) and string comparisons
                self.solver.add(dst_slot.kind == KIND_BOOL)
                if l_slot.exact_num and r_slot.exact_num:
                    op_map = {
                        "<": l_slot.num < r_slot.num,
                        "<=": l_slot.num <= r_slot.num,
                        ">": l_slot.num > r_slot.num,
                        ">=": l_slot.num >= r_slot.num,
                    }
                    l_slot.has_num = True
                    r_slot.has_num = True
                    self.solver.add(
                        z3.Implies(
                            z3.And(l_slot.kind == KIND_NUM, r_slot.kind == KIND_NUM),
                            dst_slot.is_truthy == op_map[inst.op],
                        )
                    )
            elif inst.op in ("+", "-", "*") and l_slot.is_exact_int and r_slot.is_exact_int:
                # Only constrain arithmetic when BOTH operands are known exact safe integers.
                # Floating-point ops (e.g. `0.1 + 0.2 ~= 0.3`), string coercions, and metamethods
                # are intentionally left unconstrained to preserve soundness.
                safe = z3.And(
                    l_slot.kind == KIND_NUM,
                    r_slot.kind == KIND_NUM,
                    l_slot.num >= -SAFE_ARITH_BOUND,
                    l_slot.num <= SAFE_ARITH_BOUND,
                    r_slot.num >= -SAFE_ARITH_BOUND,
                    r_slot.num <= SAFE_ARITH_BOUND,
                )
                arith_expr = (
                    l_slot.num + r_slot.num
                    if inst.op == "+"
                    else (l_slot.num - r_slot.num if inst.op == "-" else l_slot.num * r_slot.num)
                )
                self.solver.add(
                    z3.Implies(
                        safe,
                        z3.And(
                            dst_slot.kind == KIND_NUM,
                            dst_slot.is_truthy,
                            dst_slot.num == arith_expr,
                        ),
                    )
                )
                l_slot.has_num = True
                r_slot.has_num = True
                dst_slot.has_num = True
                dst_slot.is_exact_int = True
            else:
                # Over-approximate float math, `..` (`__concat`), `/`, `%`, `^`, etc.
                if not (isinstance(inst.left, Const) and isinstance(inst.right, Const)):
                    self._havoc_shared_vars()
                dst_slot.exact_num = False
            self.env[key] = dst_slot
            return

        if isinstance(inst, (GetField, GetIndex)):
            # Table field/index reads may trigger `__index` metamethods with arbitrary side effects
            self._havoc_shared_vars()
            key = self._track_var_mutability(inst.dst)
            self.env[key] = self._fresh_slot(inst.dst.name, exact_num=False)
            return

        if isinstance(inst, (SetField, SetIndex)):
            # Table field/index writes may trigger `__newindex` metamethods with arbitrary side effects
            self._havoc_shared_vars()
            return

        if isinstance(inst, Call):
            for d in inst.dsts:
                dkey = self._track_var_mutability(d)
                self.env[dkey] = self._fresh_slot(d.name, exact_num=False)
            self._havoc_shared_vars()
            return

    def _encode_equality(self, l_slot: _SymSlot, r_slot: _SymSlot) -> z3.BoolRef:
        """Sound over-approximate Lua 5.4 `==` encoding respecting value types."""
        self._ver += 1
        eq = z3.Bool(f"eq_{self._ver}")

        self.solver.add(z3.Implies(l_slot.kind != r_slot.kind, z3.Not(eq)))
        self.solver.add(z3.Implies(z3.And(l_slot.kind == KIND_NIL, r_slot.kind == KIND_NIL), eq))
        self.solver.add(
            z3.Implies(
                z3.And(l_slot.kind == KIND_BOOL, r_slot.kind == KIND_BOOL),
                eq == (l_slot.is_truthy == r_slot.is_truthy),
            )
        )
        if l_slot.exact_num and r_slot.exact_num:
            if l_slot.has_num or r_slot.has_num:
                l_slot.has_num = True
                r_slot.has_num = True
            self.solver.add(
                z3.Implies(
                    z3.And(l_slot.kind == KIND_NUM, r_slot.kind == KIND_NUM),
                    eq == (l_slot.num == r_slot.num),
                )
            )
        if l_slot.has_str or r_slot.has_str:
            l_slot.has_str = True
            r_slot.has_str = True
        self.solver.add(
            z3.Implies(
                z3.And(l_slot.kind == KIND_STR, r_slot.kind == KIND_STR),
                eq == (l_slot.str_val == r_slot.str_val),
            )
        )
        return eq

    def extract_witness(self, model: z3.ModelRef) -> dict[str, Any]:
        """Extract a compact human-readable candidate witness from a Z3 SAT model."""
        witness: dict[str, Any] = {}
        for name, slot in self.initial_inputs.items():
            kind_val = model.eval(slot.kind, model_completion=False)
            kind_int = kind_val.as_long() if z3.is_int_value(kind_val) else None

            if kind_int == KIND_NIL or z3.is_true(model.eval(slot.is_nil, model_completion=False)):
                witness[name] = "nil"
                continue
            if kind_int == KIND_NUM or (kind_int is None and slot.has_num):
                n_val = model.eval(slot.num, model_completion=False)
                if n_val is not None and str(n_val) != str(slot.num):
                    witness[name] = str(n_val)
                    continue
            if kind_int == KIND_STR or (kind_int is None and slot.has_str):
                s_val = model.eval(slot.str_val, model_completion=False)
                if s_val.is_string_value():
                    try:
                        raw_bytes = bytes.fromhex(s_val.as_string())
                    except ValueError:
                        pass
                    else:
                        value = raw_bytes.decode("utf-8", errors="backslashreplace")
                        witness[name] = json.dumps(value, ensure_ascii=False)
                        continue
            t_val = model.eval(slot.is_truthy, model_completion=False)
            if z3.is_true(t_val):
                witness[name] = "true" if kind_int == KIND_BOOL else "<truthy>"
            elif z3.is_false(t_val):
                witness[name] = "false" if kind_int == KIND_BOOL else "false/nil"
        return witness


def _target_nil_operand(inst: Instruction) -> Operand | None:
    """Return the operand whose nilness triggers a NIL diagnostic on `inst`."""
    if isinstance(inst, (GetField, GetIndex)):
        return inst.base
    if isinstance(inst, Call):
        return inst.receiver if (inst.is_method and inst.receiver is not None) else inst.callee
    if isinstance(inst, UnaryOp):
        return inst.operand
    if isinstance(inst, BinaryOp):
        return None
    return None


class SMTPathRefiner:
    """Demand-driven Z3 path feasibility checker for RimeGuard diagnostics."""

    def __init__(
        self,
        program: Program,
        *,
        loop_bound: int = 2,
        max_paths: int = 32,
        timeout_ms: int = 400,
    ) -> None:
        self.program = program
        self.loop_bound = loop_bound
        self.max_paths = max_paths
        self.timeout_ms = timeout_ms

    def refine(self, diagnostics: list[Diagnostic]) -> RefinementResult:
        """Check feasibility of each diagnostic; prune UNSAT false positives and attach witnesses."""
        result = RefinementResult()

        groups: dict[tuple[str, int], list[Diagnostic]] = {}
        for diag in diagnostics:
            diag.smt_status = "UNKNOWN"
            diag.witness = None
            fn = self.program.functions.get(diag.qfunc_id)
            if fn is None or not 0 <= diag.block_id < len(fn.blocks):
                continue
            groups.setdefault((diag.qfunc_id, diag.block_id), []).append(diag)
            result.stats.checked += 1

        for (qfid, block_id), group in groups.items():
            self._check_block(self.program.functions[qfid], block_id, group)

        # Preserve report order even when diagnostics from several analyses interleave.
        for diag in diagnostics:
            if diag.smt_status == "PRUNED_UNSAT":
                result.pruned.append(diag)
                result.stats.pruned_unsat += 1
            elif diag.smt_status == "VERIFIED_SAT_MODEL":
                result.kept.append(diag)
                result.stats.verified_sat += 1
            else:
                result.kept.append(diag)
                result.stats.unknown += 1

        return result

    def _check_block(self, fn: IRFunction, block_id: int, group: list[Diagnostic]) -> None:
        paths, truncated = _enumerate_bounded_paths(
            fn, block_id, loop_bound=self.loop_bound, max_paths=self.max_paths
        )
        if not truncated and not fn.has_degraded_control_flow:
            # Provisional until every enumerated path has been checked.
            for diag in group:
                diag.smt_status = "PRUNED_UNSAT"
        if not paths:
            return

        solver = z3.Solver()
        solver.set("timeout", self.timeout_ms)
        pending = sorted(group, key=lambda d: d.inst_idx)
        # Iterative DFS over the prefix tree. A None frame restores the parent solver.
        # Partition by full edge, including direction and the terminal (target, None).
        stack: list[tuple[_PathEncoder, int, list[_Path]] | None] = [
            (_PathEncoder(solver, fn), 0, paths)
        ]
        while stack and pending:
            frame = stack.pop()
            if frame is None:
                solver.pop()
                continue
            parent, depth, subset = frame
            solver.push()
            stack.append(None)
            enc = parent.fork()
            while True:
                edges: dict[tuple[int, bool | None, bool], list[_Path]] = {}
                for path in subset:
                    # A loop visit can be a stop on one path and a jump on another.
                    edge = (*path[depth], depth == len(path) - 1)
                    edges.setdefault(edge, []).append(path)
                if len(edges) > 1:
                    # A contradictory prefix rules out every suffix. Unknown proves nothing.
                    if depth and solver.check() == z3.unsat:
                        break
                    for children in reversed(edges.values()):
                        stack.append((enc, depth, children))
                    break

                bb_id, taken = subset[0][depth]
                bb = fn.blocks[bb_id]
                if depth == len(subset[0]) - 1:
                    self._check_targets(enc, pending)
                    pending = [d for d in pending if d.smt_status != "VERIFIED_SAT_MODEL"]
                    break
                for inst in bb.instructions:
                    enc.encode_instruction(inst)
                if taken is not None and isinstance(bb.terminator, Branch):
                    cond = enc.eval_operand(bb.terminator.cond).is_truthy
                    solver.add(cond if taken else z3.Not(cond))
                depth += 1

    @staticmethod
    def _check_targets(enc: _PathEncoder, pending: list[Diagnostic]) -> None:
        """Check targets in instruction order, keeping nil assumptions local to each query."""
        instructions = enc.fn.blocks[pending[0].block_id].instructions
        cursor = 0
        for diag in pending:
            while cursor < min(diag.inst_idx, len(instructions)):
                enc.encode_instruction(instructions[cursor])
                cursor += 1
            assumptions = []
            if diag.category is Category.NIL and 0 <= diag.inst_idx < len(instructions):
                target = instructions[diag.inst_idx]
                if isinstance(target, BinaryOp):
                    assumptions.append(z3.Or(
                        enc.eval_operand(target.left).is_nil,
                        enc.eval_operand(target.right).is_nil,
                    ))
                else:
                    op = _target_nil_operand(target)
                    if op is not None:
                        assumptions.append(enc.eval_operand(op).is_nil)
            status = enc.solver.check(*assumptions)
            if status == z3.sat:
                diag.smt_status = "VERIFIED_SAT_MODEL"
                diag.witness = enc.extract_witness(enc.solver.model())
            elif status == z3.unknown:
                diag.smt_status = "UNKNOWN"


def refine_diagnostics_with_smt(
    program: Program,
    diagnostics: list[Diagnostic],
    *,
    loop_bound: int = 2,
    max_paths: int = 32,
    timeout_ms: int = 400,
) -> RefinementResult:
    """Convenience entry point for Z3 demand-driven path refinement."""
    return SMTPathRefiner(
        program,
        loop_bound=loop_bound,
        max_paths=max_paths,
        timeout_ms=timeout_ms,
    ).refine(diagnostics)

"""Andersen-style table-field points-to analysis, cross-file require resolution, and Call Graph."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from rimeguard.frontend.builder import build_ir_from_file, build_ir_from_source
from rimeguard.frontend.harness import attach_rime_harness
from rimeguard.frontend.ir import (
    Assign,
    Call,
    Const,
    FuncRef,
    GetField,
    GetIndex,
    IRFunction,
    IRModule,
    NewTable,
    Operand,
    Return,
    SetField,
    SetIndex,
    Var,
)
from rimeguard.frontend.parser import SourceSpan, discover_lua_files

# Standard Lua / librime-lua global namespaces seeded as ExternalObj
BUILTIN_GLOBALS: frozenset[str] = frozenset(
    {
        "io",
        "os",
        "string",
        "table",
        "math",
        "utf8",
        "coroutine",
        "debug",
        "package",
        "rime_api",
        "log",
        "Candidate",
        "ShadowCandidate",
        "UniquifiedCandidate",
        "ReverseDb",
        "ReverseLookup",
        "Memory",
        "KeyEvent",
        "Segment",
        "Translation",
        "Component",
        "ConfigMap",
        "ConfigList",
        "ConfigValue",
        "yield",
        "require",
        "pcall",
        "xpcall",
        "setmetatable",
        "getmetatable",
        "pairs",
        "ipairs",
        "next",
        "tonumber",
        "tostring",
        "type",
        "assert",
        "error",
        "select",
        "unpack",
        "rawget",
        "rawset",
        "rawequal",
        "load",
        "loadstring",
        "loadfile",
        "dofile",
        "print",
    }
)


# ---------------------------------------------------------------------------
# Abstract Objects & Variable Keys
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableObj:
    """Abstract heap object representing a Lua table allocation site."""

    site_id: str

    def pretty(self) -> str:
        return f"Table({self.site_id})"


@dataclass(frozen=True)
class FuncObj:
    """Abstract function object (named, method, or anonymous closure)."""

    qfunc_id: str

    def pretty(self) -> str:
        return f"Func({self.qfunc_id})"


@dataclass(frozen=True)
class ExternalObj:
    """Abstract external/builtin library, module, or API symbol."""

    name: str

    def pretty(self) -> str:
        return f"Ext({self.name})"


AbstractObj = TableObj | FuncObj | ExternalObj


@dataclass(frozen=True)
class LocalVar:
    """Function-scoped local variable, parameter, or temporary."""

    qfunc_id: str
    name: str


@dataclass(frozen=True)
class ModuleVar:
    """Module-scoped top-level local variable (shared upvalue across functions in a module)."""

    module_key: str
    name: str


@dataclass(frozen=True)
class GlobalVar:
    """Global Lua variable."""

    name: str


VarKey = LocalVar | ModuleVar | GlobalVar


@dataclass(frozen=True)
class CallSiteId:
    """Unique identifier for a Call instruction within the program."""

    qfunc_id: str
    block_id: int
    inst_idx: int


# ---------------------------------------------------------------------------
# Project / Program Container & Cross-File `require` Resolution
# ---------------------------------------------------------------------------


def qualify_func_id(module_key: str, func_id: str) -> str:
    """Create a globally unique function ID across modules."""
    return f"{module_key}::{func_id}"


@dataclass
class Program:
    """Collection of IRModules loaded from a file, directory, or in-memory map."""

    root_dir: Path | None
    modules: dict[str, IRModule] = field(default_factory=dict)
    functions: dict[str, IRFunction] = field(default_factory=dict)
    func_to_module: dict[str, str] = field(default_factory=dict)
    _stem_index: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def add_module(self, module_key: str, module: IRModule) -> None:
        self.modules[module_key] = module
        stem = module_key.split("/")[-1]
        self._stem_index[stem].append(module_key)
        for fid, fn in module.functions.items():
            qfid = qualify_func_id(module_key, fid)
            self.functions[qfid] = fn
            self.func_to_module[qfid] = module_key

    def resolve_require(self, req_name: str, from_module: str) -> str | None:
        """Resolve a static Lua `require("...")` string to a loaded module key."""
        norm = req_name.strip().replace(".", "/").lstrip("/").removesuffix(".lua")

        candidates = [
            norm,
            f"{norm}/init",
            f"lua/{norm}",
            f"lua/{norm}/init",
        ]
        # Relative to the caller's directory
        if "/" in from_module:
            parent = from_module.rsplit("/", 1)[0]
            candidates.insert(1, f"{parent}/{norm}")

        for cand in candidates:
            if cand in self.modules:
                return cand

        # Suffix match (e.g. `require("wanxiang")` matching `wanxiang/wanxiang`)
        for key in self.modules:
            if key.endswith(f"/{norm}"):
                return key

        # Unique basename match
        stem = norm.split("/")[-1]
        matches = self._stem_index.get(stem, [])
        if len(matches) == 1:
            return matches[0]
        return None


def _compute_module_key(file_path: Path, base_dir: Path) -> str:
    """Compute a normalized Rime Lua module key relative to `base_dir` (stripping leading `lua/`)."""
    try:
        rel = file_path.resolve().relative_to(base_dir.resolve())
    except ValueError:
        return file_path.stem
    parts = list(rel.with_suffix("").parts)
    if parts and parts[0] == "lua" and len(parts) > 1:
        parts = parts[1:]
    return "/".join(parts)


def load_program(target: Path, *, attach_harness: bool = True) -> Program:
    """Load a single `.lua` file or directory of `.lua` files into a Program."""
    files = discover_lua_files(target)
    base_dir = target.parent if target.is_file() else target
    prog = Program(root_dir=base_dir)
    for lua_file in files:
        key = _compute_module_key(lua_file, base_dir)
        mod = build_ir_from_file(lua_file, module_name=key)
        if attach_harness:
            attach_rime_harness(mod)
        prog.add_module(key, mod)
    return prog


def load_program_from_sources(
    sources: dict[str, str],
    *,
    attach_harness: bool = True,
) -> Program:
    """Build an in-memory multi-module Program (key -> Lua source text), useful for tests."""
    prog = Program(root_dir=None)
    for key, src in sources.items():
        mod = build_ir_from_source(src, filename=f"{key}.lua", module_name=key)
        if attach_harness:
            attach_rime_harness(mod)
        prog.add_module(key, mod)
    return prog


# ---------------------------------------------------------------------------
# Points-to & Call Graph Analysis Result
# ---------------------------------------------------------------------------


@dataclass
class PointsToResult:
    """Output of Andersen-style table-field points-to analysis and Call Graph construction."""

    program: Program
    var_pts: dict[VarKey, set[AbstractObj]] = field(default_factory=lambda: defaultdict(set))
    field_pts: dict[tuple[str, str], set[AbstractObj]] = field(
        default_factory=lambda: defaultdict(set)
    )
    metatable_index: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    call_graph: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    call_targets: dict[CallSiteId, set[str]] = field(default_factory=lambda: defaultdict(set))
    external_calls: dict[CallSiteId, set[str]] = field(default_factory=lambda: defaultdict(set))
    call_spans: dict[CallSiteId, SourceSpan | None] = field(default_factory=dict)
    require_edges: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    external_requires: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    connect_callbacks: set[str] = field(default_factory=set)
    iterations: int = 0
    converged: bool = True

    def points_to(self, qfunc_id: str, var: Var) -> set[AbstractObj]:
        """Query the points-to set of a Var in the context of `qfunc_id`."""
        mod_key = self.program.func_to_module[qfunc_id]
        key = _var_key(mod_key, qfunc_id, var, self.program.modules[mod_key])
        return self.var_pts.get(key, set())

    def field_points_to(self, site_id: str, field_name: str) -> set[AbstractObj]:
        """Query the points-to set of `site_id.field_name` (including wildcard `*` and `__index`)."""
        out: set[AbstractObj] = set()
        out.update(self.field_pts.get((site_id, field_name), ()))
        out.update(self.field_pts.get((site_id, "*"), ()))
        for proto in self.metatable_index.get(site_id, ()):
            out.update(self.field_pts.get((proto, field_name), ()))
        return out

    def total_call_edges(self) -> int:
        return sum(len(callees) for callees in self.call_graph.values())

    def reachable_from(self, roots: list[str] | set[str]) -> set[str]:
        """Compute all functions reachable in the call graph from `roots`."""
        visited: set[str] = set()
        stack = list(roots)
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            for nxt in self.call_graph.get(cur, ()):
                if nxt not in visited:
                    stack.append(nxt)
        return visited


def _var_key(module_key: str, qfunc_id: str, var: Var, module: IRModule) -> VarKey:
    if var.is_global:
        return GlobalVar(var.name)
    if var.is_upvalue:
        if var.owner_func:
            return LocalVar(qualify_func_id(module_key, var.owner_func), var.name)
        return ModuleVar(module_key, var.name)
    return LocalVar(qfunc_id, var.name)


# ---------------------------------------------------------------------------
# Fixed-Point Solver
# ---------------------------------------------------------------------------


class PointsToAnalyzer:
    """Flow-insensitive, field-sensitive Andersen points-to + on-the-fly Call Graph builder."""

    def __init__(self, program: Program, max_iterations: int = 256) -> None:
        self.program = program
        self.max_iterations = max_iterations
        self.result = PointsToResult(program=program)
        # Pre-index return statements per function for fast return-value propagation
        self._func_returns: dict[str, list[Return]] = {}
        for qfid, fn in program.functions.items():
            rets: list[Return] = []
            for bb in fn.blocks:
                if isinstance(bb.terminator, Return) and bb.terminator.values:
                    rets.append(bb.terminator)
            self._func_returns[qfid] = rets

    def analyze(self) -> PointsToResult:
        """Run fixed-point iteration until points-to sets and call graph stabilize."""
        self._seed_builtins()

        converged = False
        for it in range(1, self.max_iterations + 1):
            changed = False
            for qfid, fn in self.program.functions.items():
                mod_key = self.program.func_to_module[qfid]
                mod = self.program.modules[mod_key]
                if self._process_function(mod_key, mod, qfid, fn):
                    changed = True
            self.result.iterations = it
            if not changed:
                converged = True
                break

        self.result.converged = converged
        return self.result

    def _seed_builtins(self) -> None:
        for name in BUILTIN_GLOBALS:
            self.result.var_pts[GlobalVar(name)].add(ExternalObj(name))

    def _add_var_objs(self, key: VarKey, objs: set[AbstractObj]) -> bool:
        if not objs:
            return False
        target = self.result.var_pts[key]
        before = len(target)
        target.update(objs)
        return len(target) > before

    def _add_field_objs(self, site_id: str, field_name: str, objs: set[AbstractObj]) -> bool:
        if not objs:
            return False
        target = self.result.field_pts[(site_id, field_name)]
        before = len(target)
        target.update(objs)
        return len(target) > before

    def _eval_operand(
        self,
        mod_key: str,
        mod: IRModule,
        qfid: str,
        op: Operand,
    ) -> set[AbstractObj]:
        if isinstance(op, Var):
            key = _var_key(mod_key, qfid, op, mod)
            return set(self.result.var_pts.get(key, ()))
        if isinstance(op, FuncRef):
            return {FuncObj(qualify_func_id(mod_key, op.func_id))}
        return set()

    def _process_function(
        self,
        mod_key: str,
        mod: IRModule,
        qfid: str,
        fn: IRFunction,
    ) -> bool:
        changed = False
        for bb in fn.blocks:
            for idx, inst in enumerate(bb.instructions):
                if isinstance(inst, NewTable):
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    if self._add_var_objs(dst_key, {TableObj(inst.site_id)}):
                        changed = True

                elif isinstance(inst, Assign):
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    objs = self._eval_operand(mod_key, mod, qfid, inst.src)
                    if self._add_var_objs(dst_key, objs):
                        changed = True

                elif isinstance(inst, SetField):
                    base_objs = self._eval_operand(mod_key, mod, qfid, inst.base)
                    val_objs = self._eval_operand(mod_key, mod, qfid, inst.value)
                    if val_objs:
                        for obj in base_objs:
                            if isinstance(obj, TableObj) and self._add_field_objs(
                                obj.site_id, inst.field, val_objs
                            ):
                                changed = True

                elif isinstance(inst, GetField):
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    base_objs = self._eval_operand(mod_key, mod, qfid, inst.base)
                    collected: set[AbstractObj] = set()
                    for obj in base_objs:
                        if isinstance(obj, TableObj):
                            collected.update(self.result.field_points_to(obj.site_id, inst.field))
                        elif isinstance(obj, ExternalObj):
                            collected.add(ExternalObj(f"{obj.name}.{inst.field}"))
                    if self._add_var_objs(dst_key, collected):
                        changed = True

                elif isinstance(inst, SetIndex):
                    base_objs = self._eval_operand(mod_key, mod, qfid, inst.base)
                    val_objs = self._eval_operand(mod_key, mod, qfid, inst.value)
                    if val_objs:
                        fld = (
                            str(inst.index.value)
                            if isinstance(inst.index, Const) and inst.index.kind == "string"
                            else "*"
                        )
                        for obj in base_objs:
                            if isinstance(obj, TableObj) and self._add_field_objs(
                                obj.site_id, fld, val_objs
                            ):
                                changed = True

                elif isinstance(inst, GetIndex):
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    base_objs = self._eval_operand(mod_key, mod, qfid, inst.base)
                    fld = (
                        str(inst.index.value)
                        if isinstance(inst.index, Const) and inst.index.kind == "string"
                        else "*"
                    )
                    collected = set()
                    for obj in base_objs:
                        if isinstance(obj, TableObj):
                            collected.update(self.result.field_points_to(obj.site_id, fld))
                    if self._add_var_objs(dst_key, collected):
                        changed = True

                elif isinstance(inst, Call):
                    site = CallSiteId(qfunc_id=qfid, block_id=bb.id, inst_idx=idx)
                    self.result.call_spans[site] = inst.span
                    if self._process_call(mod_key, mod, qfid, site, inst):
                        changed = True

        return changed

    def _process_call(
        self,
        mod_key: str,
        mod: IRModule,
        caller_qfid: str,
        site: CallSiteId,
        inst: Call,
    ) -> bool:
        changed = False
        callee_objs = self._eval_operand(mod_key, mod, caller_qfid, inst.callee)

        # Handle special built-in calls (`require`, `setmetatable`, `pcall`, `xpcall`)
        for obj in list(callee_objs):
            if isinstance(obj, ExternalObj):
                if obj.name == "require":
                    if self._handle_require(mod_key, mod, caller_qfid, site, inst):
                        changed = True
                elif obj.name == "setmetatable":
                    if self._handle_setmetatable(mod_key, mod, caller_qfid, inst):
                        changed = True
                elif obj.name in ("pcall", "xpcall") and self._handle_pcall(
                    mod_key, mod, caller_qfid, site, inst, is_xpcall=obj.name == "xpcall"
                ):
                    changed = True

                if obj.name not in self.result.external_calls[site]:
                    self.result.external_calls[site].add(obj.name)
                    changed = True

            elif isinstance(obj, FuncObj) and self._bind_internal_call(
                mod_key,
                mod,
                caller_qfid,
                site,
                target_qfid=obj.qfunc_id,
                args=inst.args,
                dsts=inst.dsts,
            ):
                changed = True

        # Handle `*:connect(cb)` event registration (supports local function vars, aliases, closures)
        if inst.is_method and inst.method_name == "connect" and len(inst.args) >= 2:
            cb_objs = self._eval_operand(mod_key, mod, caller_qfid, inst.args[1])
            harness_qfid = (
                qualify_func_id(mod_key, mod.harness_id) if mod.harness_id else caller_qfid
            )
            ctx_objs = (
                self.result.var_pts.get(LocalVar(harness_qfid, "%ctx"), set())
                if mod.harness_id
                else set()
            )
            for cb_obj in cb_objs:
                if isinstance(cb_obj, FuncObj) and cb_obj.qfunc_id in self.program.functions:
                    if cb_obj.qfunc_id not in self.result.connect_callbacks:
                        self.result.connect_callbacks.add(cb_obj.qfunc_id)
                        changed = True
                    if cb_obj.qfunc_id not in self.result.call_graph[harness_qfid]:
                        self.result.call_graph[harness_qfid].add(cb_obj.qfunc_id)
                        changed = True
                    cb_fn = self.program.functions[cb_obj.qfunc_id]
                    if (
                        cb_fn.params
                        and ctx_objs
                        and self._add_var_objs(LocalVar(cb_obj.qfunc_id, cb_fn.params[0]), ctx_objs)
                    ):
                        changed = True

        # Record method-name fallback for unresolved host/Rime C++ object methods (e.g., `input:iter()`, `s:match()`)
        if inst.is_method and inst.method_name:
            has_internal = bool(self.result.call_targets.get(site))
            has_named_ext = any(
                not name.startswith("*:") for name in self.result.external_calls.get(site, ())
            )
            if not has_internal and not has_named_ext:
                fallback = f"*:{inst.method_name}"
                if fallback not in self.result.external_calls[site]:
                    self.result.external_calls[site].add(fallback)
                    changed = True

        return changed

    def _bind_internal_call(
        self,
        caller_mod_key: str,
        caller_mod: IRModule,
        caller_qfid: str,
        site: CallSiteId,
        *,
        target_qfid: str,
        args: tuple[Operand, ...],
        dsts: tuple[Var, ...],
    ) -> bool:
        changed = False
        if target_qfid not in self.program.functions:
            return False

        if target_qfid not in self.result.call_graph[caller_qfid]:
            self.result.call_graph[caller_qfid].add(target_qfid)
            changed = True
        if target_qfid not in self.result.call_targets[site]:
            self.result.call_targets[site].add(target_qfid)
            changed = True

        target_fn = self.program.functions[target_qfid]
        target_mod_key = self.program.func_to_module[target_qfid]
        target_mod = self.program.modules[target_mod_key]

        # Propagate arguments -> formal parameters
        for param_name, arg_op in zip(target_fn.params, args):
            arg_objs = self._eval_operand(caller_mod_key, caller_mod, caller_qfid, arg_op)
            if arg_objs:
                p_key = LocalVar(target_qfid, param_name)
                if self._add_var_objs(p_key, arg_objs):
                    changed = True

        # Propagate return values -> call destinations
        if dsts:
            for ret in self._func_returns.get(target_qfid, ()):
                for dst_var, ret_op in zip(dsts, ret.values):
                    ret_objs = self._eval_operand(target_mod_key, target_mod, target_qfid, ret_op)
                    if ret_objs:
                        dst_key = _var_key(caller_mod_key, caller_qfid, dst_var, caller_mod)
                        if self._add_var_objs(dst_key, ret_objs):
                            changed = True

        return changed

    def _handle_require(
        self,
        mod_key: str,
        mod: IRModule,
        caller_qfid: str,
        site: CallSiteId,
        inst: Call,
    ) -> bool:
        if not inst.args or not isinstance(inst.args[0], Const) or inst.args[0].kind != "string":
            return False
        req_name = str(inst.args[0].value)
        target_mod_key = self.program.resolve_require(req_name, from_module=mod_key)

        changed = False
        if target_mod_key is not None:
            if target_mod_key not in self.result.require_edges[mod_key]:
                self.result.require_edges[mod_key].add(target_mod_key)
                changed = True
            target_mod = self.program.modules[target_mod_key]
            target_top_qfid = qualify_func_id(target_mod_key, target_mod.top_level_id)
            if self._bind_internal_call(
                mod_key,
                mod,
                caller_qfid,
                site,
                target_qfid=target_top_qfid,
                args=(),
                dsts=inst.dsts,
            ):
                changed = True
        else:
            if req_name not in self.result.external_requires[mod_key]:
                self.result.external_requires[mod_key].add(req_name)
                changed = True
            if inst.dsts:
                dst_key = _var_key(mod_key, caller_qfid, inst.dsts[0], mod)
                if self._add_var_objs(dst_key, {ExternalObj(req_name)}):
                    changed = True
        return changed

    def _handle_setmetatable(
        self,
        mod_key: str,
        mod: IRModule,
        caller_qfid: str,
        inst: Call,
    ) -> bool:
        if len(inst.args) < 2:
            return False
        changed = False
        tbl_objs = self._eval_operand(mod_key, mod, caller_qfid, inst.args[0])
        mt_objs = self._eval_operand(mod_key, mod, caller_qfid, inst.args[1])

        # `setmetatable(t, mt)` returns `t`
        if inst.dsts and tbl_objs:
            dst_key = _var_key(mod_key, caller_qfid, inst.dsts[0], mod)
            if self._add_var_objs(dst_key, tbl_objs):
                changed = True

        # Wire `__index` prototype tables: `setmetatable(t, { __index = Proto })`
        proto_sites: set[str] = set()
        for mt in mt_objs:
            if isinstance(mt, TableObj):
                for idx_obj in self.result.field_pts.get((mt.site_id, "__index"), ()):
                    if isinstance(idx_obj, TableObj):
                        proto_sites.add(idx_obj.site_id)

        if proto_sites:
            for t in tbl_objs:
                if isinstance(t, TableObj):
                    before = len(self.result.metatable_index[t.site_id])
                    self.result.metatable_index[t.site_id].update(proto_sites)
                    if len(self.result.metatable_index[t.site_id]) > before:
                        changed = True

        return changed

    def _handle_pcall(
        self,
        mod_key: str,
        mod: IRModule,
        caller_qfid: str,
        site: CallSiteId,
        inst: Call,
        *,
        is_xpcall: bool,
    ) -> bool:
        if not inst.args:
            return False
        changed = False
        fn_objs = self._eval_operand(mod_key, mod, caller_qfid, inst.args[0])
        # pcall(f, a1, a2...) vs xpcall(f, errh, a1, a2...)
        forwarded_args = inst.args[2:] if is_xpcall else inst.args[1:]
        forwarded_dsts = inst.dsts[1:] if len(inst.dsts) > 1 else ()

        for obj in fn_objs:
            if isinstance(obj, FuncObj):
                if self._bind_internal_call(
                    mod_key,
                    mod,
                    caller_qfid,
                    site,
                    target_qfid=obj.qfunc_id,
                    args=forwarded_args,
                    dsts=forwarded_dsts,
                ):
                    changed = True
            elif isinstance(obj, ExternalObj) and obj.name not in self.result.external_calls[site]:
                self.result.external_calls[site].add(obj.name)
                changed = True

        return changed


def analyze_points_to(program: Program, max_iterations: int = 256) -> PointsToResult:
    """Run Andersen-style points-to analysis and Call Graph construction on a Program."""
    return PointsToAnalyzer(program, max_iterations=max_iterations).analyze()

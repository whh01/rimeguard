"""Andersen-style table-field points-to analysis, cross-file require resolution, and Call Graph."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from rimeguard.frontend.builder import build_ir_from_file, build_ir_from_source
from rimeguard.frontend.harness import argument_bindings, attach_rime_harness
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
    Vararg,
    adjusted_values,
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


@dataclass(frozen=True)
class FileHandleObj:
    """Possible handle returned by io.open, propagated like other Lua objects."""

    path: str | None

    def pretty(self) -> str:
        return f"File({self.path or '<dynamic path>'})"


AbstractObj = TableObj | FuncObj | ExternalObj | FileHandleObj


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
    # Set only for a file scan. Aliased calls to require may resolve during points-to.
    dependency_harness: bool | None = None
    exclude: Callable[[str], bool] | None = None
    excluded: set[str] = field(default_factory=set)
    excluded_imports: set[tuple[str, str]] = field(default_factory=set)

    def skips(self, relative: Path) -> bool:
        name = relative.as_posix()
        if self.exclude and self.exclude(name):
            self.excluded.add(name)
            return True
        return False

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
        for cand in _require_candidates(req_name, from_module):
            if f"{cand}.lua" in self.excluded:
                self.excluded_imports.add((from_module, req_name))
                return None
            if cand in self.modules:
                return cand
            if self.dependency_harness is not None and self.root_dir is not None:
                path = self.root_dir / f"{cand}.lua"
                try:
                    if not path.is_file():
                        continue
                    relative = path.resolve().relative_to(self.root_dir.resolve())
                except (ValueError, OSError, RuntimeError):
                    continue
                if self.skips(relative):
                    self.excluded_imports.add((from_module, req_name))
                    return None
                key = relative.with_suffix("").as_posix()
                if key not in self.modules:
                    self.load_module(self.root_dir / relative, self.dependency_harness)
                return key
        if self.dependency_harness is not None:
            return None
        norm = req_name.removesuffix(".lua").replace(".", "/")
        matches = [
            key for key in self._stem_index.get(norm.rsplit("/", 1)[-1], ())
            if key.endswith(f"/{norm}")
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    def load_module(self, path: Path, harness: bool) -> IRModule:
        assert self.root_dir is not None
        key = path.relative_to(self.root_dir).with_suffix("").as_posix()
        mod = build_ir_from_file(path, module_name=key)
        if harness:
            attach_rime_harness(mod)
        self.add_module(key, mod)
        return mod


def _require_candidates(name: str, caller: str) -> Iterator[str]:
    """Search the module root, caller's directory and Rime's lua/ tree."""
    norm = name.removesuffix(".lua").replace(".", "/")
    if not all(norm.split("/")) or "\x00" in norm:
        return
    bases = [norm]
    if "/" in caller:
        bases.append(f"{caller.rsplit('/', 1)[0]}/{norm}")
    bases.append(f"lua/{norm}")
    for base in bases:
        yield base
        yield f"{base}/init"


def _literal_requires(module: IRModule) -> Iterator[str]:
    for fn in module.functions.values():
        for bb in fn.blocks:
            for inst in bb.instructions:
                if not isinstance(inst, Call):
                    continue
                args = inst.args
                callee = inst.callee
                if callee in (Var("pcall", is_global=True), Var("xpcall", is_global=True)) and args:
                    callee, args = args[0], args[2:] if callee.name == "xpcall" else args[1:]
                if callee == Var("require", is_global=True) and args:
                    name = args[0]
                    if isinstance(name, Const) and name.kind == "string":
                        yield str(name.value)


def load_program(
    target: Path, *, attach_harness: bool = True, exclude: Callable[[str], bool] | None = None
) -> Program:
    """Load a single `.lua` file or directory of `.lua` files into a Program."""
    single_file = target.is_file()
    if single_file:
        target = target.absolute()
        base_dir = next((p for p in target.parents if p.name == "lua"), target.parent)
    else:
        base_dir = target
    prog = Program(
        root_dir=base_dir, dependency_harness=attach_harness if single_file else None,
        exclude=exclude,
    )
    for path in discover_lua_files(target):
        if not prog.skips(path.relative_to(base_dir)):
            prog.load_module(path, attach_harness)
    if not single_file:
        return prog
    pending = deque(prog.modules)
    seen = set(prog.modules)
    while pending:
        key = pending.popleft()
        for name in _literal_requires(prog.modules[key]):
            dep = prog.resolve_require(name, key)
            if dep is not None and dep not in seen:
                seen.add(dep)
                pending.append(dep)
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
    all_fields: dict[str, set[AbstractObj]] = field(default_factory=lambda: defaultdict(set))
    metatable_index: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    call_graph: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    call_targets: dict[CallSiteId, set[str]] = field(default_factory=lambda: defaultdict(set))
    external_calls: dict[CallSiteId, set[str]] = field(default_factory=lambda: defaultdict(set))
    call_spans: dict[CallSiteId, SourceSpan | None] = field(default_factory=dict)
    require_edges: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    external_requires: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    required_externals: set[tuple[str, str]] = field(default_factory=set)
    external_imports: dict[CallSiteId, str] = field(default_factory=dict)
    dynamic_imports: set[CallSiteId] = field(default_factory=set)
    connect_callbacks: set[str] = field(default_factory=set)
    iterations: int = 0
    converged: bool = True
    external_fields_truncated: bool = False

    def points_to(self, qfunc_id: str, var: Var) -> set[AbstractObj]:
        """Query the points-to set of a Var in the context of `qfunc_id`."""
        return self.var_pts.get(self.var_key(qfunc_id, var), set())

    def var_key(self, qfunc_id: str, var: Var) -> VarKey:
        mod_key = self.program.func_to_module[qfunc_id]
        return _var_key(mod_key, qfunc_id, var, self.program.modules[mod_key])

    def field_points_to(self, site_id: str, field_name: str) -> set[AbstractObj]:
        """Query the points-to set of `site_id.field_name` (including wildcard `*` and `__index`)."""
        out: set[AbstractObj] = set()
        for site in self.lookup_sites(site_id):
            if field_name == "*":
                out.update(self.all_fields.get(site, ()))
            else:
                out.update(self.field_pts.get((site, field_name), ()))
                out.update(self.field_pts.get((site, "*"), ()))
        return out

    def lookup_sites(self, site_id: str) -> Iterator[str]:
        """Yield the table and all reachable table-valued __index prototypes once."""
        pending = [site_id]
        visited = set()
        while pending:
            site = pending.pop()
            if site in visited:
                continue
            visited.add(site)
            yield site
            pending.extend(self.metatable_index.get(site, ()))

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
        # Aliased literal imports may add functions while solving a single-file scan.
        self._func_returns: dict[str, list[Return]] = {}
        # Cyclic assignments like x=x.a; x=x.b can double external paths each pass.
        self._external_fields: dict[str, ExternalObj] = {}
        self._remaining_field_chars = 1 << 20

    def analyze(self) -> PointsToResult:
        """Run fixed-point iteration until points-to sets and call graph stabilize."""
        self._seed_builtins()

        converged = False
        for it in range(1, self.max_iterations + 1):
            changed = False
            for qfid, fn in list(self.program.functions.items()):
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
        self.result.all_fields[site_id].update(objs)
        return len(target) > before

    def _eval_operand(
        self,
        mod_key: str,
        mod: IRModule,
        qfid: str,
        op: Operand,
    ) -> set[AbstractObj]:
        if isinstance(op, Vararg):
            objs = set(self.result.var_pts.get(LocalVar(qfid, op.slot.name), ()))
            objs.update(self.result.var_pts.get(LocalVar(qfid, "%forwarded_varargs"), ()))
            return objs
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
                    # Deterministic selection when the budget is exhausted.
                    if len(base_objs) > 1:
                        ordered = sorted(
                            base_objs, key=lambda o: o.name if isinstance(o, ExternalObj) else ""
                        )
                    else:
                        ordered = base_objs
                    for obj in ordered:
                        if isinstance(obj, TableObj):
                            collected.update(self.result.field_points_to(obj.site_id, inst.field))
                            if obj.site_id.startswith("CTX_SITE@") and inst.field.endswith("_notifier"):
                                collected.add(ExternalObj(f"context.{inst.field}"))
                        elif isinstance(obj, ExternalObj):
                            name = f"{obj.name}.{inst.field}"
                            if name not in self._external_fields:
                                if (len(self._external_fields) >= 2048
                                        or len(name) > self._remaining_field_chars):
                                    self.result.external_fields_truncated = True
                                    continue
                                self._external_fields[name] = ExternalObj(name)
                                self._remaining_field_chars -= len(name)
                            collected.add(self._external_fields[name])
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

    def _insert_element(
        self, mod_key: str, mod: IRModule, qfid: str, args: tuple[Operand, ...]
    ) -> bool:
        """Keep object identity when a sequence receives a nested table or callback."""
        if len(args) < 2:
            return False
        values = self._eval_operand(mod_key, mod, qfid, args[-1])
        changed = False
        if values:
            for obj in self._eval_operand(mod_key, mod, qfid, args[0]):
                if isinstance(obj, TableObj) and self._add_field_objs(obj.site_id, "*", values):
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
                if obj.name == "io.open" and inst.dsts:
                    dst = self.result.var_key(caller_qfid, inst.dsts[0])
                    if self._add_file_handle(dst, inst.args):
                        changed = True
                elif obj.name == "require":
                    if self._handle_require(mod_key, mod, caller_qfid, site, inst.args, inst.dsts):
                        changed = True
                elif obj.name == "table.insert":
                    if self._insert_element(mod_key, mod, caller_qfid, inst.args):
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
        for param_name, arg_op in argument_bindings(target_fn, args):
            arg_objs = self._eval_operand(caller_mod_key, caller_mod, caller_qfid, arg_op)
            if arg_objs:
                p_key = LocalVar(target_qfid, param_name)
                if self._add_var_objs(p_key, arg_objs):
                    changed = True

        # Propagate return values -> call destinations
        if dsts:
            if target_qfid not in self._func_returns:
                self._func_returns[target_qfid] = [
                    bb.terminator for bb in target_fn.blocks if isinstance(bb.terminator, Return)
                ]
            for ret in self._func_returns[target_qfid]:
                for dst_var, ret_op in zip(dsts, adjusted_values(ret.values, len(dsts))):
                    ret_objs = self._eval_operand(target_mod_key, target_mod, target_qfid, ret_op)
                    if ret_objs:
                        dst_key = _var_key(caller_mod_key, caller_qfid, dst_var, caller_mod)
                        if self._add_var_objs(dst_key, ret_objs):
                            changed = True

        return changed

    def _add_file_handle(self, dst: VarKey, args: tuple[Operand, ...]) -> bool:
        path = args[0] if args else None
        literal = str(path.value) if isinstance(path, Const) and path.kind == "string" else None
        return self._add_var_objs(dst, {FileHandleObj(literal)})

    def _handle_require(
        self,
        mod_key: str,
        mod: IRModule,
        caller_qfid: str,
        site: CallSiteId,
        args: tuple[Operand, ...],
        dsts: tuple[Var, ...],
        *,
        protected: bool = False,
    ) -> bool:
        if not args or not isinstance(args[0], Const) or args[0].kind != "string":
            self.result.dynamic_imports.add(site)
            return False
        req_name = str(args[0].value)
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
                dsts=dsts,
            ):
                changed = True
        else:
            if not protected:
                self.result.required_externals.add((mod_key, req_name))
            self.result.external_imports[site] = req_name
            if req_name not in self.result.external_requires[mod_key]:
                self.result.external_requires[mod_key].add(req_name)
                changed = True
            if dsts:
                dst_key = _var_key(mod_key, caller_qfid, dsts[0], mod)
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
            elif isinstance(obj, ExternalObj):
                if obj.name == "table.insert":
                    if self._insert_element(mod_key, mod, caller_qfid, forwarded_args):
                        changed = True
                if obj.name == "io.open" and forwarded_dsts:
                    dst = self.result.var_key(caller_qfid, forwarded_dsts[0])
                    if self._add_file_handle(dst, forwarded_args):
                        changed = True
                if obj.name == "require" and self._handle_require(
                    mod_key, mod, caller_qfid, site, forwarded_args, forwarded_dsts, protected=True
                ):
                    changed = True
                if obj.name not in self.result.external_calls[site]:
                    self.result.external_calls[site].add(obj.name)
                    changed = True

        return changed


def analyze_points_to(program: Program, max_iterations: int = 256) -> PointsToResult:
    """Run Andersen-style points-to analysis and Call Graph construction on a Program."""
    return PointsToAnalyzer(program, max_iterations=max_iterations).analyze()

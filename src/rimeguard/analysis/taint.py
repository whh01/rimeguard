"""Interprocedural table-field privacy taint analysis and offline verification."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from rimeguard.analysis.models import (
    Category,
    Diagnostic,
    RuleConfig,
    is_offline_verified,
    load_rules,
)
from rimeguard.analysis.points_to import (
    CallSiteId,
    ExternalObj,
    FileHandleObj,
    FuncObj,
    LocalVar,
    PointsToResult,
    TableObj,
    VarKey,
    _var_key,
    qualify_func_id,
)
from rimeguard.frontend.harness import RIME_INPUT, argument_bindings
from rimeguard.frontend.ir import (
    Assign,
    BinaryOp,
    Call,
    Const,
    FuncRef,
    GetField,
    GetIndex,
    IRFunction,
    IRModule,
    Operand,
    Return,
    SetField,
    SetIndex,
    UnaryOp,
    Var,
    Vararg,
    adjusted_values,
)

# Builtin functions that propagate argument taint into their return value
TAINT_PROPAGATING_BUILTINS: frozenset[str] = frozenset(
    {
        "tostring",
        "string.format",
        "string.gsub",
        "string.sub",
        "string.lower",
        "string.upper",
        "string.match",
        "string.rep",
        "string.reverse",
        "table.concat",
        "table.unpack",
        "unpack",
        "string.byte",
        "string.char",
        "string.pack",
        "string.unpack",
        "utf8.char",
        "utf8.codepoint",
        "*:byte",
        "*:rep",
        "*:reverse",
        "*:format",
        "*:gsub",
        "*:sub",
        "*:lower",
        "*:upper",
        "*:match",
    }
)


MULTI_RESULT_TRANSFORMS = frozenset({
    "string.match", "*:match", "string.byte", "*:byte", "string.unpack",
    "utf8.codepoint", "table.unpack", "unpack",
})


@dataclass
class TaintResult:
    """Output of interprocedural privacy taint analysis."""

    diagnostics: list[Diagnostic] = field(default_factory=list)
    offline_verified: bool = True
    iterations: int = 0
    converged: bool = True
    incomplete_reasons: list[str] = field(default_factory=list)
    assumed_absent: set[str] = field(default_factory=set)


class InterproceduralTaintAnalyzer:
    """Fixed-point interprocedural taint analysis over PointsToResult (vars + table fields)."""

    def __init__(
        self,
        pts_result: PointsToResult,
        rules: RuleConfig | None = None,
        max_iterations: int = 256,
        absent_optional_modules: frozenset[str] = frozenset(),
    ) -> None:
        self.pts = pts_result
        self.program = pts_result.program
        self.rules = rules or load_rules()
        self.max_iterations = max_iterations
        self.write_methods = {
            name.partition(":")[2] for name in self.rules.file_write_functions
        }
        self.absent_optional_modules = absent_optional_modules

        self.var_taint: dict[VarKey, set[str]] = defaultdict(set)
        self.field_taint: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.source_labels: dict[str, set[str]] = defaultdict(set)
        self.field_sources: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for label, patterns in self.rules.taint_sources.items():
            for pattern in patterns:
                self.source_labels[pattern].add(label)
                if pattern.startswith("field:"):
                    owner, _, name = pattern[6:].rpartition(".")
                    self.field_sources[name].append((owner, label))
        self.table_taint: dict[str, set[str]] = defaultdict(set)

        # Pre-index return statements per function
        self._func_returns: dict[str, list[Return]] = {}
        for qfid, fn in self.program.functions.items():
            self._func_returns[qfid] = [
                bb.terminator
                for bb in fn.blocks
                if isinstance(bb.terminator, Return) and bb.terminator.values
            ]

    def _add_var_taint(self, key: VarKey, labels: set[str]) -> bool:
        if not labels:
            return False
        target = self.var_taint[key]
        before = len(target)
        target.update(labels)
        return len(target) > before

    def _add_field_taint(self, site_id: str, field_name: str, labels: set[str]) -> bool:
        if not labels:
            return False
        self.table_taint[site_id].update(labels)
        target = self.field_taint[(site_id, field_name)]
        before = len(target)
        target.update(labels)
        return len(target) > before

    def _eval_taint(self, mod_key: str, mod: IRModule, qfid: str, op: Operand) -> set[str]:
        if isinstance(op, Vararg):
            labels = set(self.var_taint.get(LocalVar(qfid, op.slot.name), ()))
            labels.update(self.var_taint.get(LocalVar(qfid, "%forwarded_varargs"), ()))
            return labels
        if isinstance(op, Var):
            key = _var_key(mod_key, qfid, op, mod)
            return set(self.var_taint.get(key, ()))
        return set()

    def _is_whitelisted_path(self, path_const: str | None) -> bool:
        if not path_const:
            return False
        return any(w in path_const for w in self.rules.file_write_whitelist)

    def _seed_sources(self) -> None:
        """Seed initial taint sources on harness arguments and notifier callbacks."""
        for qfid, fn in self.program.functions.items():
            if fn.is_synthetic:
                mod_key = self.program.func_to_module[qfid]
                mod = self.program.modules[mod_key]
                # Harness `%TaintedInput` carries INPUT taint
                input_key = _var_key(mod_key, qfid, RIME_INPUT, mod)
                self.var_taint[input_key].update(self.source_labels.get("param:input", ()))
                # Harness `%ctx` context table has tainted `.input` field
                ctx_key = _var_key(mod_key, qfid, Var("%ctx", is_temp=True), mod)
                for obj in self.pts.var_pts.get(ctx_key, ()):
                    if isinstance(obj, TableObj):
                        for name, patterns in self.field_sources.items():
                            labels = {label for owner, label in patterns if owner == "context"}
                            self._add_field_taint(obj.site_id, name, labels)

    def analyze(self) -> TaintResult:
        """Run fixed-point taint propagation then inspect all sinks and external imports."""
        self._seed_sources()

        iterations = 0
        converged = False
        for it in range(1, self.max_iterations + 1):
            changed = False
            for qfid, fn in self.program.functions.items():
                mod_key = self.program.func_to_module[qfid]
                mod = self.program.modules[mod_key]
                if self._propagate_function(mod_key, mod, qfid, fn):
                    changed = True
            iterations = it
            if not changed:
                converged = True
                break

        diags = self._collect_sink_diagnostics()
        assumed_absent: set[str] = set()
        incomplete_reasons = self._incomplete_reasons(converged, iterations, assumed_absent)
        return TaintResult(
            diagnostics=diags,
            offline_verified=is_offline_verified(diags, incomplete_reasons),
            iterations=iterations,
            converged=converged,
            incomplete_reasons=incomplete_reasons,
            assumed_absent=assumed_absent,
        )

    def _incomplete_reasons(
        self, converged: bool, iterations: int, assumed_absent: set[str]
    ) -> list[str]:
        reasons: list[str] = []
        if not self.program.modules:
            reasons.append("no Lua modules were loaded")
        if any(mod.harness_id is None for mod in self.program.modules.values()):
            reasons.append("Rime lifecycle harness is disabled or missing")
        for mod_key, mod in sorted(self.program.modules.items()):
            if mod.syntax_error_count:
                reasons.append(
                    f"{mod_key}: {mod.syntax_error_count} syntax error(s) prevented complete parsing"
                )
            if mod.degraded_control_flow_count:
                reasons.append(
                    f"{mod_key}: {mod.degraded_control_flow_count} degraded control-flow construct(s)"
                )
        standard = {
            "io", "os", "string", "table", "math", "utf8", "coroutine", "debug", "package", "bit32"
        }
        flagged = self.rules.network_modules | self.rules.dynamic_exec_modules
        for mod_key, imports in sorted(self.pts.external_requires.items()):
            for name in sorted(imports):
                if (mod_key, name) in self.program.excluded_imports:
                    reasons.append(f"{mod_key}: dependency {name!r} was excluded")
                    continue
                flagged_import = any(name == m or name.startswith(f"{m}.") for m in flagged)
                if name not in standard and not flagged_import:
                    if (
                        name in self.absent_optional_modules
                        and (mod_key, name) not in self.pts.required_externals
                    ):
                        assumed_absent.add(name)
                        continue
                    reasons.append(f"{mod_key}: dependency {name!r} could not be analyzed")
        dynamic_modules = {self.program.func_to_module[s.qfunc_id] for s in self.pts.dynamic_imports}
        for mod_key in sorted(dynamic_modules):
            reasons.append(f"{mod_key}: dynamic require target could not be resolved")
        if self.pts.external_fields_truncated:
            reasons.append("points-to analysis exceeded the external field path budget")
        if not self.pts.converged:
            reasons.append(
                f"points-to analysis did not converge within {self.pts.iterations} iterations"
            )
        if not converged:
            reasons.append(f"taint analysis did not converge within {iterations} iterations")
        return reasons

    def _read_field(self, site_id: str, name: str) -> set[str]:
        labels: set[str] = set()
        for site in self.pts.lookup_sites(site_id):
            if name == "*":
                labels.update(self.table_taint.get(site, ()))
            else:
                labels.update(self.field_taint.get((site, name), ()))
            labels.update(self.field_taint.get((site, "*"), ()))
        return labels

    def _request_labels(self, qfid: str, args: tuple[Operand, ...]) -> set[str]:
        """A network API may consume nested request fields, including headers."""
        pending = [
            obj.site_id for arg in args if isinstance(arg, Var)
            for obj in self.pts.points_to(qfid, arg) if isinstance(obj, TableObj)
        ]
        seen: set[str] = set()
        labels: set[str] = set()
        while pending:
            site = pending.pop()
            if site in seen:
                continue
            seen.add(site)
            labels.update(self.table_taint.get(site, ()))
            pending.extend(
                obj.site_id for obj in self.pts.all_fields.get(site, ())
                if isinstance(obj, TableObj)
            )
        return labels

    def _propagate_function(
        self,
        mod_key: str,
        mod: IRModule,
        qfid: str,
        fn: IRFunction,
    ) -> bool:
        changed = False
        for bb in fn.blocks:
            for idx, inst in enumerate(bb.instructions):
                if isinstance(inst, Assign):
                    labels = self._eval_taint(mod_key, mod, qfid, inst.src)
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    if self._add_var_taint(dst_key, labels):
                        changed = True

                elif isinstance(inst, UnaryOp):
                    labels = self._eval_taint(mod_key, mod, qfid, inst.operand)
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    if self._add_var_taint(dst_key, labels):
                        changed = True

                elif isinstance(inst, BinaryOp):
                    labels = self._eval_taint(mod_key, mod, qfid, inst.left) | self._eval_taint(
                        mod_key, mod, qfid, inst.right
                    )
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    if self._add_var_taint(dst_key, labels):
                        changed = True

                elif isinstance(inst, SetField):
                    labels = self._eval_taint(mod_key, mod, qfid, inst.value)
                    if labels and isinstance(inst.base, Var):
                        for obj in self.pts.points_to(qfid, inst.base):
                            if isinstance(obj, TableObj) and self._add_field_taint(
                                obj.site_id, inst.field, labels
                            ):
                                changed = True

                elif isinstance(inst, SetIndex):
                    labels = self._eval_taint(mod_key, mod, qfid, inst.value)
                    if labels and isinstance(inst.base, Var):
                        fld = (
                            str(inst.index.value)
                            if isinstance(inst.index, Const) and inst.index.kind == "string"
                            else "*"
                        )
                        for obj in self.pts.points_to(qfid, inst.base):
                            if isinstance(obj, TableObj) and self._add_field_taint(
                                obj.site_id, fld, labels
                            ):
                                changed = True

                elif isinstance(inst, GetField):
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    labels: set[str] = set()
                    if isinstance(inst.base, Var):
                        bname = inst.base.name.lower()
                        for owner, label in self.field_sources.get(inst.field, ()):
                            context = owner == "context" and ("ctx" in bname or owner in bname)
                            candidate = owner == "cand" and (
                                "cand" in bname
                                or label in self._eval_taint(mod_key, mod, qfid, inst.base)
                            )
                            if not owner or owner == bname or context or candidate:
                                labels.add(label)
                        for obj in self.pts.points_to(qfid, inst.base):
                            if isinstance(obj, TableObj):
                                labels.update(self._read_field(obj.site_id, inst.field))
                    if self._add_var_taint(dst_key, labels):
                        changed = True

                elif isinstance(inst, GetIndex):
                    dst_key = _var_key(mod_key, qfid, inst.dst, mod)
                    labels = set()
                    fld = (
                        str(inst.index.value)
                        if isinstance(inst.index, Const) and inst.index.kind == "string"
                        else "*"
                    )
                    if isinstance(inst.base, Var):
                        for obj in self.pts.points_to(qfid, inst.base):
                            if isinstance(obj, TableObj):
                                labels.update(self._read_field(obj.site_id, fld))
                    if self._add_var_taint(dst_key, labels):
                        changed = True

                elif isinstance(inst, Call):
                    site = CallSiteId(qfunc_id=qfid, block_id=bb.id, inst_idx=idx)
                    if self._propagate_call(mod_key, mod, qfid, site, inst):
                        changed = True

        return changed

    def _propagate_call(
        self,
        mod_key: str,
        mod: IRModule,
        caller_qfid: str,
        site: CallSiteId,
        inst: Call,
    ) -> bool:
        changed = False
        exts = self.pts.external_calls.get(site, set())
        targets = self.pts.call_targets.get(site, set())

        is_pcall = "pcall" in exts or "xpcall" in exts
        forwarded_args = (
            inst.args[2:] if "xpcall" in exts else (inst.args[1:] if "pcall" in exts else inst.args)
        )
        forwarded_dsts = inst.dsts[1:] if is_pcall else inst.dsts

        source_labels: set[str] = set()
        for ext in exts:
            source_labels.update(self.source_labels.get(f"call:{ext}", ()))
        if isinstance(inst.callee, Var) and inst.callee.is_global and not targets:
            source_labels.update(self.source_labels.get(f"call:{inst.callee.name}", ()))
        if inst.is_method:
            source_labels.update(self.source_labels.get(f"method:{inst.method_name}", ()))
        if inst.method_name == "read" and isinstance(inst.receiver, Var) and any(
            isinstance(obj, FileHandleObj) for obj in self.pts.points_to(caller_qfid, inst.receiver)
        ):
            source_labels.update(self.source_labels.get("call:io.open:read", ()))

        if inst.method_name == "connect" and isinstance(inst.receiver, Var) and len(inst.args) >= 2:
            callback_labels: set[str] = set()
            for notifier in self.pts.points_to(caller_qfid, inst.receiver):
                if isinstance(notifier, ExternalObj) and notifier.name.startswith("context."):
                    name = notifier.name.removeprefix("context.")
                    callback_labels.update(self.source_labels.get(f"callback:{name}", ()))
            callback = inst.args[1]
            if isinstance(callback, FuncRef):
                callback_targets = {FuncObj(qualify_func_id(mod_key, callback.func_id))}
            elif isinstance(callback, Var):
                callback_targets = self.pts.points_to(caller_qfid, callback)
            else:
                callback_targets = set()
            for obj in callback_targets:
                if not isinstance(obj, FuncObj):
                    continue
                params = self.program.functions[obj.qfunc_id].params
                if params and self._add_var_taint(LocalVar(obj.qfunc_id, params[0]), callback_labels):
                    changed = True

        if source_labels:
            for d in forwarded_dsts:
                dkey = _var_key(mod_key, caller_qfid, d, mod)
                if self._add_var_taint(dkey, source_labels):
                    changed = True

        # Propagate iterator taint into loop variables (`for cand in iter_fn(...)`)
        if isinstance(inst.callee, Var):
            callee_taint = self._eval_taint(mod_key, mod, caller_qfid, inst.callee)
            if callee_taint and inst.dsts:
                for d in inst.dsts:
                    dkey = _var_key(mod_key, caller_qfid, d, mod)
                    if self._add_var_taint(dkey, callee_taint):
                        changed = True

        # 3. `table.insert(tbl, val)` propagates `val` taint into `tbl[*]`
        if "table.insert" in exts and len(forwarded_args) >= 2 and isinstance(forwarded_args[0], Var):
            val_op = forwarded_args[-1]
            val_taint = self._eval_taint(mod_key, mod, caller_qfid, val_op)
            if val_taint:
                for obj in self.pts.points_to(caller_qfid, forwarded_args[0]):
                    if isinstance(obj, TableObj) and self._add_field_taint(
                        obj.site_id, "*", val_taint
                    ):
                        changed = True

        # Sequence operations read numeric and unknown keys, not named metadata.
        is_sanitized = any(e in self.rules.sanitizers for e in exts)
        transforms = exts & TAINT_PROPAGATING_BUILTINS
        if not is_sanitized and transforms and forwarded_dsts:
            combined: set[str] = set()
            for a in forwarded_args:
                combined.update(self._eval_taint(mod_key, mod, caller_qfid, a))
            if (transforms & {"table.concat", "table.unpack", "unpack"}
                    and forwarded_args and isinstance(forwarded_args[0], Var)):
                for obj in self.pts.points_to(caller_qfid, forwarded_args[0]):
                    if isinstance(obj, TableObj):
                        for table in self.pts.lookup_sites(obj.site_id):
                            combined.update(self.field_taint.get((table, "*"), ()))
            results = forwarded_dsts if transforms & MULTI_RESULT_TRANSFORMS else forwarded_dsts[:1]
            for dst in results:
                if self._add_var_taint(_var_key(mod_key, caller_qfid, dst, mod), combined):
                    changed = True

        for target_qfid in targets:
            target_fn = self.program.functions.get(target_qfid)
            if target_fn is None:
                continue
            target_mod_key = self.program.func_to_module[target_qfid]
            target_mod = self.program.modules[target_mod_key]

            for param_name, arg_op in argument_bindings(target_fn, forwarded_args):
                arg_taint = self._eval_taint(mod_key, mod, caller_qfid, arg_op)
                if forwarded_args and forwarded_args[0] == RIME_INPUT:
                    arg_taint.update(self.source_labels.get(f"param:{param_name}", ()))
                if arg_taint and self._add_var_taint(LocalVar(target_qfid, param_name), arg_taint):
                    changed = True

            if forwarded_dsts and not is_sanitized:
                for ret in self._func_returns.get(target_qfid, ()):
                    returned = adjusted_values(ret.values, len(forwarded_dsts))
                    for dst_var, ret_op in zip(forwarded_dsts, returned):
                        ret_taint = self._eval_taint(target_mod_key, target_mod, target_qfid, ret_op)
                        if ret_taint:
                            dkey = _var_key(mod_key, caller_qfid, dst_var, mod)
                            if self._add_var_taint(dkey, ret_taint):
                                changed = True

        return changed

    def _matches_network_sink(self, ext_name: str) -> bool:
        if ext_name in self.rules.network_functions:
            return True
        for mod_prefix in self.rules.network_modules:
            if ext_name == mod_prefix or ext_name.startswith(f"{mod_prefix}."):
                return True
        return False

    def _diagnose_external_import(
        self, mod_key: str, site: CallSiteId, inst: Call
    ) -> Diagnostic | None:
        req = self.pts.external_imports.get(site)
        if req is None:
            return None

        if any(req == mod or req.startswith(f"{mod}.") for mod in self.rules.network_modules):
            rule_id = "PRIV_NETWORK_IMPORT"
            message = f"Plugin imports network module `{req}` (network import rule)"
            severity = self.rules.network_severity
            tag = "network"
        elif any(req == m or req.startswith(f"{m}.") for m in self.rules.dynamic_exec_modules):
            severity = self.rules.dynamic_severity
            rule_id = "PRIV_DYNAMIC_EXEC"
            message = f"Plugin imports dynamic execution module `{req}`"
            tag = "ffi" if req == "ffi" else "dynamic-exec"
        else:
            return None

        return Diagnostic(
            rule_id=rule_id,
            category=Category.PRIV,
            severity=severity,
            message=message,
            qfunc_id=site.qfunc_id,
            block_id=site.block_id,
            inst_idx=site.inst_idx,
            span=inst.span,
            trace=[f"{mod_key}: require({req!r})"],
            tags=[tag, "offline-violation"],
        )

    def _collect_sink_diagnostics(self) -> list[Diagnostic]:
        diags: list[Diagnostic] = []

        for qfid, fn in self.program.functions.items():
            if fn.is_synthetic:
                continue
            mod_key = self.program.func_to_module[qfid]
            mod = self.program.modules[mod_key]

            for bb in fn.blocks:
                for idx, inst in enumerate(bb.instructions):
                    if not isinstance(inst, Call):
                        continue
                    site = CallSiteId(qfunc_id=qfid, block_id=bb.id, inst_idx=idx)
                    exts = self.pts.external_calls.get(site, set())
                    if "require" in exts:
                        import_diag = self._diagnose_external_import(mod_key, site, inst)
                        if import_diag is not None:
                            diags.append(import_diag)

                    arg_taint: set[str] = set()
                    for a in inst.args:
                        arg_taint.update(self._eval_taint(mod_key, mod, qfid, a))

                    # Sink A: Network calls
                    net_hits = sorted(e for e in exts if self._matches_network_sink(e))
                    if net_hits:
                        arg_taint.update(self._request_labels(qfid, inst.args))
                        api = net_hits[0]
                        if arg_taint:
                            labels = ", ".join(sorted(arg_taint))
                            diags.append(
                                Diagnostic(
                                    rule_id="PRIV_NETWORK_EXFIL",
                                    category=Category.PRIV,
                                    severity=self.rules.network_tainted_severity,
                                    message=(
                                        f"Tainted data [{labels}] flows into network sink `{api}`"
                                    ),
                                    qfunc_id=qfid,
                                    block_id=bb.id,
                                    inst_idx=idx,
                                    span=inst.span,
                                    trace=[f"taint=[{labels}]", f"{qfid} (BB{bb.id}): {inst.pretty()}"],
                                    tags=["exfiltration", "network", *sorted(arg_taint)],
                                )
                            )
                        else:
                            diags.append(
                                Diagnostic(
                                    rule_id="PRIV_NETWORK_CALL",
                                    category=Category.PRIV,
                                    severity=self.rules.network_severity,
                                    message=f"Network API call `{api}` detected in offline Rime plugin",
                                    qfunc_id=qfid,
                                    block_id=bb.id,
                                    inst_idx=idx,
                                    span=inst.span,
                                    trace=[f"{qfid} (BB{bb.id}): {inst.pretty()}"],
                                    tags=["network", "offline-violation"],
                                )
                            )

                    # Sink B: Shell / OS command execution
                    exec_hits = sorted(e for e in exts if e in self.rules.exec_functions)
                    if exec_hits and (arg_taint or self.rules.exec_always_alert):
                        api = exec_hits[0]
                        taint_note = (
                            f" with tainted data [{', '.join(sorted(arg_taint))}]"
                            if arg_taint
                            else ""
                        )
                        diags.append(
                            Diagnostic(
                                rule_id="PRIV_EXEC",
                                category=Category.PRIV,
                                severity=self.rules.exec_severity,
                                message=f"External command execution `{api}`{taint_note}",
                                qfunc_id=qfid,
                                block_id=bb.id,
                                inst_idx=idx,
                                span=inst.span,
                                trace=[f"{qfid} (BB{bb.id}): {inst.pretty()}"],
                                tags=["exec", *sorted(arg_taint)],
                            )
                        )

                    # Sink C: Dynamic code execution (`load`, `loadstring`, `dofile`, `package.loadlib`)
                    dyn_hits = sorted(e for e in exts if e in self.rules.dynamic_exec_functions)
                    if dyn_hits and (arg_taint or self.rules.dynamic_always_alert):
                        api = dyn_hits[0]
                        sev = (
                            self.rules.dynamic_tainted_severity
                            if arg_taint else self.rules.dynamic_severity
                        )
                        taint_note = (
                            f" with tainted input [{', '.join(sorted(arg_taint))}]"
                            if arg_taint
                            else ""
                        )
                        diags.append(
                            Diagnostic(
                                rule_id="PRIV_DYNAMIC_EXEC",
                                category=Category.PRIV,
                                severity=sev,
                                message=f"Dynamic code execution `{api}`{taint_note} (conservative alert)",
                                qfunc_id=qfid,
                                block_id=bb.id,
                                inst_idx=idx,
                                span=inst.span,
                                trace=[f"{qfid} (BB{bb.id}): {inst.pretty()}"],
                                tags=["dynamic-exec", *sorted(arg_taint)],
                            )
                        )

                    # Sink D: Non-whitelisted file write (`f:write(tainted)`)
                    if (
                        inst.is_method
                        and isinstance(inst.receiver, Var)
                        and inst.method_name in self.write_methods
                    ):
                        paths = {
                            obj.path or "<dynamic path>"
                            for obj in self.pts.points_to(qfid, inst.receiver)
                            if isinstance(obj, FileHandleObj) and not self._is_whitelisted_path(obj.path)
                        }
                        if paths:
                            write_taint: set[str] = set()
                            for a in inst.args[1:]:
                                write_taint.update(self._eval_taint(mod_key, mod, qfid, a))
                            if write_taint:
                                labels = ", ".join(sorted(write_taint))
                                target_path = ", ".join(sorted(paths))
                                diags.append(
                                    Diagnostic(
                                        rule_id="PRIV_FILE_WRITE",
                                        category=Category.PRIV,
                                        severity=self.rules.file_write_severity,
                                        message=(
                                            f"Tainted data [{labels}] written to non-whitelisted "
                                            f"file `{target_path}` via `:{inst.method_name}()`"
                                        ),
                                        qfunc_id=qfid,
                                        block_id=bb.id,
                                        inst_idx=idx,
                                        span=inst.span,
                                        trace=[
                                            f"file={target_path}",
                                            f"taint=[{labels}]",
                                            f"{qfid} (BB{bb.id}): {inst.pretty()}",
                                        ],
                                        tags=["file-write", *sorted(write_taint)],
                                    )
                                )

        return diags


def analyze_taint(
    pts_result: PointsToResult,
    rules: RuleConfig | None = None,
    *,
    max_iterations: int = 256,
    absent_optional_modules: frozenset[str] = frozenset(),
) -> TaintResult:
    """Run interprocedural privacy taint analysis over a Program."""
    return InterproceduralTaintAnalyzer(
        pts_result,
        rules=rules,
        max_iterations=max_iterations,
        absent_optional_modules=absent_optional_modules,
    ).analyze()

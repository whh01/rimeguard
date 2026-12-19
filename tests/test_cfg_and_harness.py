"""Tests for Phase 1 TAC IR, CFG Builder, Rime Lifecycle Harness, and DOT export."""

from __future__ import annotations

from pathlib import Path

from rimeguard.frontend.builder import build_ir_from_file, build_ir_from_source
from rimeguard.frontend.harness import attach_rime_harness
from rimeguard.frontend.ir import (
    BinaryOp,
    Branch,
    Call,
    FuncRef,
    GetField,
    NewTable,
    UnsupportedStmt,
    Var,
)
from rimeguard.report.dot import function_to_dot, module_to_dot


def _all_instructions(fn):
    for bb in fn.blocks:
        yield from bb.instructions


def test_sample_rime_plugin_ir_harness_and_dot() -> None:
    sample = (
        Path(__file__).resolve().parents[1] / "benchmarks" / "synthetic" / "sample_rime_plugin.lua"
    )
    mod = build_ir_from_file(sample)
    assert mod.unsupported_count == 0
    assert mod.exported_kind == "table_var"
    assert mod.exported_var == "M"
    assert "M.init" in mod.functions
    assert "M.func" in mod.functions
    assert "M.fini" in mod.functions

    harness = attach_rime_harness(mod)
    assert harness.is_synthetic
    assert mod.harness_id == harness.func_id

    # Harness must allocate a shared ENV_SITE table and lookup init/func/fini
    insts = list(_all_instructions(harness))
    assert any(isinstance(i, NewTable) and "ENV_SITE" in i.site_id for i in insts)
    fields = {i.field for i in insts if isinstance(i, GetField)}
    assert {"init", "func", "fini"}.issubset(fields)

    # Every basic block in every function must be properly terminated
    for fn in mod.functions.values():
        for bb in fn.blocks:
            assert bb.is_terminated, f"Unterminated block BB{bb.id} in {fn.func_id}"

    # DOT export produces valid digraph structure
    dot = module_to_dot(mod)
    assert "digraph" in dot
    assert "synthetic_main" in dot
    assert "M.func" in dot


def test_short_circuit_or_and_desugared_to_cfg_branches() -> None:
    src = """
    local function demo(a, b)
        local x = a or "default"
        local y = b and b.name
        return x, y
    end
    """
    mod = build_ir_from_source(src, filename="short_circuit.lua")
    fn = mod.functions["demo"]

    # `or` and `and` must NOT appear as plain BinaryOp
    for inst in _all_instructions(fn):
        if isinstance(inst, BinaryOp):
            assert inst.op not in ("or", "and")

    labels = {bb.label for bb in fn.blocks}
    assert {"or_lhs", "or_rhs", "or_merge"}.issubset(labels)
    assert {"and_rhs", "and_lhs", "and_merge"}.issubset(labels)
    branches = [bb.terminator for bb in fn.blocks if isinstance(bb.terminator, Branch)]
    assert len(branches) >= 2


def test_method_call_desugars_without_double_evaluating_receiver() -> None:
    src = """
    local function demo()
        return get_obj():foo(1, 2)
    end
    """
    mod = build_ir_from_source(src, filename="method_call.lua")
    fn = mod.functions["demo"]
    calls = [i for i in _all_instructions(fn) if isinstance(i, Call)]

    # Exactly one call to get_obj() and one method call to :foo
    get_obj_calls = [c for c in calls if isinstance(c.callee, Var) and c.callee.name == "get_obj"]
    method_calls = [c for c in calls if c.is_method and c.method_name == "foo"]
    assert len(get_obj_calls) == 1
    assert len(method_calls) == 1
    assert method_calls[0].receiver == method_calls[0].args[0]
    assert len(method_calls[0].args) == 3  # (receiver, 1, 2)


def test_colon_method_definition_prepends_self() -> None:
    src = """
    local M = {}
    function M:greet(name)
        return self.prefix .. name
    end
    return M
    """
    mod = build_ir_from_source(src, filename="colon_def.lua")
    fn = mod.functions["M.greet"]
    assert fn.is_method
    assert fn.params == ["self", "name"]


def test_bare_function_export_and_connect_callback_harness() -> None:
    src = """
    local function my_filter(input, env)
        env.engine.context.commit_notifier:connect(function(ctx)
            local txt = ctx:get_commit_text()
        end)
        for cand in input:iter() do
            yield(cand)
        end
    end
    return my_filter
    """
    mod = build_ir_from_source(src, filename="bare_plugin.lua")
    assert mod.exported_kind == "function"
    assert mod.exported_func_id == "my_filter"

    harness = attach_rime_harness(mod)
    calls = [i for i in _all_instructions(harness) if isinstance(i, Call)]
    called_func_ids = {c.callee.func_id for c in calls if isinstance(c.callee, FuncRef)}
    assert "my_filter" in called_func_ids
    # Anonymous connect callback must also be dispatched in the harness loop
    assert any("<anon_" in fid for fid in called_func_ids)


def test_multi_return_and_upvalue_global_resolution() -> None:
    src = """
    local shared_cache = {}
    local function helper(path)
        local f, err = io.open(path, "r")
        if not f then return nil, err end
        shared_cache[path] = true
        return global_fallback
    end
    """
    mod = build_ir_from_source(src, filename="scope.lua")
    assert "shared_cache" in mod.top_level_locals
    fn = mod.functions["helper"]
    insts = list(_all_instructions(fn))

    # `local f, err = io.open(...)` captures two destination variables
    open_calls = [i for i in insts if isinstance(i, Call) and len(i.dsts) == 2]
    assert len(open_calls) == 1
    assert [d.name for d in open_calls[0].dsts] == ["f", "err"]

    # `shared_cache` is resolved as upvalue; `global_fallback` as global
    all_vars = []
    for bb in fn.blocks:
        for i in bb.instructions:
            for attr in ("base", "src", "callee"):
                v = getattr(i, attr, None)
                if isinstance(v, Var):
                    all_vars.append(v)
        if bb.terminator and hasattr(bb.terminator, "values"):
            for v in bb.terminator.values:
                if isinstance(v, Var):
                    all_vars.append(v)

    assert any(v.name == "shared_cache" and v.is_upvalue for v in all_vars)
    assert any(v.name == "global_fallback" and v.is_global for v in all_vars)


def test_unsupported_goto_degrades_gracefully_without_crash() -> None:
    src = """
    -- 中文注释测试 UTF-8 偏移
    local function with_goto(n)
        for i = 1, n do
            if i == 2 then goto missing end
            if i == 3 then goto unknown end
            ::continue::
        end
        return "完成"
    end
    """
    mod = build_ir_from_source(src, filename="goto_utf8.lua")
    assert mod.unsupported_count >= 2
    fn = mod.functions["with_goto"]
    unsupported = [i for i in _all_instructions(fn) if isinstance(i, UnsupportedStmt)]
    assert len(unsupported) >= 2
    dot = function_to_dot(fn)
    assert "digraph" in dot
    assert "完成" in dot

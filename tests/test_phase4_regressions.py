"""Regression tests covering all Phase 4 audit findings (6 P1 soundness + 4 engineering fixes)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from rimeguard.analysis.hotpath import analyze_hotpath
from rimeguard.analysis.models import Severity, load_rules
from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.analysis.smt_refiner import refine_diagnostics_with_smt
from rimeguard.analysis.taint import analyze_taint
from rimeguard.cli import app
from rimeguard.report.reporter import ScanReport, render_markdown, render_rich

# ===========================================================================
# P1 Soundness & CI Gate Regressions
# ===========================================================================


def test_p1_equality_distinct_strings_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "str_neq": """
                local M = {}
                function M.func(input, env)
                    local a = "alpha"
                    local b = "beta"
                    if a ~= b then
                        os.execute("curl " .. input)
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    assert len(diags) == 1

    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []
    assert refined.kept[0].smt_status == "VERIFIED_SAT_MODEL"


def test_p1_equality_number_one_vs_bool_true_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "type_neq": """
                local M = {}
                function M.func(input, env)
                    local a = 1
                    local b = true
                    if a ~= b then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    assert len(diags) == 1

    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []
    assert refined.kept[0].smt_status == "VERIFIED_SAT_MODEL"


def test_p1_loop_truncation_keeps_alert_as_unknown() -> None:
    prog = load_program_from_sources(
        {
            "loop_3rd": """
                local M = {}
                function M.func(input, env)
                    local i = 0
                    while i < 5 do
                        i = i + 1
                        if i == 3 then
                            os.execute("id")
                        end
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    assert len(diags) == 1

    # Default loop_bound=2 cannot reach iteration 3 -> MUST keep alert as UNKNOWN, never PRUNED_UNSAT
    refined_b2 = refine_diagnostics_with_smt(prog, diags, loop_bound=2)
    assert len(refined_b2.kept) == 1
    assert refined_b2.pruned == []
    assert refined_b2.kept[0].smt_status == "UNKNOWN"

    # With loop_bound=4, iteration 3 is reached and proven SAT
    refined_b4 = refine_diagnostics_with_smt(prog, diags, loop_bound=4)
    assert len(refined_b4.kept) == 1
    assert refined_b4.kept[0].smt_status == "VERIFIED_SAT_MODEL"


def test_p1_closure_mutating_outer_local_across_call_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "closure_mut": """
                local M = {}
                function M.func(input, env)
                    local armed = false
                    local function arm()
                        armed = true
                    end
                    arm()
                    if armed then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    assert len(diags) == 1

    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []
    assert refined.kept[0].smt_status == "VERIFIED_SAT_MODEL"


def test_p1_inner_local_shadowing_does_not_overwrite_outer() -> None:
    prog = load_program_from_sources(
        {
            "shadow": """
                local M = {}
                function M.func(cond, env)
                    local ok = true
                    if cond then
                        local ok = false
                    end
                    if ok then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    assert len(diags) == 1

    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []
    assert refined.kept[0].smt_status == "VERIFIED_SAT_MODEL"


def test_p1_large_int_precision_and_non_finite_1e999(tmp_path: Path) -> None:
    # 1. Exact 64-bit integer precision: 9007199254740992 ~= 9007199254740993
    prog = load_program_from_sources(
        {
            "bigint": """
                local M = {}
                function M.func(input, env)
                    local a = 9007199254740992
                    local b = 9007199254740993
                    if a ~= b then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.kept[0].smt_status == "VERIFIED_SAT_MODEL"

    # 2. Non-finite float `1e999` must not raise Z3Exception and must keep alert
    inf_file = tmp_path / "inf_test.lua"
    inf_file.write_text(
        """
        local M = {}
        function M.func(input, env)
            local big = 1e999
            if big > 0 then
                os.execute("id")
            end
        end
        return M
        """,
        encoding="utf-8",
    )
    runner = CliRunner()
    res = runner.invoke(
        app, ["scan", str(inf_file), "--smt", "--format", "json", "--fail-on-violation"]
    )
    assert res.exit_code == 1
    data = json.loads(res.stdout)
    assert data["summary"]["privacy_status"] == "OFFLINE_VIOLATION"
    assert any(d["rule_id"] == "PRIV_EXEC" for d in data["diagnostics"])


def test_p1_syntax_error_blocks_ci_with_incomplete_scan(tmp_path: Path) -> None:
    broken = tmp_path / "broken.lua"
    broken.write_text("local function bad(\n  os.execute('id')\nend", encoding="utf-8")

    runner = CliRunner()
    res = runner.invoke(
        app, ["scan", str(broken), "--format", "json", "--fail-on-violation"]
    )
    assert res.exit_code == 2
    data = json.loads(res.stdout)
    assert data["summary"]["privacy_status"] == "INCOMPLETE_SCAN"
    assert data["summary"]["offline_verified"] is False
    assert data["summary"]["complete"] is False
    assert len(data["summary"]["incomplete_reasons"]) >= 1


def test_p1_deep_80_call_chain_converges_and_non_convergence_flagged() -> None:
    # Build an 80-deep call chain: M.func -> f1 -> f2 -> ... -> f80 -> os.execute(x)
    lines = ["local M = {}"]
    lines.append('local function f80(x) os.execute("echo " .. x) end')
    for i in range(79, 0, -1):
        lines.append(f"local function f{i}(x) return f{i + 1}(x) end")
    lines.append("function M.func(input, env) return f1(input) end")
    lines.append("return M")
    code = "\n".join(lines)

    prog = load_program_from_sources({"deep": code})
    pts = analyze_points_to(prog)
    assert pts.converged is True
    taint_res = analyze_taint(pts)
    assert taint_res.converged is True
    assert not taint_res.offline_verified
    assert any(d.rule_id == "PRIV_EXEC" and "INPUT" in d.tags for d in taint_res.diagnostics)

    # Artificially tiny budget must flag converged=False on taint propagation
    taint_small = analyze_taint(pts, max_iterations=2)
    assert taint_small.converged is False
    assert taint_small.offline_verified is False


# ===========================================================================
# Other Reproduced Findings Regressions
# ===========================================================================


def test_other_connect_local_function_var_detected_in_hotpath() -> None:
    prog = load_program_from_sources(
        {
            "local_cb": """
                local M = {}
                function M.init(env)
                    local function on_commit(ctx)
                        io.open("/tmp/slow.txt", "r")
                    end
                    env.engine.context.commit_notifier:connect(on_commit)
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_hotpath(pts)
    assert any(d.rule_id == "PERF_HOTPATH_IO" and d.severity is Severity.HIGH for d in diags)


def test_other_init_nullable_env_field_propagates_to_func() -> None:
    prog = load_program_from_sources(
        {
            "init_nil": """
                local M = {}
                function M.init(env)
                    env.fh = io.open("/tmp/missing.txt", "r")
                end
                function M.func(input, env)
                    return env.fh:read("*a")
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_nil(pts)
    assert any(d.rule_id == "NIL_CALL" and "io.open" in d.message for d in diags)


def test_other_hotpath_reset_cache_to_nil_not_exempted() -> None:
    prog = load_program_from_sources(
        {
            "bad_lazy": """
                local M = {}
                function M.func(input, env)
                    if not env.cache then
                        io.open("/tmp/dict.txt", "r")
                        env.cache = nil
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_hotpath(pts)
    assert any(d.rule_id == "PERF_HOTPATH_IO" and d.severity is Severity.HIGH for d in diags)
    assert not any(d.rule_id == "PERF_LAZY_LOAD_EXEMPT" for d in diags)


def test_other_rich_markup_escape_markdown_pruned_and_missing_rules(tmp_path: Path) -> None:
    # 1. Rich `--verbose` must not crash on bracketed Lua comments like `-- [bold] [foo]`
    bracket_file = tmp_path / "brackets.lua"
    bracket_file.write_text(
        """
        local M = {}
        function M.func(input, env)
            -- [unclosed markup tag] [bold]
            os.execute("id")
        end
        return M
        """,
        encoding="utf-8",
    )
    runner = CliRunner()
    res_rich = runner.invoke(app, ["scan", str(bracket_file), "--verbose"])
    assert res_rich.exit_code == 0
    assert "PRIV_EXEC" in res_rich.stdout

    # 2. Markdown must still render `Pruned Infeasible Paths` even when all diagnostics are pruned
    prog = load_program_from_sources(
        {
            "all_pruned": """
                local M = {}
                function M.func(flag, env)
                    if flag then
                        if not flag then
                            os.execute("id")
                        end
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    refined = refine_diagnostics_with_smt(prog, diags)
    assert refined.kept == []
    assert len(refined.pruned) == 1

    report = ScanReport(
        target="all_pruned.lua",
        modules_count=1,
        functions_count=len(prog.functions),
        offline_verified=True,
        diagnostics=refined.kept,
        pruned_diagnostics=refined.pruned,
        smt_enabled=True,
        smt_stats=refined.stats,
    )
    md = render_markdown(report)
    assert "Pruned Infeasible Paths" in md
    assert "PRIV_EXEC" in md

    # Also verify Rich renders cleanly on empty-kept report
    console = Console(record=True, width=120)
    render_rich(report, console, verbose=True)
    assert "OFFLINE_VERIFIED" in console.export_text()

    # 3. Explicit missing `--rules` path must raise / exit non-zero (never silently fallback)
    missing_rules = tmp_path / "does_not_exist.yaml"
    try:
        load_rules(missing_rules)
        raise AssertionError("Expected FileNotFoundError for missing explicit rules path")
    except FileNotFoundError:
        pass

    res_rules = runner.invoke(app, ["scan", str(bracket_file), "--rules", str(missing_rules)])
    assert res_rules.exit_code == 2


# ===========================================================================
# Round-2 Audit Regressions (7 P1 + 2 Literals + 2 Extended Findings)
# ===========================================================================


def test_r2_p1_goto_degraded_control_flow_blocks_ci_and_smt_prune(tmp_path: Path) -> None:
    goto_file = tmp_path / "with_goto.lua"
    goto_file.write_text(
        """
        local M = {}
        function M.func(input, env)
            if true then goto run end
            if false then
                ::run::
                os.execute("id")
            end
        end
        return M
        """,
        encoding="utf-8",
    )
    runner = CliRunner()
    res = runner.invoke(
        app, ["scan", str(goto_file), "--smt", "--format", "json", "--fail-on-violation"]
    )
    assert res.exit_code == 2
    data = json.loads(res.stdout)
    assert data["summary"]["privacy_status"] == "INCOMPLETE_SCAN"
    assert data["summary"]["offline_verified"] is False
    assert data["smt"]["pruned_unsat"] == 0
    assert any(d["rule_id"] == "PRIV_EXEC" for d in data["diagnostics"])


def test_r2_p1_loop_reentry_target_inside_loop_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "reentry": """
                local M = {}
                function M.func(input, env)
                    local armed = false
                    local i = 0
                    while i < 5 do
                        if armed then
                            os.execute("id")
                        end
                        armed = true
                        i = i + 1
                    end
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_taint(pts).diagnostics
    assert len(diags) == 1

    refined = refine_diagnostics_with_smt(prog, diags, loop_bound=2)
    assert len(refined.kept) == 1
    assert refined.pruned == []


def test_r2_p1_lua_arithmetic_string_coercion_and_overflow_not_pruned() -> None:
    # 1. String-to-number coercion `"1" + 1 == 2`
    prog1 = load_program_from_sources(
        {
            "coerce": """
                local M = {}
                function M.func(input, env)
                    local x = "1" + 1
                    if x == 2 then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags1 = analyze_taint(analyze_points_to(prog1)).diagnostics
    ref1 = refine_diagnostics_with_smt(prog1, diags1)
    assert len(ref1.kept) == 1 and ref1.pruned == []

    # 2. 64-bit signed integer wraparound `9223372036854775807 + 1 < 0`
    prog2 = load_program_from_sources(
        {
            "wrap": """
                local M = {}
                function M.func(input, env)
                    local x = 9223372036854775807 + 1
                    if x < 0 then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags2 = analyze_taint(analyze_points_to(prog2)).diagnostics
    ref2 = refine_diagnostics_with_smt(prog2, diags2)
    assert len(ref2.kept) == 1 and ref2.pruned == []


def test_r2_p1_numeric_for_negative_and_dynamic_step_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "neg_for": """
                local M = {}
                function M.func(step, env)
                    for i = 10, 1, -1 do
                        os.execute("id")
                    end
                    for j = 10, 1, step do
                        io.popen("uname")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 2
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 2
    assert refined.pruned == []


def test_r2_p1_metamethod_lt_len_concat_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "meta_ops": """
                local M = {}
                function M.func(input, env)
                    local t = setmetatable({}, {
                        __lt = function() return true end,
                        __len = function() return false end,
                        __concat = function() return nil end,
                    })
                    if t < 10 then
                        os.execute("id")
                    end
                    if not (#t) then
                        os.execute("id")
                    end
                    if (t .. "a") == nil then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 3
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 3
    assert refined.pruned == []


def test_r2_p1_smt_distinguishes_same_name_local_global_and_upvalue() -> None:
    prog = load_program_from_sources(
        {
            "scopes": """
                local M = {}
                function M.func(input, env)
                    local before = g_flag
                    local g_flag = false
                    if before then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 1
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []


def test_r2_p1_closure_shares_points_to_with_enclosing_function_local() -> None:
    prog = load_program_from_sources(
        {
            "nested_closure": """
                local M = {}
                function M.init(env)
                    local function do_io()
                        io.open("/tmp/nested.txt", "r")
                    end
                    env.engine.context.commit_notifier:connect(function(ctx)
                        do_io()
                    end)
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    diags = analyze_hotpath(pts)
    assert any(d.rule_id == "PERF_HOTPATH_IO" and d.severity is Severity.HIGH for d in diags)


def test_r2_literal_decimal_escape_065_and_hex_float_overflow_0x1p1024(tmp_path: Path) -> None:
    # 1. Decimal escape `\065` equals `"A"`
    prog = load_program_from_sources(
        {
            "esc": r"""
                local M = {}
                function M.func(input, env)
                    if "\065" == "A" then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1 and refined.pruned == []

    # 2. Hex float overflow `0x1p1024` must not crash IR builder or SMT refiner
    hex_file = tmp_path / "hex_overflow.lua"
    hex_file.write_text(
        """
        local M = {}
        function M.func(input, env)
            local x = 0x1p1024
            if x > 0 then
                os.execute("id")
            end
        end
        return M
        """,
        encoding="utf-8",
    )
    runner = CliRunner()
    for extra in ([], ["--smt"]):
        res = runner.invoke(
            app, ["scan", str(hex_file), *extra, "--format", "json", "--fail-on-violation"]
        )
        assert res.exit_code == 1
        data = json.loads(res.stdout)
        assert data["summary"]["privacy_status"] == "OFFLINE_VIOLATION"


def test_r2_hotpath_var_nil_or_dead_branch_cache_not_exempted() -> None:
    prog = load_program_from_sources(
        {
            "bad_lazy_2": """
                local M = {}
                function M.func(input, env)
                    if not env.c1 then
                        io.open("/tmp/a.txt", "r")
                        local v = nil
                        env.c1 = v
                    end
                    if not env.c2 then
                        io.open("/tmp/b.txt", "r")
                        if false then
                            env.c2 = true
                        end
                    end
                end
                return M
            """
        }
    )
    diags = analyze_hotpath(analyze_points_to(prog))
    high_hits = [d for d in diags if d.rule_id == "PERF_HOTPATH_IO" and d.severity is Severity.HIGH]
    assert len(high_hits) == 2
    assert not any(d.rule_id == "PERF_LAZY_LOAD_EXEMPT" for d in diags)


def test_r2_init_non_nil_overwrite_clears_nullable_field() -> None:
    prog = load_program_from_sources(
        {
            "init_overwrite": """
                local M = {}
                function M.init(env)
                    env.fh = io.open("/tmp/maybe.txt", "r")
                    env.fh = { ok = true }
                end
                function M.func(input, env)
                    return env.fh.ok
                end
                return M
            """
        }
    )
    diags = analyze_nil(analyze_points_to(prog))
    assert diags == []


# ===========================================================================
# Round-3 Audit Regressions (5 P1 + 2 Literals + 1 Hot-Path Kill)
# ===========================================================================


def test_r3_p1_path_budget_exhaustion_keeps_alert_as_unknown() -> None:
    # 4 sequential `if` diamonds -> 16 paths to target; make a tiny budget max_paths=2
    # where early paths are UNSAT but remaining paths on stack are feasible.
    prog = load_program_from_sources(
        {
            "budget": """
                local M = {}
                function M.func(a, b, c, d, env)
                    local ok = false
                    if a then ok = false end
                    if b then ok = false end
                    if c then ok = false end
                    if d then ok = true end
                    if ok then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 1

    # With max_paths=2, the 2 enumerated paths may be UNSAT, but stack still has unexplored paths -> MUST NOT prune
    refined = refine_diagnostics_with_smt(prog, diags, max_paths=2)
    assert len(refined.kept) == 1
    assert refined.pruned == []


def test_r3_p1_generic_for_false_key_does_not_terminate_loop() -> None:
    prog = load_program_from_sources(
        {
            "for_false": """
                local M = {}
                function M.func(iter_fn, env)
                    for k in iter_fn do
                        if k == false then
                            os.execute("id")
                        end
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 1
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []


def test_r3_p1_field_read_index_metamethod_side_effect_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "index_side_effect": """
                local M = {}
                function M.func(input, env)
                    local armed = false
                    local t = setmetatable({}, {
                        __index = function()
                            armed = true
                            return 1
                        end,
                    })
                    local _ = t.trigger
                    if armed then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 1
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []


def test_r3_p1_float_arithmetic_0_1_plus_0_2_neq_0_3_not_pruned() -> None:
    prog = load_program_from_sources(
        {
            "ieee754": """
                local M = {}
                function M.func(input, env)
                    if 0.1 + 0.2 ~= 0.3 then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 1
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 1
    assert refined.pruned == []


def test_r3_p1_top_level_closure_captured_shadowed_binding_not_missed() -> None:
    prog = load_program_from_sources(
        {
            "top_shadow": """
                local function worker()
                    io.open("/tmp/hidden.txt", "r")
                end
                local M = {}
                function M.func(input, env)
                    worker()
                end
                -- Shadow `worker` at module top-level AFTER M.func captured the earlier binding
                local function worker()
                    return nil
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    perf_diags = analyze_hotpath(pts)
    assert any(d.rule_id == "PERF_HOTPATH_IO" and d.severity is Severity.HIGH for d in perf_diags)


def test_r3_literal_hex_int64_wrap_and_decimal_overflow_to_float() -> None:
    prog = load_program_from_sources(
        {
            "num_lits": """
                local M = {}
                function M.func(input, env)
                    if 0xffffffffffffffff == -1 then
                        os.execute("id")
                    end
                    if 0x10000000000000000 == 0 then
                        os.execute("id")
                    end
                    if 9223372036854775808 == 9223372036854775808.0 then
                        os.execute("id")
                    end
                end
                return M
            """
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 3
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 3
    assert refined.pruned == []


def test_r3_literal_utf8_byte_escapes_and_long_string_crlf() -> None:
    prog = load_program_from_sources(
        {
            "str_lits": (
                'local M = {}\n'
                'function M.func(input, env)\n'
                '    if "\\228\\184\\173" == "中" then\n'
                '        os.execute("id")\n'
                '    end\n'
                '    if "\\xe4\\xb8\\xad" == "中" then\n'
                '        os.execute("id")\n'
                '    end\n'
                '    if [[a\r\nb]] == "a\\nb" then\n'
                '        os.execute("id")\n'
                '    end\n'
                'end\n'
                'return M\n'
            )
        }
    )
    diags = analyze_taint(analyze_points_to(prog)).diagnostics
    assert len(diags) == 3
    refined = refine_diagnostics_with_smt(prog, diags)
    assert len(refined.kept) == 3
    assert refined.pruned == []


def test_r3_hotpath_cache_populated_then_reset_to_nil_not_exempted() -> None:
    prog = load_program_from_sources(
        {
            "fill_then_reset": """
                local M = {}
                function M.func(input, env)
                    if not env.cache then
                        io.open("/tmp/dict.txt", "r")
                        env.cache = { loaded = true }
                        env.cache = nil
                    end
                end
                return M
            """
        }
    )
    diags = analyze_hotpath(analyze_points_to(prog))
    assert any(d.rule_id == "PERF_HOTPATH_IO" and d.severity is Severity.HIGH for d in diags)
    assert not any(d.rule_id == "PERF_LAZY_LOAD_EXEMPT" for d in diags)


@pytest.mark.parametrize(
    ("condition", "reachable"),
    [
        (r'"\xE9" ~= "é"'.encode(), True),
        (b'"\xe9" == "\\xE9"', True),
        (r'"\xC3\xA9" ~= "é"'.encode(), False),
        (br'"\u{41}" == "A"', True),
        (r'"\u{62fc}\u{97f3}" ~= "拼音"'.encode(), False),
        (r'"\u{1F600}" == "😀"'.encode(), True),
        (br'"\u{7fffffff}" == "\xFD\xBF\xBF\xBF\xBF\xBF"', True),
        (br'"a\z   b" ~= "ab"', False),
        (br'[[\u{41}]] ~= "A"', True),
        (b'[[one\n\rtwo]] == "one\\ntwo"', True),
        (b'"one\\\n\rtwo" == "one\\ntwo"', True),
    ],
)
def test_lua_string_bytes_and_newlines_in_ci_gate(
    tmp_path: Path, condition: bytes, reachable: bool
) -> None:
    target = tmp_path / "byte_comparison.lua"
    target.write_bytes(b'if ' + condition + b' then load("return 1") end\n')

    result = CliRunner().invoke(
        app, ["scan", str(target), "--smt", "--format", "json", "--fail-on-violation"]
    )
    assert result.exit_code == (1 if reachable else 0)
    report = json.loads(result.stdout)
    if reachable:
        assert report["summary"]["privacy_status"] == "OFFLINE_VIOLATION"
        assert [d["rule_id"] for d in report["diagnostics"]] == ["PRIV_DYNAMIC_EXEC"]
        assert report["pruned_diagnostics"] == []
    else:
        assert report["summary"]["privacy_status"] == "OFFLINE_VERIFIED"
        assert report["diagnostics"] == []
        assert [d["smt_status"] for d in report["pruned_diagnostics"]] == ["PRUNED_UNSAT"]


def test_local_call_initializer_uses_previous_callee_binding(tmp_path: Path) -> None:
    target = tmp_path / "shadow_initializer.lua"
    target.write_text(
        """
        local function factory() return load end
        local factory = factory()
        factory("return 1")
        """,
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app, ["scan", str(target), "--format", "json", "--fail-on-violation"]
    )
    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["summary"]["privacy_status"] == "OFFLINE_VIOLATION"
    assert [d["rule_id"] for d in report["diagnostics"]] == ["PRIV_DYNAMIC_EXEC"]


def test_shadowed_bare_module_export_uses_returned_function(tmp_path: Path) -> None:
    target = tmp_path / "shadow_export.lua"
    target.write_text(
        """
        local function plugin(input, env) end
        local function plugin(input, env)
            io.open("review-fixture.txt", "r")
        end
        return plugin
        """,
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app, ["scan", str(target), "--format", "json", "--fail-on-violation"]
    )
    assert result.exit_code == 1
    report = json.loads(result.stdout)
    finding, = report["diagnostics"]
    assert finding["rule_id"] == "PERF_HOTPATH_IO"
    assert finding["function"].endswith("::plugin#2")


@pytest.mark.parametrize(
    ("body", "lazy"),
    [
        (
            """
            if not env.cache then
                io.open("review-fixture.txt", "r")
                env.cache = {}
            end
            env.cache = nil
            """,
            False,
        ),
        (
            """
            if env.cache then
                io.open("review-fixture.txt", "r")
                env.cache = {}
            end
            """,
            False,
        ),
        (
            """
            env.cache = nil
            if not env.cache then
                io.open("review-fixture.txt", "r")
                env.cache = {}
            end
            """,
            False,
        ),
        (
            """
            local function read_once(env)
                if not env.cache then
                    io.open("review-fixture.txt", "r")
                    env.cache = {}
                end
            end
            read_once(env)
            env.cache = nil
            """,
            False,
        ),
        (
            """
            if env.cache == nil then
                env.cache = {}
                io.open("review-fixture.txt", "r")
            end
            """,
            True,
        ),
    ],
)
def test_cache_guard_must_disable_io_on_next_invocation(
    tmp_path: Path, body: str, lazy: bool
) -> None:
    target = tmp_path / "cache.lua"
    initial_cache = "" if lazy else "env.cache = {}"
    target.write_text(
        f"""
        local M = {{}}
        function M.init(env) {initial_cache} end
        function M.func(input, env)
            {body}
        end
        return M
        """,
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        app, ["scan", str(target), "--format", "json", "--fail-on-violation"]
    )
    assert result.exit_code == (0 if lazy else 1)
    finding, = json.loads(result.stdout)["diagnostics"]
    assert finding["rule_id"] == ("PERF_LAZY_LOAD_EXEMPT" if lazy else "PERF_HOTPATH_IO")

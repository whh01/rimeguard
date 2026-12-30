"""Offline reductions plus full comparisons when the pinned corpora are installed."""

import json
from pathlib import Path
from runpy import run_path

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources

ROOT = Path(__file__).resolve().parents[1]
EVAL = run_path(str(ROOT / "scripts/evaluate.py"))


def nil_sites(source):
    program = load_program_from_sources({"case": source})
    return {(d.line, d.rule_id) for d in analyze_nil(analyze_points_to(program))}


def test_dynamic_pattern_can_fail():
    sites = nil_sites("""local M = {}
function M.func(input, env)
    local text = env.engine.context:get_commit_text()
    local _, last = text:find(input)
    return text:sub(last + 1)
end
return M""")
    assert (5, "NIL_OP") in sites


def test_wrapped_open_can_fail():
    sites = nil_sites("""local function open(name)
    local file
    if name then file = io.open(name) end
    return file, function() end
end
return function(input)
    local file, close = open(input)
    return file:lines()
end""")
    assert (8, "NIL_CALL") in sites


def test_hex_capture_converts_to_number():
    sites = nil_sites("""return function(input)
    local hex = input:match("(%x+)")
    if hex then
        local n = tonumber(hex, 16)
        return n + 1
    end
end""")
    assert (5, "NIL_OP") not in sites


def test_reviewed_site_inventory():
    reviewed = EVAL["REVIEWED_SITES"]
    assert sum(len(p) + len(n) for p, n in reviewed.values()) == 202
    for positive, negative in reviewed.values():
        assert positive and negative and positive.isdisjoint(negative)
        assert all(line > 0 and col > 0 for _, line, col, _ in positive | negative)


@pytest.mark.parametrize("name,target", EVAL["CORPORA"][:2])
def test_real_review_regressions(name, target):
    if not target.is_dir():
        pytest.skip("Optional real corpus absent, see docs/EVALUATION.md")
    snapshot = json.loads((ROOT / "docs/eval_results.json").read_text("utf-8"))["corpora"][name]
    digest = EVAL["_corpus_metadata"](target)["lua_sha256"]
    if digest != snapshot["lua_sha256"]:
        pytest.skip("Different local revision, pinned labels do not apply")
    positive, negative = EVAL["REVIEWED_SITES"][digest]
    for config in EVAL["ABLATION_CONFIGS"]:
        if config.name not in {"no_smt", "full_smt"}:
            continue
        actual = EVAL["run_single"](
            target, config,
            absent_optional_modules=frozenset(snapshot["runs"][config.name]["assumed_absent"]),
        )
        assert not actual["incomplete_reasons"]
        score = EVAL["score_reviewed_sites"](actual, digest)
        assert not score["fn_items"], (config.name, score["fn_items"])
        assert not score["fp_items"], (config.name, score["fp_items"])
        assert score["unreviewed_predictions"] == 0
        assert (score["tp"], score["tn"]) == (len(positive), len(negative))


@pytest.mark.skipif(not (ROOT / "docs/eval_results.json").exists(), reason="No snapshot in sdist")
def test_snapshot_scores_match_the_reviewed_labels():
    """Keep all reviewed cases checkable in CI without distributing the Lua trees."""
    snapshot = json.loads((ROOT / "docs/eval_results.json").read_text("utf-8"))
    assert set(snapshot["corpora"]) == {name for name, _ in EVAL["CORPORA"]}
    for name, data in snapshot["corpora"].items():
        digest = data["lua_sha256"]
        if digest not in EVAL["REVIEWED_SITES"]:
            assert "reviewed_sites" not in data
            continue
        positive, negative = EVAL["REVIEWED_SITES"][digest]
        assert positive == set(map(tuple, data["reviewed_sites"]["positive"]))
        assert negative == set(map(tuple, data["reviewed_sites"]["negative"]))
        for run in data["runs"].values():
            score = EVAL["score_reviewed_sites"](run, digest)
            assert json.loads(json.dumps(score)) == run["reviewed_score"], name
            if run["config"] in {"no_smt", "full_smt"}:
                assert not score["fn_items"] and not score["fp_items"]
                assert score["unreviewed_predictions"] == 0


@pytest.mark.parametrize("call", ["input:find(pattern)", "string.find(input, pattern, 1, true)"])
def test_dynamic_find_guards_and_overwrites(call):
    prefix = f"return function(input, pattern) local start, last = {call}\n"
    assert (2, "NIL_OP") in nil_sites(prefix + "return last + 1 end")
    assert not nil_sites(prefix + "if not start then return end return last + 1 end")
    assert not nil_sites(prefix + "if last ~= nil then return start + 1 end end")
    assert (2, "NIL_OP") in nil_sites(prefix + "last = nil if start then return last + 1 end end")


def test_wrapped_open_across_modules_and_return_positions():
    program = load_program_from_sources({
        "caller": """local lib = require("lib")
return function(name)
    local good, file = lib.open(name)
    good:close()
    file:read()
    if file then file:close() end
end""",
        "lib": """local function inner(path)
    local h = io.open(path)
    return h
end
local M = {}
function M.open(path)
    local handle = inner(path)
    return {}, handle
end
return M""",
    })
    diagnostics = analyze_nil(analyze_points_to(program))
    assert [(d.file, d.line, d.rule_id) for d in diagnostics] == [("caller.lua", 5, "NIL_CALL")]


def test_wrapped_open_guarded_or_overwritten():
    for action in ("assert(f)", "f = {}", "if not f then error('missing') return {} end"):
        assert not nil_sites(f"""local function open(path)
    local f = io.open(path)
    {action}
    return f
end
return function(path) return open(path):read() end""")


@pytest.mark.parametrize("expr", [
    'tonumber(hex, 10)', 'tonumber(hex, base)', 'tonumber(hex)',
    'tonumber(input:match("(%x+)"), 16)', 'tonumber(input:match("(%x*)"), 16)',
])
def test_incompatible_or_unchecked_conversion(expr):
    assert (3, "NIL_OP") in nil_sites(f"""return function(input, base)
    local hex = input:match("(%x+)")
    if hex then return {expr} + 1 end
end""")


def test_match_contract_and_iterator_boundaries():
    assert not nil_sites('return function(s) return s:match("^%s*(.-)%s*$"):lower() end')
    assert nil_sites('return function(s) return s:match("^%s*(.-)%s*$", 9):lower() end')
    assert nil_sites('return function(s) return s:match("^%s*(.+)%s*$"):lower() end')
    for pattern, unsafe in [("%d", False), ("%d+", False), ("%d*", True), ("%a", True)]:
        source = f'return function(s) for d in s:gmatch("{pattern}") do print(tonumber(d)+1) end end'
        assert bool(nil_sites(source)) == unsafe


def test_paired_capture_guard_survives_short_circuit():
    source = """return function(s)
    local first, second = s:match("(%d+):(%d*)")
    local valid = first ~= nil and #second < 10
    if valid then return second:sub(1, 2) end
end"""
    assert not nil_sites(source)
    assert nil_sites(source.replace("if valid", "second = nil if valid"))


@pytest.mark.parametrize("action", [
    "local c = ctx.composition if c:empty() then return end return c:back().text",
    "if ctx.composition and not ctx.composition:empty() then return ctx.composition:back().text end",
    "if not ctx or ctx.composition:back() == nil then return end return ctx.composition:back().text",
])
def test_composition_guards(action):
    assert not nil_sites(f"return function(ctx) {action} end")


@pytest.mark.parametrize("action", [
    "return other.composition:back().text",
    "ctx = other return ctx.composition:back().text",
    "ctx.composition = other return ctx.composition:back().text",
    "ctx:clear() return ctx.composition:back().text",
    "local c = ctx.composition c:pop_back() return c:back().text",
])
def test_composition_guards_expire(action):
    assert (3, "NIL_DEREF") in nil_sites(f"""return function(ctx, other)
    if ctx.composition:empty() then return end
    {action}
end""")


def test_correlated_locals_require_all_truthy_paths_and_no_reassignment():
    source = """return function(ready, other)
    local a, b
    if ready then a = {} b = {} end
    if a and other then b.x = 1 end
    if ready then b.x = 2 end
end"""
    assert not nil_sites(source)
    assert nil_sites(source.replace("if a", "b = nil if a"))
    assert nil_sites(source.replace("if a", "if other then a = {} end if a"))
    assert nil_sites(source.replace("if a", "ready = other if a"))


def test_init_keeps_wrapped_handle_nullable_across_lifecycle():
    source = """local M = {}
local function open() return io.open("file") end
function M.init(env) env.handle = open() end
function M.func(input, seg, env)
    return env.handle:read()
end
return M"""
    assert (5, "NIL_CALL") in nil_sites(source)
    assert not nil_sites(source.replace("return env.handle", "if not env.handle then return end return env.handle"))


def test_recursion_and_multiple_call_targets_keep_nullable_slot():
    source = """local function open(path)
    local file
    if path then file = io.open(path) else file = open("default") end
    return file
end
return function(input)
    local choose = input and open or function() return {} end
    local f = choose(input)
    return f:read()
end"""
    assert (9, "NIL_CALL") in nil_sites(source)


def test_loop_pair_and_conditional_reinitialization():
    source = """return function(entries)
    local a, b
    for _, entry in ipairs(entries) do
        if entry then a = {} b = {} end
    end
    if not a or (#a == 0 and #b == 0) then return end
    return #a + #b
end"""
    assert not nil_sites(source)
    assert nil_sites(source.replace("b = {}", "if entry.ok then b = {} end"))


def test_rebound_library_and_unproven_prefix_keep_warnings():
    assert nil_sites('string.match = custom return input:match("^%s*(.-)%s*$"):lower()')
    assert nil_sites('''local hex = input:match(prefix .. "(%x+)")
if hex then return tonumber(hex, 16) + 1 end''')
    assert nil_sites('''local hex = input:match("(%x+)")
if hex then hex = other return tonumber(hex, 16) + 1 end''')


def test_generic_loop_can_finish_before_unguarded_read():
    source = """return function(items)
    for _, item in ipairs(items) do print(item) end
    local f = io.open("missing")
    return f:read()
end"""
    assert (4, "NIL_CALL") in nil_sites(source)


def test_exported_configuration_can_change_before_callback():
    source = """local M = {path = nil}
for _, name in ipairs(names) do
    M[name] = function()
        if M.path then
            local f = io.open(M.path)
            f:write("log")
        end
    end
end
return M"""
    assert (6, "NIL_CALL") in nil_sites(source)
    assert not nil_sites(source.replace('f:write("log")', 'if f then f:write("log") end'))


def test_additional_reviews_are_complete_and_disjoint():
    reviews = EVAL["PREDICTION_REVIEW"]
    for key, prefix, count, positives, previous in (
        ("ICE_HASH", "I", 7, 3, (5, 29)),
        ("WANXIANG_HASH", "W", 72, 18, (10, 79)),
    ):
        digest = EVAL[key]
        records = reviews[digest]
        assert len(records) == count
        assert {r["id"] for r in records} == {f"{prefix}{i+1}" for i in range(count)}
        assert all(r["reason"].strip() and type(r["expected"]) is bool for r in records)
        assert sum(r["expected"] for r in records) == positives
        added = {tuple(r["site"]) for r in records}
        assert len(added) == count
        positive, negative = EVAL["REVIEWED_SITES"][digest]
        assert (len(positive - added), len(negative - added)) == previous
        for row in records:
            assert tuple(row["site"]) in (positive if row["expected"] else negative)


def test_fixed_width_cut_can_leave_a_separator_after_short_years():
    source = """return function(year)
    local label = tostring(year) .. "-08-21 12:00"
    local prefix = label:sub(1, 10)
    local date = prefix:match("(%d+%-%d+%-%d+)$")
    return date:gsub("%-", "")
end"""
    assert (5, "NIL_CALL") in nil_sites(source)
    assert not nil_sites(source.replace("return date:", "if not date then return end return date:"))


def test_displayed_reviews_match_the_scored_locations():
    table = (ROOT / "docs/PREDICTION_REVIEW.md").read_text("utf-8")
    for records in EVAL["PREDICTION_REVIEW"].values():
        for row in records:
            path, line, column, rule = row["site"]
            decision = "保留" if row["expected"] else "排除"
            site = f"{path}:{line}:{column}"
            assert f"| {row['id']} | `{site}` | `{rule}` | {decision} |" in table

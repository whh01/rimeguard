"""Rime notifier callbacks may repeat a match on unchanged context input."""

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.analysis.repeated_matches import repeated_matches

_SOURCE = """
local M = {}
local function escape(s)
    if s then return s:gsub("x", "y") end
    return ""
end
function M.init(env)
    local key = env.engine.schema.config:get_string("trigger") or "!"
    env.suffix = escape(key)
    env.connection = env.engine.context.select_notifier:connect(function(ctx)
        local input = ctx.input
        local code = input:match("^(.-)" .. env.suffix)
        if not code or #code == 0 then return end
        local edit = ctx:get_preedit()
        local again = ctx.input:match("^(.-)" .. env.suffix)
        ctx.input = again .. "!"
    end)
end
return M
"""


def _pts(source):
    return analyze_points_to(load_program_from_sources({"plugin": source}))


def _warnings(pts):
    return [d for d in analyze_nil(pts) if d.rule_id == "NIL_OP" and "again" in d.message]


def test_successful_match_repeated_after_read_only_getter():
    pts = _pts(_SOURCE)
    assert list(repeated_matches(pts).values()) == ["code"]
    assert not _warnings(pts)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("local edit = ctx:get_preedit()", "ctx.input = other"),
        ("local edit = ctx:get_preedit()", "env.suffix = other"),
        ("local edit = ctx:get_preedit()", "if change then alter() end"),
        ("local edit = ctx:get_preedit()", "if change then code = other end"),
        ("local edit = ctx:get_preedit()", "ctx:commit()"),
        ("local edit = ctx:get_preedit()", "ctx = {}"),
        ("local edit = ctx:get_preedit()", "rebound = code"),
        ("local edit = ctx:get_preedit()", "local a,b = ctx:get_preedit()"),
        ("local edit = ctx:get_preedit()", "local a = ctx:get_option('x')"),
        ("local edit = ctx:get_preedit()", "local x = other + 1"),
        ("local edit = ctx:get_preedit()", "while active do tick() end"),
        ("local edit = ctx:get_preedit()", "local n = #unknown"),
        ("env.engine.context.select_notifier", "foreign"),
        ("local again = ctx.input", "local again = edit.text"),
        ('local again = ctx.input:match("^(.-)"', 'local again = ctx.input:match("(.*)"'),
        ("escape(key)", "setmetatable({}, meta)"),
        ("escape(key)", "{}"),
        ("escape(key)", "other"),
        ("escape(key)", "escape(key)\n    object.env = env"),
        ("escape(key)", "escape(key)\n    register(function() key = unknown end)"),
        ("function escape(s)", "function escape(s,t)"),
        ("if s then", "s = other\n    if s then"),
        ('return ""', "return s"),
        ("escape(key)", "escape(key)\n    env[index] = other"),
        ("escape(key)", "escape(key)\n    setmetatable(env, meta)"),
        ("escape(key)", "escape(key)\n    local alias = env\n    alias.suffix = other"),
        ('return s:gsub("x", "y")', "return custom(s)"),
    ],
)
def test_changed_dependencies_stop_the_proof(before, after):
    pts = _pts(_SOURCE.replace(before, after))
    assert not repeated_matches(pts)
    assert _warnings(pts)


def test_separate_guard_and_standard_library_checks():
    assert _warnings(_pts(_SOURCE.replace("if not code or #code == 0 then return end", "")))
    assert _warnings(_pts("string.match = custom\n" + _SOURCE))
    assert _warnings(_pts("string.gsub = custom\n" + _SOURCE))


def test_callback_provenance_and_analysis_completeness():
    pts = _pts(_SOURCE)
    pts.converged = False
    assert not repeated_matches(pts)
    assert not repeated_matches(_pts(_SOURCE.replace("function(ctx)", "function()")))
    assert not repeated_matches(
        _pts(_SOURCE.replace("local code = input:match", "local code = test"))
    )
    assert not repeated_matches(_pts(_SOURCE.replace("end)\nend", "end)\n    return env\nend")))
    assert not repeated_matches(
        _pts(_SOURCE.replace("function(ctx)", "function(ctx) goto missing"))
    )
    assert not repeated_matches(
        _pts(_SOURCE.replace(":connect(function(ctx)", ":connect(external, function(ctx)"))
    )

"""Positive and adversarial tests of CFG and capture contracts."""

import pytest

from rimeguard.analysis.date_contracts import forced_break_headers, rematch_sites, validator_guards
from rimeguard.analysis.nil_ai import NilAbstractInterpreter, _parse_lua_pattern_captures
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _points(source):
    return analyze_points_to(load_program_from_sources({"m": source}, attach_harness=False))


def _guards(source):
    pts = _points(source)
    analysis = NilAbstractInterpreter(pts)
    return list(
        validator_guards(pts, analysis._private_helpers, analysis._rebound_builtins).values()
    )


def test_validator_requires_rejection_on_every_path():
    assert _guards("""
        local function valid(a,b,c)
            a,b,c=tonumber(a),tonumber(b),tonumber(c)
            if not a or not b or not c or c<1 then return false end
            return c<=31
        end
        local x,y,z = tonumber(s),tonumber(t),tonumber(u)
        if not valid(x,y,z) then return end
        return x+y+z
    """) == [{"x", "y", "z"}]


@pytest.mark.parametrize(
    "body",
    [
        "if flag then return true end return x ~= nil",
        "if not x then return 0 end return x",
        "if not x then return '' end return x",
        "x = x or 1 return x",
        "while flag do x = 1 end return x",
        "local function mutate() x=true end mutate() return x",
    ],
)
def test_possible_truthy_return_cannot_prove_non_nil(body):
    assert not _guards(f"""
        local function valid(x) {body} end
        local y=tonumber(s)
        if valid(y) then return y+1 end
    """)


@pytest.mark.parametrize(
    "extra",
    [
        "valid = other",
        "tonumber = function() return 1 end",
        "local function mutate() y = nil end",
    ],
)
def test_mutable_inputs_and_changed_functions_reject_guard(extra):
    assert not _guards(f"""
        local function valid(x) return tonumber(x) ~= nil end
        local y=tonumber(s)
        {extra}
        if valid(y) then return y+1 end
    """)


@pytest.mark.parametrize(
    ("bounds", "condition", "forced"),
    [
        ("2,12,4", "x < y or i == 10", True),
        ("2,12,4", "i == 12", False),
        ("2,12,4", "flag and i == 10", False),
        ("12,2,4", "i == 12", False),
        ("2,n,4", "i == 10", False),
        ("2,12,step", "i == 10", False),
    ],
)
def test_numeric_search_last_iteration(bounds, condition, forced):
    pts = _points(f"""
        local found
        for i={bounds} do
            if {condition} then found=i break end
        end
        return found+1
    """)
    (fn,) = pts.program.functions.values()
    assert bool(forced_break_headers(fn)) == forced


@pytest.mark.parametrize(
    ("outer", "inner", "extra", "safe"),
    [
        ("%d+-%d+-%d+", "(%d+)-(%d+)-(%d+)", "", True),
        ("%d+:%d+", "(%d+):(%d+)", "", True),
        ("%d+:%d+", "(%d+)-(%d+)", "", False),
        ("%d*:%d+", "(%d+):(%d+)", "", False),
        ("%d+:%d+", "(%d+):(%d+)", "s = other", False),
        ("%d+:%d+", "(%d+):(%d+)", "local function mutate() s = nil end", False),
    ],
)
def test_capture_must_imply_split(outer, inner, extra, safe):
    pts = _points(f"""
        local _,s = input:match('^(%S+)%s+({outer})$')
        {extra}
        if s then
            local a,b=s:match('{inner}')
            return a .. b
        end
    """)
    assert bool(rematch_sites(pts, _parse_lua_pattern_captures)) == safe


@pytest.mark.parametrize(
    ("source", "unsafe"),
    [
        ("local x=tonumber(s); if not valid(x) then return end; return x+1", False),
        ("local x=tonumber(s); local ok=valid(x); x=tonumber(t); if ok then return x+1 end", True),
        ("local x; for i=1,8,3 do if flag == 1 or i==7 then x=i break end end; return x+1", False),
        ("local x; for i=1,8,3 do if flag == 1 or i==8 then x=i break end end; return x+1", True),
    ],
)
def test_guard_implications_reach_nil_analysis(source, unsafe):
    from rimeguard.analysis.nil_ai import analyze_nil

    pts = _points("local function valid(n) return tonumber(n) ~= nil end; " + source)
    assert any(d.rule_id == "NIL_OP" for d in analyze_nil(pts)) == unsafe

"""Capture, export and loop reachability affect which Nil uses are safe."""

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _scan(code):
    pts = analyze_points_to(load_program_from_sources({"m": code}))
    assert not pts.program.modules["m"].syntax_error_count
    return [d.rule_id for d in analyze_nil(pts)]


_DEF = "local function bad(arg) return tonumber(arg)+2 end\n"


def test_unread_local_definition_in_a_complete_module():
    assert not _scan(_DEF + "return function() end")
    assert _scan(_DEF + "return function() return tonumber(input)+1 end") == ["NIL_OP"]


@pytest.mark.parametrize(
    "use",
    [
        "return bad",
        "return {run=bad}",
        "f=bad return {}",
        "local x=bad return function(s) x(s) end",
        "return function(s) bad(s) end",
        "notify(bad) return {}",
        "bad('nonsense') return {}",
        "return {bad}",
    ],
)
def test_escaped_local_definitions_keep_diagnostics(use):
    assert _scan(_DEF + use) == ["NIL_OP"]


_LOOP = """
return function(cfg)
    local xs=cfg:get_list("keys")
    local length=xs and xs.size or 0
    for i=0,length-1 do
        consume(xs:get_at(i))
    end
end"""


@pytest.mark.parametrize(
    "code",
    [
        _LOOP,
        _LOOP.replace("0,length-1", "1,length"),
        _LOOP.replace("length-1", "length+1").replace("i=0", "i=2"),
        _LOOP.replace("or 0", "or 1").replace("i=0", "i=1"),
    ],
)
def test_empty_path_never_enters_body(code):
    assert not _scan(code)


@pytest.mark.parametrize(
    "code",
    [
        _LOOP.replace("or 0", "or 1"),
        _LOOP.replace("or 0", "or fallback"),
        _LOOP.replace("length-1", "length"),
        _LOOP.replace("xs.size or 0", "xs.size or read()"),
        _LOOP.replace("xs and", "other and"),
        _LOOP.replace("length-1", "unknown_length"),
        _LOOP.replace("for i", "xs=nil for i"),
        _LOOP.replace("for i", "length=1 for i"),
        _LOOP.replace("for i", "apply(function() xs=nil end) for i"),
        _LOOP.replace("consume(", "xs=nil consume("),
        _LOOP.replace("end\nend", "end\nxs:get_at(1)\nend"),
    ],
)
def test_nullable_loop_receiver_or_exit_stays_visible(code):
    assert "NIL_CALL" in _scan(code)

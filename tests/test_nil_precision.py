"""Regression tests for Lua guards saved as booleans and nullable bitwise inputs."""

import pytest

from rimeguard.analysis.models import Severity
from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _scan(body: str):
    program = load_program_from_sources({"guard": 'local x = os.getenv("FOO")\n' + body})
    return analyze_nil(analyze_points_to(program))


@pytest.mark.parametrize(
    "guard",
    [
        "local ok = x ~= nil; if ok then return #x end",
        "local missing = nil == x; if missing then return end return #x",
        "local ok = nil ~= x; local valid = ok; if valid and ready then return #x end",
        "if not (x == nil) then return #x end",
        "if not (x ~= nil) then return end return #x",
        "local t = {x=x}; local ok = t.x ~= nil; if ok then return #t.x end",
        "local t = {x=x}; local ok = not (t.x == nil); if ok then return #t.x end",
        "if x then if not x then local y = nil return #y end end",
    ],
)
def test_saved_and_inverted_nil_guards(guard):
    assert not _scan(guard)


@pytest.mark.parametrize(
    "body",
    [
        "local ok = x ~= nil; x = nil; if ok then return #x end",
        "local ok = x ~= nil; if ready then x = nil end if ok then return #x end",
        "local ok = x ~= nil; ok = true; if ok then return #x end",
        "local ok = x ~= nil; if ok or ready then return #x end",
        "local t = {x=x}; local ok = t.x ~= nil; t.x = nil; if ok then return #t.x end",
        "local ok = x == nil; if ok then return #x end",
        "local y = nil; local b = false; if b ~= nil and not b then return #y end",
    ],
)
def test_guard_does_not_mask_unsafe_paths(body):
    assert [d.rule_id for d in _scan(body)] == ["NIL_OP"]


@pytest.mark.parametrize("expr", ["~x", "x & 1", "1 | x", "x ~ 1", "x << 1", "1 >> x"])
def test_nullable_bitwise_operands(expr):
    diagnostics = _scan(f"return {expr}")
    assert [(d.rule_id, d.severity, d.span.start_line) for d in diagnostics] == [
        ("NIL_OP", Severity.MEDIUM, 2)
    ]
    assert not _scan(f"if not x then return end return {expr}")

"""Regression checks for implicit _ENV accesses in Lua 5.4."""

import pytest

from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.analysis.smt_refiner import refine_diagnostics_with_smt
from rimeguard.analysis.taint import analyze_taint


@pytest.mark.parametrize(
    "source",
    [
        """
        local calls = 0
        local _ENV = setmetatable({load=load}, {
            __index=function() calls=calls+1; return calls==1 end
        })
        if gate and not gate then load('return 1') end
        """,
        """
        local _ENV = setmetatable({load=load}, {
            __newindex=function() end, __index=function() return true end
        })
        gate = false
        if gate then load('return 1') end
        """,
        """
        local armed
        local _ENV = setmetatable({load=load}, {__newindex=function() armed=true end})
        armed=false
        trigger = 1
        if armed then load('return 1') end
        """,
        """
        local armed
        local _ENV = setmetatable({load=load}, {__index=function() armed=true end})
        armed=false
        local value=trigger
        if armed then load('return 1') end
        """,
    ],
    ids=["varying-read", "ignored-write", "write-callback", "read-callback"],
)
def test_global_metamethods_can_reach_sink(source: str) -> None:
    program = load_program_from_sources({"plugin": source})
    diagnostics = analyze_taint(analyze_points_to(program)).diagnostics
    assert [d.rule_id for d in diagnostics] == ["PRIV_DYNAMIC_EXEC"]
    result = refine_diagnostics_with_smt(program, diagnostics)
    assert result.stats.verified_sat == 1
    assert result.pruned == []


def test_local_snapshot_remains_stable_across_global_lookups() -> None:
    program = load_program_from_sources(
        {"plugin": "local flag=gate; if flag and trigger and not flag then load('') end"}
    )
    diagnostics = analyze_taint(analyze_points_to(program)).diagnostics
    result = refine_diagnostics_with_smt(program, diagnostics)
    assert result.stats.pruned_unsat == 1

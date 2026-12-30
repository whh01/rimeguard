"""A synchronous pcall can inherit the guard on its first captured field read."""

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources

_INLINE = "pcall(function() env.file:close() end)"


def _scan(body: str, *, refine: bool = True):
    module = f"""
        local M = {{}}
        function M.init(env) env.file = io.open("demo") end
        function M.fini(env)
            {body}
        end
        return M
    """
    pts = analyze_points_to(load_program_from_sources({"file": module}))
    return [d for d in analyze_nil(pts, branch_refinement=refine) if d.rule_id == "NIL_CALL"]


@pytest.mark.parametrize(
    "body",
    [
        f"if env.file then {_INLINE} env.file = nil end",
        f"if not env.file then return end {_INLINE}",
        f"if env.file ~= nil then {_INLINE} end",
        f"if nil == env.file then return end {_INLINE}",
    ],
)
def test_synchronous_guarded_inline_read(body):
    assert _scan(body) == []
    assert len(_scan(body, refine=False)) == 1


@pytest.mark.parametrize(
    "body",
    [
        _INLINE,
        f"if not env.file then {_INLINE} end",
        f"if env.other then {_INLINE} end",
        f"if env.file or force then {_INLINE} end",
        f"if env.file then env.file = nil; {_INLINE} end",
        f"if env.file then env[key] = nil; {_INLINE} end",
        f"if env.file then mutate(env); {_INLINE} end",
        f"pcall(setmetatable, env, mt); if env.file then {_INLINE} end",
        f"setmetatable(env, {{__index = lookup}}); if env.file then {_INLINE} end",
        "if env.file then pcall(function() mutate(env); env.file:close() end) end",
        "if env.file then pcall(function() env.file = nil; env.file:close() end) end",
        "if env.file then pcall(function() env.file:close(); mutate(env); env.file:close() end) end",
        "local function f() env.file:close() end; if env.file then pcall(f) end; f()",
        "local function f() env.file:close() end; if env.file then pcall(f) end; saved = f",
        f"local pcall = custom; if env.file then {_INLINE} end",
        f"pcall = custom; if env.file then {_INLINE} end",
        f"_G.pcall = custom; if env.file then {_INLINE} end",
        f"local g = _G; g.pcall = custom; if env.file then {_INLINE} end",
        f'rawset(_G, "pcall", custom); if env.file then {_INLINE} end',
        f"local _ENV = custom; if env.file then {_INLINE} end",
        f"if env.file then {_INLINE} end; {_INLINE}",
    ],
)
def test_unguarded_or_invalidated_read_still_warns(body):
    assert len(_scan(body)) == 1

"""Unit and soundness tests for field-path, chained-guard, and numeric-capture Nil refinements."""

from __future__ import annotations

from rimeguard.analysis.models import Severity
from rimeguard.analysis.nil_ai import _is_guaranteed_decimal_pattern, analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _run_nil(code: str, *, branch_refinement: bool = True):
    prog = load_program_from_sources({"mod": code})
    pts = analyze_points_to(prog)
    return analyze_nil(pts, branch_refinement=branch_refinement)


def test_guaranteed_decimal_pattern_classifier() -> None:
    assert _is_guaranteed_decimal_pattern("[0-9]+")
    assert _is_guaranteed_decimal_pattern("%d+")
    assert _is_guaranteed_decimal_pattern("%d%d%d%d")
    assert _is_guaranteed_decimal_pattern("[+-]?%d+")
    assert _is_guaranteed_decimal_pattern("%-?[0-9]+")
    assert _is_guaranteed_decimal_pattern("%d+%.%d+")
    assert _is_guaranteed_decimal_pattern("[+-]?[0-9]+%.[0-9]+")

    # Unsafe / possibly empty or non-decimal patterns must be rejected
    assert not _is_guaranteed_decimal_pattern("")
    assert not _is_guaranteed_decimal_pattern("%d*")
    assert not _is_guaranteed_decimal_pattern("[0-9]*")
    assert not _is_guaranteed_decimal_pattern("[0-9]?")
    assert not _is_guaranteed_decimal_pattern("[%d%.]+")
    assert not _is_guaranteed_decimal_pattern("[0-9a-f]+")
    assert not _is_guaranteed_decimal_pattern("%d+%.%d*")


def test_field_short_circuit_and_mutable_top_nil_field() -> None:
    code = """
        local M = { manifest = nil, last_check = nil }
        function M.refresh(now)
            if not M.last_check or (M.last_check and now >= M.last_check and now - M.last_check < 1) then
                M.last_check = now
            end
            M.manifest = { documents = {} }
        end
        function M.shard(id)
            local desc = id and M.manifest and M.manifest.documents[id]
            return desc
        end
        return M
    """
    diags = _run_nil(code)
    assert diags == []


def test_mutable_top_nil_field_still_flags_unguarded_deref() -> None:
    code = """
        local M = { manifest = nil }
        function M.refresh()
            M.manifest = { documents = {} }
        end
        function M.shard(id)
            return M.manifest.documents[id]
        end
        return M
    """
    diags = _run_nil(code)
    assert any(d.rule_id == "NIL_DEREF" and d.severity is Severity.MEDIUM for d in diags)


def test_field_mutation_invalidates_prior_branch_guard() -> None:
    code = """
        local M = {}
        function M.init(env)
            env.fh = io.open("demo.txt", "r")
        end
        function M.func(input, seg, env)
            if env.fh then
                env.fh = nil
                return env.fh:read("*a")
            end
        end
        return M
    """
    diags = _run_nil(code)
    assert any(d.rule_id == "NIL_CALL" and d.severity is Severity.HIGH for d in diags)


def test_chained_and_and_or_guards_refine_local_and_field() -> None:
    code = """
        local M = {}
        function M.init(env)
            local config = env.engine.schema.config
            local delim = config:get_string("speller/delimiter")
            if delim and #delim > 0 and delim:sub(1, 1) ~= " " then
                env.delim = delim:sub(1, 1)
            end
            local name = config:get_string("schema")
            if not name or name == "false" or #name == 0 then
                return
            end
            env.len = #name
            env.fh = io.open("a.txt", "r")
        end
        function M.func(input, seg, env)
            if not env.fh or input == "" then
                return
            end
            return env.fh:read("*a")
        end
        return M
    """
    assert _run_nil(code) == []


def test_numeric_match_capture_refines_tonumber_when_guarded() -> None:
    code = """
        local M = {}
        function M.parse(line)
            local id, size = line:match("^D\t([^\t]+)\t([0-9]+)$")
            if id then
                size = tonumber(size)
                if size < 10 or size > 1024 then
                    return false
                end
                return size + 1
            end
            local n = line:match("^%d+$")
            if n then
                return tonumber(n) + 1
            end
            local s, e, frac = line:find("(%d+%.%d+)")
            if s then
                return tonumber(frac) + 1
            end
            return 0
        end
        return M
    """
    assert _run_nil(code) == []


def test_numeric_match_capture_requires_guard_and_strict_pattern() -> None:
    unguarded = """
        local M = {}
        function M.parse(line)
            local id, size = line:match("^D\t([^\t]+)\t([0-9]+)$")
            size = tonumber(size)
            return size < 10
        end
        return M
    """
    assert any(d.rule_id == "NIL_OP" for d in _run_nil(unguarded))

    nullable_empty = """
        local M = {}
        function M.parse(line)
            local id, size = line:match("^D\t([^\t]+)\t([0-9]*)$")
            if id then
                size = tonumber(size)
                return size < 10
            end
        end
        return M
    """
    assert any(d.rule_id == "NIL_OP" for d in _run_nil(nullable_empty))


def test_private_helper_numeric_propagation_and_soundness() -> None:
    private_safe = """
        local M = {}
        local function add_phrase(weight, prefix)
            weight, prefix = tonumber(weight), tonumber(prefix)
            if weight < 1 or prefix < 0 then
                return false
            end
            return weight + prefix
        end
        function M.parse(line)
            local code, weight, prefix = line:match("^P\t([a-z]+)\t([0-9]+)\t([0-9]+)$")
            if code then
                return add_phrase(weight, prefix)
            end
            return false
        end
        return M
    """
    assert _run_nil(private_safe) == []

    # Mixed call sites (one non-numeric) must NOT suppress NIL_OP
    mixed_callers = """
        local M = {}
        local function add_phrase(weight)
            weight = tonumber(weight)
            return weight < 1
        end
        function M.parse(line, raw)
            local code, weight = line:match("^P\t([a-z]+)\t([0-9]+)$")
            if code then
                add_phrase(weight)
            end
            return add_phrase(raw)
        end
        return M
    """
    assert any(d.rule_id == "NIL_OP" for d in _run_nil(mixed_callers))

    # Exported function on M can be called externally with arbitrary strings -> must NOT suppress
    exported = """
        local M = {}
        function M.add_phrase(weight)
            weight = tonumber(weight)
            return weight < 1
        end
        function M.parse(line)
            local code, weight = line:match("^P\t([a-z]+)\t([0-9]+)$")
            if code then
                return M.add_phrase(weight)
            end
            return false
        end
        return M
    """
    assert any(d.rule_id == "NIL_OP" for d in _run_nil(exported))

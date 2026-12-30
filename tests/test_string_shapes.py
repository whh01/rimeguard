"""Numeric conversion proofs must cover every reaching value on normal return."""

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def findings(source: str):
    program = load_program_from_sources({"conversion": source})
    assert not program.modules["conversion"].syntax_error_count
    return [d.rule_id for d in analyze_nil(analyze_points_to(program))]


@pytest.mark.parametrize("fmt", ["%Y%m%d", "!%H%M%S", "%m%Y", "%j%w"])
def test_nonempty_decimal_prefix_survives_nullable_join(fmt):
    assert not findings(f"""
        return function(text, context)
            local stamp
            if first then stamp = os.date("{fmt}")
            elseif second then stamp = text:match("^%d+$") end
            if not stamp then return end
            local digits = stamp:sub(1, 6)
            return tonumber(digits) + 3
        end
    """)


@pytest.mark.parametrize(
    "expr",
    [
        'string.sub(os.date("!%M%S", time), 2, 3)',
        '("123"):sub(2, 9)',
        'os.date("%d%m"):sub(4)',
        'string.sub("123", 1, 1)',
    ],
)
def test_guaranteed_nonempty_digit_slice(expr):
    assert not findings(f"return tonumber({expr}) + 1")


@pytest.mark.parametrize(
    "expr",
    [
        'os.date("%Y", t):sub(1,4)',
        'os.date("%Y-%m"):sub(1, 5)',
        'os.date("%a"):sub(1, 1)',
        "os.date(format):sub(1, 2)",
        'os.date("%m"):sub(3, 5)',
        'os.date("%M"):sub(2, 1)',
        'os.date("%M"):sub(1, n)',
        'os.date("%M"):sub(1, 0)',
        '("12a"):sub(1, 3)',
        'os.date("%H"):sub(1, 1), 2',
    ],
)
def test_unknown_or_empty_slice_keeps_nil_check(expr):
    assert findings(f"return tonumber({expr}) + 1") == ["NIL_OP"]


@pytest.mark.parametrize(
    "change",
    [
        'if flag then n = "oops" end',
        "if flag then n = false end",
        "n = other",
        "string.sub = custom",
        "local lib = string lib.sub = custom",
        "os.date = custom",
        'local function mutate() n = "oops" end mutate()',
    ],
)
def test_stale_proofs_cannot_reach_conversion(change):
    assert findings(f"""
        local n = os.date("%H%M")
        {change}
        return tonumber(n:sub(1, 4)) + 1
    """) == ["NIL_OP"]


@pytest.mark.parametrize("pat", ["%d+", "%d%d", "([0-9]+)"])
def test_match_must_be_guarded_and_slice_cannot_exceed_lower_bound(pat):
    base = f'local n = text:match("{pat}") '
    assert not findings(base + "if n then return tonumber(n:sub(1, 5)) + 1 end")
    assert findings(base + "if n then return tonumber(n:sub(3, 5)) + 1 end") == ["NIL_OP"]
    assert "NIL_CALL" in findings(base + "return tonumber(n:sub(1, 5)) + 1")


@pytest.mark.parametrize("pat", ["%-?%d+", "%d+%.%d+", "%d*", ".*"])
def test_convertible_whole_does_not_imply_convertible_slice(pat):
    assert findings(f"""
        local n = text:match("{pat}")
        if n then return tonumber(n:sub(1, 1)) + 1 end
    """) == ["NIL_OP"]


def cached(change="", suffix="(%x+)", source="string.sub(text, 3, 3)", base=", 16"):
    return f"""
        return function(text, state)
            if not state.delimiter then state.delimiter = {source} end
            {change}
            local pattern = state.delimiter .. "{suffix}"
            local part = text:match(pattern)
            if part then return tonumber(part{base}) + 2 end
        end
    """


@pytest.mark.parametrize(
    ("pattern", "base"),
    [
        ("(%x+)", ", 16"),
        ("(%x)$", ", 16"),
        ("(%d+)", ""),
        ("(%d%d)(.*)", ""),
    ],
)
def test_bounded_prefix_and_successful_capture(pattern, base):
    assert not findings(cached(suffix=pattern, base=base))


def test_one_byte_local_prefix_and_copied_pattern():
    assert not findings("""
        return function(text, state)
            local tag = text:sub(1, 1)
            local pat = tag .. "(%x+)"
            local copy = pat
            local h = string.match(text, copy)
            if h ~= nil then return tonumber(h, 16) * 2 end
        end
    """)


@pytest.mark.parametrize(
    "change",
    [
        "state.delimiter = other",
        'local alias = state alias.delimiter = "(.-)"',
        'state[key] = "(.*)"',
        'if flag then state.delimiter = "(%a+)" end',
        "setmetatable(state, meta)",
        "change(state)",
        'rawset(state, "delimiter", other)',
        "state = other",
        "string.sub = other",
        "string.match = other",
    ],
)
def test_unknown_writes_or_overrides_invalidate_field_bound(change):
    assert findings(cached(change)) == ["NIL_OP"]


@pytest.mark.parametrize(
    "source",
    [
        "text",
        "text:sub(1, 4)",
        "string.sub(text, i, j)",
        "string.sub(text, 0, 2)",
        '({sub = function() return "(.-)" end}):sub(1, 1)',
    ],
)
def test_unbounded_prefix_may_add_an_earlier_capture(source):
    assert findings(cached(source=source)) == ["NIL_OP"]


@pytest.mark.parametrize("suffix", ["(%x*)", "(.*)", "(%a+)(%x+)", "(%x+)](.*)"])
def test_empty_or_displaced_capture_can_fail(suffix):
    assert findings(cached(suffix=suffix)) == ["NIL_OP"]


def test_dynamic_pattern_does_not_guarantee_success_or_a_decimal_value():
    assert findings(cached(base="")) == ["NIL_OP"]
    assert findings(cached().replace("if part then", "if ready then")) == ["NIL_OP"]


def test_external_initialization_can_change_cached_prefix():
    code = (
        cached().replace(
            "return function(text, state)",
            'local M = {} function M.init(s) s.delimiter = "(.-)" end function M.func(text, state)',
        )
        + " return M"
    )
    assert findings(code) == ["NIL_OP"]


@pytest.mark.parametrize(
    "statement",
    [
        "local lib = string lib[key] = custom",
        'rawset(string, "match", custom)',
        "local globals = _G globals.string = custom",
        "local string = other",
    ],
)
def test_dynamic_method_replacements(statement):
    assert findings(
        cached(source="string.sub(text, 2, 2)").replace("if not state", statement + " if not state")
    ) == ["NIL_OP"]


def test_unrelated_library_extensions_leave_builtin_contracts_intact():
    assert not findings("function string.extra() return 'abc' end " + cached())
    assert not findings("string.extra = f; return tonumber(os.date('%H%M'):sub(1, 3)) + 1")


def test_mixed_pattern_sources_and_cyclic_prefixes_are_unknown():
    assert findings(
        cached().replace("local part", "if flag then pattern = other end local part")
    ) == ["NIL_OP"]
    assert findings(cached(source="state.delimiter")) == ["NIL_OP"]
    assert findings(cached(source="text:sub(3, 3)", change='state.delimiter = "(..)"')) == [
        "NIL_OP"
    ]


def test_config_string_default_and_cache_across_events():
    code = cached(source="word:sub(4, 4)").replace(
        "if not state", 'local word = state.cfg:get_string("separator") or "none" if not state'
    )
    assert not findings(code)
    assert findings(code.replace('or "none"', "or unknown()")) == ["NIL_OP"]


def test_capture_changed_through_closure_is_no_longer_numeric():
    code = cached().replace(
        "if part then", "local function reset() part = '---' end reset() if part then"
    )
    assert findings(code) == ["NIL_OP"]


def test_mixed_callees_cannot_prove_a_digit_slice():
    assert findings("""
        local f = flag and string.sub or unknown
        return tonumber(f(os.date("%m"),1,1)) + 1
    """) == ["NIL_OP"]


def test_reassignment_inside_loop_invalidates_the_digit_bound():
    assert findings("""
        local d = os.date("%H%M")
        while check() do
            print(tonumber(d:sub(1,2)) + 1)
            d = other()
        end
    """) == ["NIL_OP"]

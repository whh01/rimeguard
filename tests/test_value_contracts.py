"""Safety boundaries for finite table-length partitions."""

import math

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.analysis.value_contracts import (
    _signs,
    infeasible_length_edges,
    infeasible_sign_edges,
)
from rimeguard.frontend.builder import build_ir_from_source

_DISPATCH = """
local args = {...}
local size = #args
local left, right
if size == 0 then return elseif size > 2 then return end
for i = 1, size do
    if type(args[i]) ~= "number" then return end
end
if size == 1 then
    left, right = args[1], 0
elseif 2 == size then
    left, right = args[1], args[2]
end
return left + right
"""


def _edges(source):
    mod = build_ir_from_source(source)
    return infeasible_length_edges(mod.functions[mod.top_level_id])


def _nil_ops(source, *, refine=True):
    pts = analyze_points_to(load_program_from_sources({"example": source}))
    return [d for d in analyze_nil(pts, branch_refinement=refine) if d.rule_id == "NIL_OP"]


def test_length_is_integral_even_when_packed_arguments_have_holes():
    assert len(_edges(_DISPATCH)) == 1
    assert not _nil_ops(_DISPATCH)
    assert _nil_ops(_DISPATCH, refine=False)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("size > 2", "size > 3"),  # Uncovered third case.
        ("size > 2", "size > 32"),  # Never treat the tail as a single exact value.
        ("size == 0", "size == 7"),
        ("#args", "#external"),  # __len may return a fraction.
        ("local size", "setmetatable(args, meta)\nlocal size"),
        ("local size", "alter(args)\nlocal size"),
        ("local size", "size"),  # Global binding.
        ("if size == 1", "size = 1.5\nif size == 1"),
        ("if size == 1", "size = update()\nif size == 1"),
        ("if size == 1", "run(function() size = 0 end)\nif size == 1"),
        ("if size == 1", "goto missing\nif size == 1"),
    ],
)
def test_missing_cases_mutation_and_unknown_lengths_preserve_diagnostics(before, after):
    source = _DISPATCH.replace(before, after)
    assert not _edges(source)
    assert _nil_ops(source)


def test_length_test_alone_does_not_prove_an_element_non_nil():
    assert _nil_ops(_DISPATCH.replace("args[1], args[2]", "args[1], nil"))


def test_loop_exit_revisits_a_previously_impossible_branch():
    source = """
    local n = #{...}
    local a
    if n > 1 then goto test end
    ::loop::
    if n == 2 then return a + 1 end
    ::test::
    if continue then goto loop end
    """
    assert _nil_ops(source)


_ARITHMETIC = """
local function solve(a,b)
    if type(a) ~= "number" or type(b) ~= "number" then return end
    local x = a^3
    local result = b^2 - (x^2 - b*2.0) * b^2
    local r
    if result < 0 then
        if x > 0 and b > 0 then r = 1
        elseif x < 0 and b > 0 then r = 2
        elseif b < 0 then r = 3 end
        return r + 1
    end
end
return solve
"""


def _sign_edges(source):
    return infeasible_sign_edges(build_ir_from_source(source).functions["solve"])


def test_use_later_zero_tests_to_recheck_earlier_result():
    assert _sign_edges(_ARITHMETIC)
    assert not _nil_ops(_ARITHMETIC)
    assert _nil_ops(_ARITHMETIC, refine=False)
    assert _nil_ops("type = custom\n" + _ARITHMETIC)


def test_shifted_cube_preserves_proof_but_changed_product_has_nil_witness():
    # The proof depends on x's sign, not on how x was computed. When x == 0
    # and b > 0, subtracting (-2*b)*b^2 cannot produce a negative result.
    shifted = _ARITHMETIC.replace("a^3", "-a^3 + 1")
    assert _sign_edges(shifted)
    assert not _nil_ops(shifted)
    assert _nil_ops(shifted, refine=False)

    # Flipping the inner subtraction makes a=b=1 a concrete counterexample.
    # x=0, result=-1, and none of the three assignments to r runs.
    unsafe = shifted.replace("x^2 - b", "x^2 + b")
    assert not _sign_edges(unsafe)
    assert _nil_ops(unsafe)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("type(a)", "fake(a)"),
        ("type(", "fake("),
        ("local r", "if unknown then work() end\n" * 16 + "local r"),
        ("x = a^3", "x = a^3\nx = fetch()"),
        ("b*2.0", "b*2"),  # Integer multiplication may wrap.
        ("x^2 - b", "x^2 + b"),
        ("result < 0", "result <= 0"),
        ("local r", "while active do step() end\nlocal r"),
        ("local r", "local r\ncall(function() x = 0 end)"),
    ],
)
def test_uncertain_arithmetic_keeps_warning(before, after):
    source = _ARITHMETIC.replace(before, after)
    assert not _sign_edges(source)
    assert _nil_ops(source)


def test_nan_survives_two_failed_order_tests():
    source = """
local function solve(x)
    if type(x) ~= "number" then return end
    local a = x^3
    if a > 0 or a < 0 then return end
    local missing
    if a ~= 0 then return missing + 1 end
end
return solve"""
    assert _nil_ops(source)


def test_sign_transfers_overapproximate_real_float_operations():
    def sign(x):
        return 8 if math.isnan(x) else 1 if x < 0 else 4 if x > 0 else 2

    cases = [math.inf, 1e308, 1, 1e-308, 0.0, -1e-308, -1, -1e308, -math.inf, math.nan]
    for x in cases:
        assert _signs("square", sign(x), 4) & sign(x * x)
        for y in cases:
            for op, result in [("+", x + y), ("-", x - y), ("*", x * y)]:
                assert _signs(op, sign(x), sign(y)) & sign(result)


_CLOCK = """
local function year(digits)
    return tonumber(digits:sub(1, 4)) + 1
end
local function relay(timestamp)
    timestamp = timestamp or os.time()
    local today = os.date("%Y%m%d", timestamp)
    return year(today)
end
relay()
local now = os.time()
return relay(now)
"""


def test_date_contract_survives_missing_timestamp_and_current_clock():
    assert not _nil_ops(_CLOCK)
    assert not _nil_ops(_CLOCK.replace("relay()", "relay(nil)"))
    assert not _nil_ops(_CLOCK.replace("relay()", "relay(os.time())"))
    assert not _nil_ops(_CLOCK.replace('"%Y%m%d", timestamp', '"%Y%m%d"'))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("relay()", "relay(other)"),
        ("local today", "goto unknown\n    local today"),
        ("local today = os.date", "local date = os.date\n    local today = date"),
        ("function year(digits)", "function year(digits, digits)"),
        ("relay()", "relay(os.time({year=400}))"),
        ("relay()", "relay(os.date('%Y'))"),
        ("relay()", "relay(0)"),
        ("return relay(now)", "now = unknown\nreturn relay(now)"),
        ("return relay(now)", "if flag then now = old end\nreturn relay(now)"),
        ("return relay(now)", "while flag do now = old end\nreturn relay(now)"),
        ("return year(today)", "today = text\nreturn year(today)"),
        ("return year(today)", "year(other)\nreturn year(today)"),
        ("return year(today)", "save(year)\nreturn year(today)"),
        ("return year(today)", "call(function() today = input end)\nreturn year(today)"),
        ("return tonumber", "digits = unknown\nreturn tonumber"),
        ("%Y%m%d", "%Y-%m-%d"),
        ("local now", "os.time = other\nlocal now"),
        ("local now", "os.date = custom\nlocal now"),
    ],
)
def test_unknown_date_or_reassignment_keeps_warning(before, after):
    assert _nil_ops(_CLOCK.replace(before, after))

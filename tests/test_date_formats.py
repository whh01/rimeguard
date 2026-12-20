"""Only known standard-library numeric date fields refine tonumber."""

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _nil_ops(source: str):
    pts = analyze_points_to(load_program_from_sources({"clock": source}))
    return [d for d in analyze_nil(pts) if d.rule_id == "NIL_OP"]


@pytest.mark.parametrize("fmt", ["%H", "!%H", "%m", "%w", "%d", "%M", "%S"])
def test_date_field_is_decimal_on_normal_return(fmt: str) -> None:
    assert not _nil_ops(f'local hour = os.date("{fmt}", t) return tonumber(hour) + 1')


def test_date_field_passed_to_private_helper() -> None:
    helper = "local function inc(s) return tonumber(s) + 1 end\n"
    assert not _nil_ops(helper + 'return inc(os.date("%H"))')
    assert _nil_ops(helper + 'if x then inc(other) end return inc(os.date("%H"))')


@pytest.mark.parametrize(
    "expr",
    [
        "os.date(fmt)", "os.date()", 'os.date("%X")', 'os.date("%H:%M")',
        'os.date("*t")', 'os.date("%%H")', 'os.date("%H"), 2',
        'os.date("%H"), base', 'os.date("%H") .. "h"', 'os.date("%H"), 8',
    ],
)
def test_unknown_format_or_conversion_retains_warning(expr: str) -> None:
    assert _nil_ops(f"return tonumber({expr}) + 1")


@pytest.mark.parametrize(
    "source",
    [
        'local os = custom return tonumber(os.date("%H")) + 1',
        '_G.os = custom return tonumber(os.date("%H")) + 1',
        'os.date = custom return tonumber(os.date("%H")) + 1',
        'local lib = os lib[k] = custom return tonumber(os.date("%H")) + 1',
        'local f = flag and os.date or custom return tonumber(f("%H")) + 1',
        'local f = flag and tonumber or print return f(os.date("%H")) + 1',
        'local s = os.date("%H") if flag then s = "bad" end return tonumber(s) + 1',
        'local _, s = os.date("%H") return tonumber(s) + 1',
        'tonumber = custom return tonumber(os.date("%H")) + 1',
    ],
)
def test_rebound_or_mixed_targets_and_nonfirst_returns(source: str) -> None:
    assert _nil_ops(source)

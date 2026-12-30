"""Prove sortable strings at insertion, never from the comparator alone."""

import pytest

from rimeguard.analysis.nil_ai import NilAbstractInterpreter
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.analysis.sort_contracts import safe_sort_matches

_SORT = """
table.sort(rows, function(x,y)
    local a = tonumber(x:match("^%d+"))
    local b = tonumber(y:match("^%d+"))
    return a < b
end)
"""


def _matches(body, *, sort=_SORT, before="", after="", arg=""):
    source = f"""
    {before}
    local function build({arg})
        local rows = {{}}
        {body}
        {sort}
        {after}
        return table.concat(rows, ',')
    end
    return build
    """
    pts = analyze_points_to(load_program_from_sources({"m": source}))
    analysis = NilAbstractInterpreter(pts)
    return safe_sort_matches(pts, analysis._rebound_builtins)


def test_numeric_keys_and_pure_decoration():
    assert (
        len(
            _matches("""
        local counts = {}
        counts[7] = 1
        counts[3] = 2
        local suffix = {one="x", two="xx"}
        local function label(n)
            local text = tostring(n)
            local out = ""
            for i=1,#text do
                local byte=text:sub(i,i)
                out=out .. (suffix[byte] or byte)
            end
            return out
        end
        for k,v in pairs(counts) do
            local row=tostring(k)
            if v>1 then row=row..label(v) end
            table.insert(rows,row)
        end
    """)
        )
        == 2
    )


_SEARCH = """
    if type(m) ~= "number" or m <= 0 or math.floor(m) ~= m then return end
    local keys={}
    while m%2==0 do
        keys[2]=true
        m=math.floor(m/2)
    end
    local k=1
    local bound=math.floor(math.sqrt(m))
    while k <= bound and m > 1 do
        if m%k==0 then
            keys[k]=true
            m=math.floor(m/k)
            bound=math.floor(math.sqrt(m))
        end
        k=k+2
    end
    if m>1 then keys[m]=true end
    for index in pairs(keys) do
        table.insert(rows,tostring(index))
    end
"""


def test_bounded_step_and_infinite_limit():
    assert len(_matches(_SEARCH, arg="m")) == 2
    # Without the loop, +infinity can become a key and prints as "inf".
    assert not _matches(_SEARCH.replace("while k <= bound and m > 1", "if k <= bound"), arg="m")
    # Losing the bound can allow signed integer overflow in the induction variable.
    assert not _matches(_SEARCH.replace("k=k+2", "k=k+9223372036854775807"), arg="m")


@pytest.mark.parametrize(
    "extra",
    [
        'table.insert(rows, "not numeric")',
        'table.insert(rows, "")',
        "if flag then table.insert(rows,tostring(-3)) end",
        "table.insert(rows,tostring(1e999))",
        'table.insert(rows,1,"bad")',
        'table.insert(rows,"3" .. unknown)',
        'local alias=rows; alias[1]="bad"',
        'rows[1]="bad"',
        'rows.value="bad"',
        "external(rows)",
        'local function mutate() rows[1]="x" end; mutate()',
        "escaped=rows",
        "local m={}; m[1]=rows",
        "local m={}; m[rows]=true",
        'local a=rows.."x"',
        "local a=#rows",
        "local a=other[rows]",
        'local function suffix() return other end; table.insert(rows,"3"..suffix())',
        "local keys={}; keys[-2]=true; for k in pairs(keys) do table.insert(rows,tostring(k)) end",
        "local keys={}; keys[0]=true; for k in pairs(keys) do table.insert(rows,tostring(k)) end",
    ],
)
def test_mixed_insert_escape_or_unsafe_key_keeps_warning(extra):
    assert not _matches('table.insert(rows,"2x"); ' + extra)


@pytest.mark.parametrize(
    "before",
    [
        "table.insert = other",
        "local lib=table; lib.sort = other",
        "local lib=math; lib.floor = other",
        "patch(table)",
        "tostring = other",
        "string.match = other",
    ],
)
def test_rebound_builtins(before):
    assert not _matches('table.insert(rows,"2")', before=before)


@pytest.mark.parametrize(
    "change",
    [
        "x = other",
        "y = get()",
        "y = tostring(x)",
        "local v=unknown()",
        "if x then return false end",
    ],
)
def test_comparator_parameter_mutation_or_unknown_calls(change):
    assert not _matches(
        'table.insert(rows,"2")', sort=_SORT.replace("local a", change + "; local a")
    )


def test_proofs_are_private_to_literal_comparators():
    assert len(_matches('table.insert(rows,"2"); table.insert(rows,"123q")')) == 2
    assert not _matches('table.insert(rows,"2")', sort="table.sort(rows, comparator)")
    assert not _matches('table.insert(rows,"2")', sort=_SORT.replace("^%d+", "^%d%d+"))
    assert not _matches('table.insert(rows,"2")', sort="")


def test_helper_extra_results_may_change_insert_arity():
    assert not _matches("""
        local function suffix() return "1","!" end
        table.insert(rows,suffix())
    """)


def test_comparator_refinement_reaches_nil_analysis():
    from rimeguard.analysis.nil_ai import analyze_nil

    for value, expected in [('"7a"', False), ('"oops"', True)]:
        source = f'local rows={{}}; table.insert(rows,"2"); table.insert(rows,{value});' + _SORT
        pts = analyze_points_to(load_program_from_sources({"m": source}))
        assert any(d.rule_id == "NIL_OP" for d in analyze_nil(pts)) == expected

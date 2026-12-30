"""Decimal provenance must hold through every caller, mutation and loop iteration."""

import pytest

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources


def _issues(source, refine=True):
    program = load_program_from_sources({"digits": source})
    pts = analyze_points_to(program)
    assert pts.converged
    assert not program.modules["digits"].syntax_error_count
    return [d.rule_id for d in analyze_nil(pts, branch_refinement=refine)]


def _iterate(source, expression="s:sub(j,j)", cap="#s", start="1", body=""):
    return f"""
    return function(input)
        local s = {source}
        for j={start},{cap} do
            {body}
            local v = tonumber({expression})
            emit(v+3)
        end
    end"""


@pytest.mark.parametrize(
    "source",
    [
        '"00039"',
        '""',
        'input:match("(%d+)") or ""',
        'tostring(input:match("(%d*)") or ""):sub(1,3):gsub("0+$","")',
        'string.match(input, "^(%d*)(%.?)(%d*)")',
    ],
)
def test_valid_decimal_bytes(source):
    code = _iterate(source)
    assert not _issues(code)
    assert "NIL_OP" in _issues(code, False)


@pytest.mark.parametrize(
    "source",
    [
        '"32a"',
        '"3.5"',
        '"-5"',
        '"５"',
        "input",
        "choose(input)",
        "tostring(input)",
        'input:match("(%x+)") or ""',
        'input:match("(%d+)") or "a"',
        'tostring(input:match("(%d*)$"))',
        'input:match("(%d*)"):gsub("0","a")',
        'input:match("(%d*)"):gsub("0",replace)',
        'input .. "0"',
        "input:match(input)",
    ],
)
def test_unsafe_bytes(source):
    assert "NIL_OP" in _issues(_iterate(source))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start": "0"},
        {"cap": "#s+1"},
        {"cap": "other"},
        {"cap": "#input"},
        {"expression": "s:sub(j+1,j+1)"},
        {"expression": "s:sub(-j,j)"},
        {"expression": "s:sub(j,j),16"},
        {"expression": "s:sub(j,j),0"},
        {"expression": "s:sub(j,j),nil"},
        {"expression": "s:sub(j,j),10"},
        {"expression": "s:sub(0,0)"},
        {"expression": "s:sub(j)"},
        {"body": "s = ''"},
        {"body": "j=0"},
        {"body": "later(function() s='bad' end)"},
        {"body": "s = input"},
        {"body": "s = s:sub(2)"},
    ],
)
def test_invalid_or_unproved_bounds(kwargs):
    assert "NIL_OP" in _issues(_iterate('"503"', **kwargs))


_RECORD = """
local function read(text)
    local fields = {}
    fields.whole,fields.frac = string.match(text, "^(%d*)(%d*)")
    return fields
end
local function add(s)
    s=tostring(s)
    local n=string.len(s)
    for k=1,n do
        local v=tonumber(string.sub(s,-k,-k))
        put(v+1)
    end
end
return function(text)
    local t=read(text)
    add(t.whole)
    add(t.frac:sub(2))
end"""


def test_reverse_digits_through_records_and_multiple_calls():
    assert not _issues(_RECORD)
    assert "NIL_OP" in _issues(_RECORD, False)


@pytest.mark.parametrize(
    "before,after",
    [
        ("add(t.whole)", "add(text)"),
        ("add(t.whole)", "add(t.whole) add()"),
        ("add(t.whole)", "register(add) add(t.whole)"),
        ("add(t.whole)", "t.whole='foo' add(t.whole)"),
        ("add(t.whole)", "local ref=t ref[key]='foo' add(t.whole)"),
        ("add(t.whole)", "mutate(t) add(t.whole)"),
        ("add(t.whole)", "if flag then t=external() end add(t.whole)"),
        ("add(t.whole)", "setmetatable(t, proxy) add(t.whole)"),
        ("(%d*)(%d*)", "(%d+)(%d*)$"),
        ("(%d*)(%d*)", "(%d*)(%w*)"),
        ("return fields", "if text then return fields end"),
        ("return fields", "fields.whole=nil return fields"),
        ("s=tostring(s)", "s=tostring(s) s=s or 'x'"),
        ("for k=1,n", "s='' for k=1,n"),
        ("string.sub(s,-k,-k)", "string.sub(s,-k-1,-k-1)"),
        ("add(t.whole)", "string.len=length add(t.whole)"),
        ("add(t.whole)", "local lib=string lib.match=own add(t.whole)"),
        ("add(t.whole)", "tostring=custom add(t.whole)"),
    ],
)
def test_constructor_escape_or_bad_caller(before, after):
    assert "NIL_OP" in _issues(_RECORD.replace(before, after))


_SPLIT = """
local function token(input)
    local digits=input:match("^(-?%d+)$")
    return {word=digits}
end
local function sum(s)
    local parts={}
    for n=1,#s,2 do parts[#parts+1]=s:sub(n,n+1) end
    local tail=tostring(parts[#parts] or "")
    for k=1,#tail do
        local value=tonumber(tail:sub(k,k))
        output(value+1)
    end
end
return function(raw)
    local t=token(raw)
    local negative=t.word:sub(1,1)=="-"
    local digits=negative and t.word:sub(2) or t.word
    sum(digits)
end"""


def test_stripped_sign_and_digit_groups():
    assert not _issues(_SPLIT)
    assert "NIL_OP" in _issues(_SPLIT, False)


@pytest.mark.parametrize(
    "before,after",
    [
        ("-?%d+", "-?%w+"),
        ("-?%d+", "-?%d+%.%d+"),
        ('=="-"', '=="+"'),
        ("sub(1,1)", "sub(2,2)"),
        ("sub(2)", "sub(1)"),
        ("local digits=negative", "t.word='-7' local digits=negative"),
        ("local digits=negative", "notify() local digits=negative"),
        ("local digits=negative", "local digits=other"),
        ("local tail=", "table.insert(parts,'x') local tail="),
        ("local tail=", "local alias=parts alias[3]='bad' local tail="),
        ("sub(2) or", "sub(2):match('abc') or"),
    ],
)
def test_sign_and_group_near_misses(before, after):
    assert "NIL_OP" in _issues(_SPLIT.replace(before, after))


_QUOTIENT = """
local function clean(raw)
    local digits=tostring(raw or ""):gsub("^0+","")
    return digits=="" and "0" or digits
end
local function convert(text,divisor)
    local s=clean(text)
    while s~="0" do
        local items={}
        local acc=0
        for k=1,#s do
            local n=acc*10 + tonumber(s:sub(k,k))
            local q=math.floor(n/divisor)
            acc=n%divisor
            if q~=0 then items[#items+1]=tostring(q) end
        end
        s=#items>0 and table.concat(items) or "0"
    end
end
return function(input)
    local x=clean(input:match("^(%d*)$"))
    convert(x,7)
    convert(x,11)
end"""


def test_only_unsigned_integer_outputs_reenter_loop():
    assert not _issues(_QUOTIENT)
    assert "NIL_OP" in _issues(_QUOTIENT, False)


@pytest.mark.parametrize(
    "before,after",
    [
        ("x,7", "x,0"),
        ("x,7", "x,-1"),
        ("x,11", "x,input"),
        ("x,11", "x,2.5"),
        ("x,11", "x,999999999"),
        ("acc=0", "acc=-1"),
        ("acc*10", "acc*1000000000"),
        ("n%divisor", "n%-divisor"),
        ("n%divisor", "(n-10)%divisor"),
        ("n/divisor", "(n-1)/divisor"),
        ("n/divisor", "n/0"),
        ("math.floor(n/divisor)", "n/divisor"),
        ("table.concat(items)", "table.concat(items,':')"),
        ("tostring(q)", "tostring(input)"),
        ("tostring(q)", "'?'"),
        ("convert(x,7)", "local lib=math lib.floor=other convert(x,7)"),
        ("convert(x,7)", "rawset(table,'concat',other) convert(x,7)"),
        ("convert(x,7)", "table.concat=other convert(x,7)"),
        ("convert(x,7)", "convert(input,7)"),
    ],
)
def test_bad_quotient_keeps_warning(before, after):
    assert "NIL_OP" in _issues(_QUOTIENT.replace(before, after))


def test_recursive_returns_cannot_supply_their_own_contract():
    src = """
    local function recursive(arg)
        if predicate(arg) then return recursive(arg) end
        return "1-2"
    end
    """ + _iterate("recursive(input)")
    assert "NIL_OP" in _issues(src)


@pytest.mark.parametrize(
    "source",
    [
        'input:match("(%d+)$")',
        'string.match(input,"^(%d*)$")',
        'string.match(input,"^(%d*)", 100)',
        'string.match(input,"^(%d*)%a")',
    ],
)
def test_optional_prefix_is_not_a_guarantee_with_additional_constraints(source):
    assert "NIL_CALL" in _issues(
        "return function(input) local s=" + source + " return s:upper() end"
    )

"""Privacy regressions for Lua library calls and structured request bodies."""

import pytest

from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.analysis.taint import analyze_taint


def scan(body):
    code = f"""
    local http = require("socket.http")
    return {{func = function(input, seg, env)
        {body}
    end}}
    """
    return analyze_taint(analyze_points_to(load_program_from_sources({"main": code})))


@pytest.mark.parametrize(
    "body",
    [
        'http.request(table.concat({"prefix", input}))',
        "local t = {} table.insert(t, 1, input) http.request(table.concat(t))",
        "local t = {} pcall(table.insert, t, input) http.request(table.concat(t))",
        "local ok, s = pcall(string.upper, input) http.request(s)",
        "local ok, s = xpcall(table.concat, tostring, {input}) http.request(s)",
        'local a,b = string.match(input, "(.)(.)") http.request(b)',
        'local a,b = table.unpack({"safe", input}) http.request(b)',
        "local t = {headers = {secret = input}} t.self = t http.request(t)",
        "local t = {} table.insert(t, {url=input}) http.request(t)",
        "local t = {} pcall(table.insert, t, {url=input}) http.request(t[1].url)",
        "http.request(string.char(string.byte(input)))",
        "local function req(x) return {url=x} end http.request(req(input))",
        "local t = setmetatable({}, {__index={secret=input}}) http.request(t.secret)",
    ],
)
def test_transformed_input_reaches_network(body):
    result = scan(body)
    assert any(d.rule_id == "PRIV_NETWORK_EXFIL" and "INPUT" in d.tags for d in result.diagnostics)


@pytest.mark.parametrize(
    "body",
    [
        'local t = {"safe", comment=input} http.request(table.concat(t))',
        'local t = {secret=input, url="safe"} http.request(t.url)',
        "local t = {} t.self = t http.request(t)",
        "local ok, s = pcall(string.upper, input) http.request(ok)",
        "local t = {secret=input} http.request(tostring(t))",
    ],
)
def test_unrelated_values_stay_clean(body):
    result = scan(body)
    assert any(d.rule_id == "PRIV_NETWORK_CALL" for d in result.diagnostics)


def test_recursive_external_fields_are_bounded():
    program = load_program_from_sources({"main": "local x = string; x = x.a; x = x.b"})
    points = analyze_points_to(program)
    assert points.converged and points.iterations < 16
    result = analyze_taint(points)
    assert not result.offline_verified
    assert any("external field" in reason for reason in result.incomplete_reasons)

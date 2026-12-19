"""End-to-end regressions for scan coverage, data flow, and CI status."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from rimeguard.analysis.models import default_rules_path
from rimeguard.cli import app


def scan(target: Path, *options: str):
    result = CliRunner().invoke(
        app, ["scan", str(target), "--format", "json", "--fail-on-violation", *options]
    )
    assert not result.exception or isinstance(result.exception, SystemExit), result.exception
    return result.exit_code, json.loads(result.stdout)


def test_directory_module_ids_are_lossless(tmp_path: Path):
    (tmp_path / "lua").mkdir()
    (tmp_path / "plugin.lua").write_text("goto missing\n::done::\nreturn {}")
    (tmp_path / "lua/plugin.lua").write_text("return {}")
    code, report = scan(tmp_path)
    assert code == 2
    assert report["summary"]["modules"] == 2
    assert report["summary"]["privacy_status"] == "INCOMPLETE_SCAN"
    assert "plugin:" in report["summary"]["incomplete_reasons"][0]


@pytest.mark.parametrize(
    "load",
    ['require("pkg")', 'pcall(require, "pkg")', 'xpcall(require, print, "pkg")', 'import("pkg")'],
)
def test_single_file_loads_transitive_dependencies_once(tmp_path: Path, load: str):
    root = tmp_path / "lua"
    (root / "pkg").mkdir(parents=True)
    entry = root / "entry.lua"
    entry.write_text("local import = require\nreturn " + load)
    (root / "pkg/init.lua").write_text('return require("child")')
    (root / "pkg/child.lua").write_text('goto missing\n::done::\nreturn require("entry")')
    (root / "unrelated.lua").write_text("goto missing\n::other::")
    code, report = scan(entry)
    assert code == 2
    assert report["summary"]["modules"] == 3
    assert len(report["summary"]["incomplete_reasons"]) == 1
    assert "pkg/child:" in report["summary"]["incomplete_reasons"][0]


@pytest.mark.parametrize("arg", ['"missing_helper"', "module_name"])
def test_unavailable_import_keeps_gate_incomplete(tmp_path: Path, arg: str):
    entry = tmp_path / "entry.lua"
    entry.write_text(f"return require({arg})")
    code, report = scan(entry)
    assert code == 2 and report["summary"]["privacy_status"] == "INCOMPLETE_SCAN"


def test_handle_bindings_across_fields_parameters_and_returns(tmp_path: Path):
    plugin = tmp_path / "plugin.lua"
    source = """
        local function open_log() return io.open("OUTPUT", "a") end
        local function write_line(handle, text) handle:write(text) end
        local M = {}
        function M.init(env) env.log = open_log() end
        function M.func(input, env)
            local f = env.log
            if f then write_line(f, input) end
        end
        return M
    """
    for path, expected in [("session.txt", 1), ("rime.log", 0)]:
        plugin.write_text(source.replace("OUTPUT", path))
        code, report = scan(plugin)
        assert code == expected
        writes = [d for d in report["diagnostics"] if d["rule_id"] == "PRIV_FILE_WRITE"]
        assert bool(writes) == bool(expected)
        if writes:
            assert "INPUT" in writes[0]["tags"] and path in writes[0]["message"]


def test_file_handle_join_converges_and_keeps_possible_paths(tmp_path: Path):
    script = tmp_path / "read.lua"
    script.write_text(
        'local f = io.open("a.txt")\nif f then f:close() end\n'
        'f = io.open("b.txt")\nif f then f:close() end'
    )
    code, report = scan(script)
    assert code == 0 and report["summary"]["complete"]
    script.write_text("""
        local M = {}
        function M.fini(env)
            local f
            if env.debug then f = io.open("rime.log", "a")
            else f = io.open("session.txt", "a") end
            if f then f:write(env.engine.context.input) end
        end
        return M
    """)
    code, report = scan(script)
    assert code == 1 and report["summary"]["complete"]
    assert any("session.txt" in d["message"] for d in report["diagnostics"])


def test_protected_open_binds_handle_to_second_result(tmp_path: Path):
    script = tmp_path / "plugin.lua"
    script.write_text("""
        local M = {}
        function M.fini(env)
            local ok, f = pcall(io.open, "session.txt", "a")
            if ok and f then f:write(env.engine.context.input) end
        end
        return M
    """)
    code, report = scan(script)
    assert code == 1
    assert any(d["rule_id"] == "PRIV_FILE_WRITE" for d in report["diagnostics"])


@pytest.mark.parametrize(("rhs", "expected"), [("...", 1), ("(...)", 0)])
def test_smt_vararg_adjustment(tmp_path: Path, rhs: str, expected: int):
    script = tmp_path / "plugin.lua"
    script.write_text(f"""
        local function load_dictionary(...)
            local _, enabled = {rhs}
            if enabled then return io.lines("dictionary.txt") end
        end
        return function() return load_dictionary("main", true) end
    """)
    code, report = scan(script, "--smt")
    assert code == expected
    assert report["smt"]["pruned_unsat"] == 1 - expected


def test_forwarded_vararg_handle_and_taint_survive_returns(tmp_path: Path):
    script = tmp_path / "plugin.lua"
    script.write_text("""
        local function values(...) return ... end
        local function forward(...) return values(...) end
        local function helper(...)
            local _, f, text = values(...)
            if f then f:write(text) end
        end
        local function call(...) helper(...) end
        local M = {}
        function M.fini(env)
            local f = io.open("session.txt", "a")
            call(forward(1), f, env.engine.context.input)
        end
        return M
    """)
    code, report = scan(script)
    assert code == 1
    assert any(d["rule_id"] == "PRIV_FILE_WRITE" for d in report["diagnostics"])


def test_variable_key_reads_named_prototype_fields(tmp_path: Path):
    script = tmp_path / "plugin.lua"
    script.write_text("""
        local handlers = { dict = function() io.lines("dictionary.txt") end }
        local dispatch = setmetatable({}, { __index = handlers })
        return function(key, env) dispatch[key]() end
    """)
    code, report = scan(script)
    assert code == 1
    assert [d["rule_id"] for d in report["diagnostics"]] == ["PERF_HOTPATH_IO"]


@pytest.mark.parametrize(
    ("writes", "severity"),
    [
        ("t.x = nil", "HIGH"),
        ("t.x = nil; alias.x = {}", None),
        ("t.x = {}; if flag then alias.x = nil end", "MEDIUM"),
    ],
)
def test_field_read_observes_current_store(tmp_path: Path, writes: str, severity: str | None):
    script = tmp_path / "plugin.lua"
    script.write_text(
        f"return function(flag) local t = {{}}; local alias = t; {writes}; return t.x.name end"
    )
    _, report = scan(script)
    nil = [d["severity"] for d in report["diagnostics"] if d["rule_id"] == "NIL_DEREF"]
    assert nil == ([severity] if severity else [])


@pytest.mark.parametrize(
    "entry",
    [
        "function M.func(input, env) return env.data.name end",
        "M.func = function(input, env) return env.data.name end",
        "local function filter(input, env) return env.data.name end; M.func = filter",
    ],
)
def test_resolved_entry_arity_and_anonymous_init(tmp_path: Path, entry: str):
    script = tmp_path / "plugin.lua"
    script.write_text(
        "local M = {}; local decoy = {}; function decoy.func(a,b,c) end\n"
        "M.init = function(env) env.data = nil end\n" + entry + "\nreturn M"
    )
    code, report = scan(script)
    assert code == 1
    assert [d["rule_id"] for d in report["diagnostics"]] == ["NIL_DEREF"]


@pytest.mark.parametrize("slot", ["cached", "env.cached"])
@pytest.mark.parametrize("clears", [True, False])
def test_callback_writes_invalidate_only_matching_cache(tmp_path: Path, slot: str, clears: bool):
    script = tmp_path / "plugin.lua"
    clear = f"{slot} = false" if clears else "env.other = false"
    script.write_text(f"""
        local M = {{}}
        local cached
        function M.init(env)
            local function reset() {clear} end
            env.engine.context.update_notifier:connect(function() reset() end)
        end
        function M.func(input, env)
            if not {slot} then io.lines("dict.txt"); {slot} = true end
        end
        return M
    """)
    code, report = scan(script)
    assert code == int(clears)
    assert [d["rule_id"] for d in report["diagnostics"]] == [
        "PERF_HOTPATH_IO" if clears else "PERF_LAZY_LOAD_EXEMPT"
    ]


def test_custom_source_rules_control_labels_and_gate(tmp_path: Path):
    script = tmp_path / "plugin.lua"
    script.write_text("""
        local M = {}
        function M.fini(env)
            local f = io.open("session.txt", "a")
            if f then f:write(env.engine.context:sample_text()) end
        end
        return M
    """)
    rules = yaml.safe_load(default_rules_path().read_text())
    config = tmp_path / "rules.yaml"
    for sources, expected in [({"SAMPLE": ["method:sample_text"]}, 1), ({}, 0)]:
        rules["taint"]["sources"] = sources
        config.write_text(yaml.safe_dump(rules))
        code, report = scan(script, "--rules", str(config))
        assert code == expected
        if expected:
            assert any("SAMPLE" in d["tags"] for d in report["diagnostics"])
        else:
            assert report["summary"]["offline_verified"]


def test_multi_file_cfg_exports_one_graph_with_unique_node_ids(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    for parent in [tmp_path, tmp_path / "sub"]:
        (parent / "main.lua").write_text("local function work(x) if x then return 1 end end")
    output = tmp_path / "out" / "cfg.dot"
    result = CliRunner().invoke(app, ["cfg", str(tmp_path), "--out", str(output)])
    assert result.exit_code == 0
    graph = output.read_text()
    assert graph.count("digraph ") == 1
    assert '"main::work(x)"' in graph and '"sub/main::work(x)"' in graph
    nodes = re.findall(r"^\s*(\w+_bb\d+) \[shape=", graph, re.MULTILINE)
    edges = re.findall(r"(\w+_bb\d+) -> (\w+_bb\d+)", graph)
    assert edges and len(set(nodes)) == len(nodes)
    assert all(src in nodes and dst in nodes for src, dst in edges)

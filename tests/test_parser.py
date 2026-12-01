"""Smoke tests for Phase 0 tree-sitter-lua parser wrapper."""

from pathlib import Path

from rimeguard.frontend.parser import discover_lua_files, parse_lua_file, parse_lua_source


def test_parse_sample_rime_plugin() -> None:
    sample = Path(__file__).resolve().parents[1] / "benchmarks" / "synthetic" / "sample_rime_plugin.lua"
    result = parse_lua_file(sample)
    assert result.ok
    assert result.node_counts["function_declaration"] >= 3
    assert result.node_counts["for_statement"] >= 1


def test_parse_detects_syntax_error() -> None:
    result = parse_lua_source("local function broken(\n  return 1\nend", filename="broken.lua")
    assert not result.ok
    assert len(result.syntax_errors) >= 1


def test_discover_lua_files() -> None:
    bench_dir = Path(__file__).resolve().parents[1] / "benchmarks" / "synthetic"
    files = discover_lua_files(bench_dir)
    assert any(p.name == "sample_rime_plugin.lua" for p in files)

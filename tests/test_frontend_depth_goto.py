"""Stack-safe lowering and lexical goto resolution."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rimeguard.cli import app
from rimeguard.frontend.builder import build_ir_from_source
from rimeguard.frontend.ir import BinaryOp, Branch, Jump, UnsupportedStmt


@pytest.mark.parametrize("op", ["+", "..", "and", "or"])
def test_deep_binary_chains_preserve_all_operations(op: str) -> None:
    source = "return " + f" {op} ".join(["x"] * 1200)
    mod = build_ir_from_source(source)
    assert mod.unsupported_count == 0
    fn = mod.functions[mod.top_level_id]
    if op in ("and", "or"):
        assert sum(isinstance(bb.terminator, Branch) for bb in fn.blocks) == 1199
    else:
        ops = [i for bb in fn.blocks for i in bb.instructions if isinstance(i, BinaryOp)]
        assert len(ops) == 1199
        assert all(inst.op == op for inst in ops)
        assert (ops[1].left if op == "+" else ops[1].right) == ops[0].dst


def test_excessive_statement_nesting_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "nested.lua"
    path.write_text("local M = {}\n" + "do " * 2000 + "print(1)" + " end" * 2000)
    result = CliRunner().invoke(
        app, ["scan", str(path), "--format", "json", "--fail-on-violation"]
    )
    assert result.exit_code == 2
    assert json.loads(result.stdout)["summary"]["privacy_status"] == "INCOMPLETE_SCAN"


def test_nested_goto_and_backward_jump() -> None:
    mod = build_ir_from_source("::again:: do goto done end print(1) ::done:: goto again")
    assert mod.degraded_control_flow_count == 0
    fn = mod.functions[mod.top_level_id]
    again, done = [bb for bb in fn.blocks if bb.label.startswith("label_")]
    assert fn.successors(0) == [again.id]
    assert again.successors() == [done.id]
    assert isinstance(done.terminator, Jump)
    assert done.terminator.target == again.id
    assert not again.instructions and not done.instructions


def test_loop_continue_can_skip_locals_at_block_end() -> None:
    mod = build_ir_from_source(
        "while ok do if skip then goto next end local x = f() ::next:: ; -- hi\n end"
    )
    assert mod.degraded_control_flow_count == 0
    fn = mod.functions[mod.top_level_id]
    label = next(bb for bb in fn.blocks if bb.label == "label_next")
    assert len(fn.predecessors()[label.id]) == 2
    assert label.successors() == fn.successors(0)


@pytest.mark.parametrize(
    "source",
    [
        "goto missing",
        "goto inner do ::inner:: end",
        "goto foo local x = 1 ::foo:: print(x)",
        "goto foo local function x() end ::foo:: print(x)",
        "repeat goto foo local x = 1 ::foo:: until x",
        "::foo:: ::foo:: goto foo",
        "::foo:: local function f() goto foo end",
    ],
)
def test_unresolved_or_illegal_jumps_degrade(source: str) -> None:
    mod = build_ir_from_source(source)
    assert mod.degraded_control_flow_count
    assert any(
        isinstance(i, UnsupportedStmt)
        for fn in mod.functions.values() if fn.has_degraded_control_flow
        for bb in fn.blocks for i in bb.instructions
    )


def test_deep_expression_does_not_hide_following_diagnostic(tmp_path: Path) -> None:
    path = tmp_path / "long.lua"
    path.write_text("local s = " + " .. ".join(["'a'"] * 600) + "\nrequire('socket.http')")
    result = CliRunner().invoke(
        app, ["scan", str(path), "--format", "json", "--fail-on-violation"]
    )
    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["summary"]["complete"]
    assert any(
        d["rule_id"] == "PRIV_NETWORK_IMPORT" and d["line"] == 2
        for d in report["diagnostics"]
    )

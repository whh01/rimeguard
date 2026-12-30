"""Lua parallel assignment must preserve original table addresses and result slots."""

from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program_from_sources
from rimeguard.frontend.builder import build_ir_from_source
from rimeguard.frontend.ir import Assign, Call, SetIndex, UnsupportedStmt


def _instructions(source: str):
    module = build_ir_from_source(source, filename="assignment.lua")
    return module.functions[module.top_level_id].blocks[0].instructions


def test_simultaneous_table_rebinding_preserves_nil_diagnostics() -> None:
    def diagnostics(source: str):
        return analyze_nil(analyze_points_to(load_program_from_sources({"mod": source})))

    findings = diagnostics("local x = nil\nx, x.k = {}, 1")
    assert [d.rule_id for d in findings] == ["NIL_DEREF"]
    assert findings[0].span.start_line == 2
    assert diagnostics("local x = {}\nx, x.k = nil, 1") == []


def test_multi_result_call_uses_original_index_and_table() -> None:
    instructions = _instructions("local t, i = {}, 1\nt, i, t[i] = values()")
    call = next(inst for inst in instructions if isinstance(inst, Call))
    store = instructions[-1]
    assert isinstance(store, SetIndex)
    assert store.value == call.dsts[2]
    captured = {
        inst.dst: inst.src
        for inst in instructions[: instructions.index(call)]
        if isinstance(inst, Assign) and inst.dst.is_temp
    }
    assert captured[store.base].name == "t"
    assert captured[store.index].name == "i"


def test_target_calls_precede_rhs_and_run_once() -> None:
    instructions = _instructions("get()[key()] = rhs()")
    calls = [inst for inst in instructions if isinstance(inst, Call)]
    assert [call.callee.name for call in calls] == ["get", "key", "rhs"]
    store = instructions[-1]
    assert isinstance(store, SetIndex)
    assert (store.base, store.index, store.value) == tuple(call.dsts[0] for call in calls)


def test_local_attributes_do_not_consume_assignment_slots() -> None:
    instructions = _instructions("local a <const>, b = 5, 6")
    assert [inst.pretty() for inst in instructions] == ["a = 5", "b = 6"]
    instructions = _instructions("local a <close>, b = open()")
    assert isinstance(instructions[0], UnsupportedStmt)
    assert [v.name for v in instructions[1].dsts] == ["a", "b"]
    instructions = _instructions("local a, -- hello\n b")
    assert [inst.pretty() for inst in instructions] == ["a = nil", "b = nil"]

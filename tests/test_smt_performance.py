"""Semantic and work-count checks for incremental path refinement."""

from rimeguard.analysis import smt_refiner as smt
from rimeguard.analysis.models import Category, Diagnostic, Severity
from rimeguard.analysis.points_to import load_program_from_sources
from rimeguard.frontend.ir import GetField


def _field_checks(source):
    program = load_program_from_sources({"m": source}, attach_harness=False)
    (qfid, fn), = program.functions.items()
    diagnostics = [
        Diagnostic("test", Category.NIL, Severity.HIGH, "nil base", qfid, bb.id, idx)
        for bb in fn.blocks
        for idx, inst in enumerate(bb.instructions)
        if isinstance(inst, GetField)
    ]
    return program, diagnostics


def test_block_shares_enumeration_but_isolates_nil_queries(monkeypatch):
    program, diagnostics = _field_checks("local x = {}; local a=x.foo; local b=y.bar")
    calls = 0
    enumerate_paths = smt._enumerate_bounded_paths

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return enumerate_paths(*args, **kwargs)

    monkeypatch.setattr(smt, "_enumerate_bounded_paths", counted)
    first, second = diagnostics
    result = smt.refine_diagnostics_with_smt(program, [second, first])
    assert calls == 1
    assert result.pruned == [first]
    assert result.kept == [second]
    assert second.smt_status == "VERIFIED_SAT_MODEL"
    assert second.witness == {"global:y": "nil"}


def test_sibling_branches_restore_bindings_and_assertions():
    program, diagnostics = _field_checks(
        "local x, y; if flag then x={}; y=nil else x=nil; y={} end; "
        "local a=x.foo; local b=y.bar"
    )
    result = smt.refine_diagnostics_with_smt(program, diagnostics)
    assert result.stats.verified_sat == 2
    assert result.kept == diagnostics
    x, y = diagnostics
    assert x.witness["global:flag"] in ("nil", "false")
    assert y.witness["global:flag"] in ("true", "<truthy>")


def test_diamond_encodes_common_prefix_once(monkeypatch):
    program, diagnostics = _field_checks(
        "local t={}; if enabled then "
        "if flag then t={} else t={} end; local a=t.foo end"
    )
    fn = program.functions[diagnostics[0].qfunc_id]
    first = fn.blocks[fn.entry_id].instructions[0]
    calls = 0
    encode = smt._PathEncoder.encode_instruction

    def counted(self, inst):
        nonlocal calls
        if inst is first:
            calls += 1
        return encode(self, inst)

    monkeypatch.setattr(smt._PathEncoder, "encode_instruction", counted)
    result = smt.refine_diagnostics_with_smt(program, diagnostics)
    assert result.pruned == diagnostics
    assert calls == 1

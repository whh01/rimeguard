"""Phase 5 tests for ablation toggles and reproducible evaluation."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from runpy import run_path
from shutil import copyfile

import pytest
from typer.testing import CliRunner

from rimeguard.analysis.hotpath import analyze_hotpath
from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program, load_program_from_sources
from rimeguard.analysis.smt_refiner import refine_diagnostics_with_smt
from rimeguard.analysis.taint import analyze_taint
from rimeguard.cli import app

REPO_ROOT = Path(__file__).resolve().parents[1]
NETWORKED_DIR = REPO_ROOT / "benchmarks" / "networked_plugins"
EVALUATOR = REPO_ROOT / "scripts" / "evaluate.py"


def test_nil_ablation_branch_refinement_toggle() -> None:
    prog = load_program_from_sources(
        {
            "guarded": """
                local M = {}
                function M.func(input, seg, env)
                    local f = io.open("demo.txt", "r")
                    if not f then
                        return
                    end
                    return f:read("*a")
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    with_ref = analyze_nil(pts, branch_refinement=True)
    without_ref = analyze_nil(pts, branch_refinement=False)
    assert len(with_ref) == 0
    assert len(without_ref) >= 1


def test_hotpath_ablation_lazy_load_exemption_toggle() -> None:
    prog = load_program_from_sources(
        {
            "lazy": """
                local M = {}
                function M.func(input, seg, env)
                    if not env.loaded then
                        env.f = io.open("dict.txt", "r")
                        env.loaded = true
                    end
                    return env.f
                end
                return M
            """
        }
    )
    pts = analyze_points_to(prog)
    with_exempt = analyze_hotpath(pts, lazy_load_exemption=True)
    without_exempt = analyze_hotpath(pts, lazy_load_exemption=False)
    assert [d.rule_id for d in with_exempt] == ["PERF_LAZY_LOAD_EXEMPT"]
    assert [d.rule_id for d in without_exempt] == ["PERF_HOTPATH_IO"]


def test_networked_plugins_benchmark_full_pipeline_with_smt() -> None:
    prog = load_program(NETWORKED_DIR, attach_harness=True)
    pts = analyze_points_to(prog)
    diags = [
        *analyze_taint(pts).diagnostics,
        *analyze_nil(pts, branch_refinement=True),
        *analyze_hotpath(pts, lazy_load_exemption=True),
    ]
    refined = refine_diagnostics_with_smt(prog, diags)

    # Correlated initialization is handled before SMT, even in the default scan.
    assert not any(
        Path(d.file).name == "guarded_dead_branch.lua" and d.line == 15 for d in diags
    )
    assert refined.stats.pruned_unsat == 4
    assert [(d.line, d.rule_id) for d in refined.pruned if Path(d.file).name == "mode_guard.lua"] == [
        (6, "PERF_HOTPATH_IO")
    ]
    assert [(d.line, d.rule_id) for d in refined.kept if Path(d.file).name == "mode_guard.lua"] == [
        (10, "PERF_HOTPATH_IO")
    ]
    kept_rules = {(Path(d.file).name, d.rule_id) for d in refined.kept}
    assert ("cloud_pinyin_translator.lua", "PRIV_NETWORK_EXFIL") in kept_rules
    assert ("telemetry_commit_logger.lua", "PRIV_NETWORK_EXFIL") in kept_rules
    assert ("telemetry_commit_logger.lua", "PRIV_FILE_WRITE") in kept_rules
    assert ("net_helper.lua", "PRIV_NETWORK_EXFIL") in kept_rules
    assert ("shell_dict_lookup.lua", "PRIV_EXEC") in kept_rules
    assert ("obfuscated_loader.lua", "PRIV_DYNAMIC_EXEC") in kept_rules
    assert ("eager_filter_lag.lua", "PERF_FILTER_BUFFERING") in kept_rules
    assert ("lazy_dict_cache.lua", "PERF_LAZY_LOAD_EXEMPT") in kept_rules
    assert all(fname != "guarded_dead_branch.lua" for fname, _ in kept_rules)
    assert all(fname != "offline_whitelisted_logger.lua" for fname, _ in kept_rules)


def test_cli_scan_ablation_flags() -> None:
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "scan",
            str(NETWORKED_DIR / "lazy_dict_cache.lua"),
            "--no-lazy-load-exemption",
            "--no-branch-refinement",
            "--format",
            "json",
        ],
    )
    assert res.exit_code == 0
    assert "PERF_HOTPATH_IO" in res.stdout
    assert "NIL_" in res.stdout


def test_no_harness_cannot_pass_offline_gate(tmp_path: Path) -> None:
    plugin = tmp_path / "writer.lua"
    plugin.write_text(
        """
        local M = {}
        local file = io.open("fixture-output.txt", "w")
        function M.func(input, seg, env)
            if file then file:write(input) end
        end
        return M
        """,
        encoding="utf-8",
    )
    runner = CliRunner()
    args = ["scan", str(plugin), "--format", "json", "--fail-on-violation"]
    enabled = runner.invoke(app, args)
    assert enabled.exit_code == 1
    assert json.loads(enabled.stdout)["summary"]["privacy_status"] == "OFFLINE_VIOLATION"

    disabled = runner.invoke(app, [*args, "--no-harness"])
    assert disabled.exit_code == 2
    report = json.loads(disabled.stdout)
    assert report["summary"]["privacy_status"] == "INCOMPLETE_SCAN"
    assert report["summary"]["offline_verified"] is False
    assert any("lifecycle harness" in reason for reason in report["summary"]["incomplete_reasons"])


def test_unrelated_notifier_preserves_hot_entries_without_harness() -> None:
    shell = (NETWORKED_DIR / "shell_dict_lookup.lua").read_text(encoding="utf-8")
    notifier = (NETWORKED_DIR / "telemetry_commit_logger.lua").read_text(encoding="utf-8")
    for sources in ({"shell_dict_lookup": shell}, {"shell_dict_lookup": shell, "logger": notifier}):
        prog = load_program_from_sources(sources, attach_harness=False)
        diags = analyze_hotpath(analyze_points_to(prog))
        sites = {
            d.line
            for d in diags
            if d.file == "shell_dict_lookup.lua" and d.rule_id == "PERF_HOTPATH_IO"
        }
        assert sites == {10, 12, 18, 19}


@pytest.mark.parametrize("attach_harness", [True, False])
def test_filter_buffering_tracks_actual_input_iterator(attach_harness: bool) -> None:
    prog = load_program_from_sources(
        {
            "streams": """
                local function buffer(stream)
                    local alias = stream
                    local iter = alias:iter()
                    local buf = {}
                    for cand in iter do table.insert(buf, cand) end
                    for _, cand in ipairs(buf) do yield(cand) end
                end

                return function(input, env)
                    local stream = input
                    local unused = stream:iter()
                    stream = env.secondary_translation
                    local aux = {}
                    for cand in stream:iter() do table.insert(aux, cand) end
                    for _, cand in ipairs(aux) do yield(cand) end
                    buffer(input)
                end
            """
        },
        attach_harness=attach_harness,
    )
    buffering = [
        d.qfunc_id
        for d in analyze_hotpath(analyze_points_to(prog))
        if d.rule_id == "PERF_FILTER_BUFFERING"
    ]
    assert buffering == ["streams::buffer"]


def test_evaluation_scores_individual_diagnostic_sites() -> None:
    evaluator = run_path(str(EVALUATOR))
    run = evaluator["run_single"](NETWORKED_DIR, evaluator["ABLATION_CONFIGS"][0])
    score = evaluator["score_networked_ground_truth"]
    baseline = score(run)
    assert (baseline["tp"], baseline["fp"], baseline["fn"]) == (27, 0, 0)

    missing = ("obfuscated_loader.lua", 10, 16, "PRIV_DYNAMIC_EXEC")
    run["all_actionable_sites"].remove(missing)
    assert ("obfuscated_loader.lua", 5, 13, "PRIV_DYNAMIC_EXEC") in run["all_actionable_sites"]
    result = score(run)
    assert result["fn_items"] == [missing]
    assert result["f1"] < 1.0


@pytest.mark.parametrize("empty_corpus", [False, True])
def test_evaluation_checks_all_corpora_before_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    empty_corpus: bool,
) -> None:
    script = tmp_path / "scripts" / "evaluate.py"
    script.parent.mkdir()
    copyfile(EVALUATOR, script)
    for name in ("real_labels.py", "prediction_review.json"):
        copyfile(EVALUATOR.with_name(name), script.with_name(name))
    first = tmp_path / "benchmarks" / "real_world" / "rime-ice" / "lua"
    first.mkdir(parents=True)
    (first / "plugin.lua").write_text("return {}\n", encoding="utf-8")
    second = tmp_path / "benchmarks" / "real_world" / "rime_wanxiang" / "lua"
    if empty_corpus:
        second.mkdir(parents=True)

    output = tmp_path / "results.json"
    output.write_text("previous results\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(script), "--out", str(output)])
    with pytest.raises(SystemExit) as failure:
        run_path(str(script), run_name="__main__")
    assert failure.value.code == 2
    assert f"No Lua files found in {second}" in capsys.readouterr().err
    assert output.read_text(encoding="utf-8") == "previous results\n"


def test_real_review_excludes_unlabelled_predictions():
    evaluator = run_path(str(EVALUATOR))
    digest = evaluator["ICE_HASH"]
    positive, negative = evaluator["REVIEWED_SITES"][digest]
    fp = min(negative)
    fn = min(positive)
    run = {"all_actionable_sites": [*(positive - {fn}), fp, ("unknown.lua", 1, 1, "NIL_OP")]}
    score = evaluator["score_reviewed_sites"](run, digest)
    assert score["fp_items"] == [fp] and score["fn_items"] == [fn]
    assert score["unreviewed_predictions"] == 1


def test_repeated_evaluation_only_applies_assumptions_to_pinned_tree(tmp_path: Path):
    evaluator = run_path(str(EVALUATOR))
    (tmp_path / "entry.lua").write_text('return pcall(require, "cold_word_drop/turn_down_words")')
    results = evaluator["run_all"]((("rime-ice", tmp_path),), repeat=2)
    entry = results["corpora"]["rime-ice"]
    assert "reviewed_sites" not in entry
    run = entry["runs"]["full_smt"]
    assert run["privacy_gate"] == "INCOMPLETE_SCAN" and not run["assumed_absent"]
    a, b = run["timing_samples_ms"]
    assert run["timing_ms"]["total"] == (a["total"] + b["total"]) / 2

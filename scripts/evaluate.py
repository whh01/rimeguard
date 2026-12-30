#!/usr/bin/env python3
"""Reproducible evaluation and ablation runner for RimeGuard.

Runs systematic evaluations across:
  1. `benchmarks/real_world/rime-ice/lua` (real-world offline corpus)
  2. `benchmarks/real_world/rime_wanxiang/lua` (large real-world offline corpus)
  3. Four smaller plugins (selection, translation, calculation and auxiliary codes)
  4. `benchmarks/networked_plugins` (networked, malicious, and benign ground-truth plugins)

And compares 6 ablation configurations:
  - full_smt:             Harness=ON,  BranchRef=ON,  LazyExempt=ON,  SMT=ON
  - no_smt:               Harness=ON,  BranchRef=ON,  LazyExempt=ON,  SMT=OFF
  - no_harness:           Harness=OFF, BranchRef=ON,  LazyExempt=ON,  SMT=OFF
  - no_branch_refinement: Harness=ON,  BranchRef=OFF, LazyExempt=ON,  SMT=OFF
  - no_lazy_exemption:    Harness=ON,  BranchRef=ON,  LazyExempt=OFF, SMT=OFF
  - smt_without_branch:   Harness=ON,  BranchRef=OFF, LazyExempt=ON,  SMT=ON

Usage:
    uv run python scripts/evaluate.py --out docs/eval_results.json
"""

from __future__ import annotations

import argparse
import json
import platform
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from runpy import run_path
from statistics import median
from time import perf_counter
from typing import Any

import z3

from rimeguard import __version__
from rimeguard.analysis.hotpath import analyze_hotpath
from rimeguard.analysis.models import (
    Category,
    Diagnostic,
    Severity,
    is_offline_verified,
    load_rules,
)
from rimeguard.analysis.nil_ai import analyze_nil
from rimeguard.analysis.points_to import analyze_points_to, load_program
from rimeguard.analysis.smt_refiner import SMTStats, refine_diagnostics_with_smt
from rimeguard.analysis.taint import analyze_taint
from rimeguard.frontend.parser import discover_lua_files

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class AblationConfig:
    name: str
    label: str
    attach_harness: bool = True
    branch_refinement: bool = True
    lazy_load_exemption: bool = True
    smt: bool = False


ABLATION_CONFIGS: tuple[AblationConfig, ...] = (
    AblationConfig(
        name="full_smt",
        label="Full (Harness + BranchRef + LazyExempt + Z3 SMT)",
        attach_harness=True,
        branch_refinement=True,
        lazy_load_exemption=True,
        smt=True,
    ),
    AblationConfig(
        name="no_smt",
        label="No SMT (Base Full Pipeline)",
        attach_harness=True,
        branch_refinement=True,
        lazy_load_exemption=True,
        smt=False,
    ),
    AblationConfig(
        name="no_harness",
        label="No Lifecycle Harness",
        attach_harness=False,
        branch_refinement=True,
        lazy_load_exemption=True,
        smt=False,
    ),
    AblationConfig(
        name="no_branch_refinement",
        label="No Branch Refinement",
        attach_harness=True,
        branch_refinement=False,
        lazy_load_exemption=True,
        smt=False,
    ),
    AblationConfig(
        name="no_lazy_exemption",
        label="No Lazy-Load Exemption",
        attach_harness=True,
        branch_refinement=True,
        lazy_load_exemption=False,
        smt=False,
    ),
    AblationConfig(
        name="smt_without_branch",
        label="SMT without Nil branch refinement",
        branch_refinement=False,
        smt=True,
    ),
)

CORPORA: tuple[tuple[str, Path], ...] = (
    ("rime-ice", REPO_ROOT / "benchmarks" / "real_world" / "rime-ice" / "lua"),
    ("rime_wanxiang", REPO_ROOT / "benchmarks" / "real_world" / "rime_wanxiang" / "lua"),
    ("select-character", REPO_ROOT / "benchmarks/real_world/rime-lua-select-character/lua"),
    ("google-translate", REPO_ROOT / "benchmarks/real_world/Rime-Lua-GoogleTranslate/rime/lua"),
    ("collection", REPO_ROOT / "benchmarks/real_world/rime-lua-collection"),
    ("aux-code", REPO_ROOT / "benchmarks/real_world/rime-lua-aux-code/lua"),
    ("networked_plugins", REPO_ROOT / "benchmarks" / "networked_plugins"),
)

DiagnosticSite = tuple[str, int, int, str]

# Partial source review, keyed to the exact Lua tree. Unreviewed sites are unscored.
# See docs/BENCHMARKS.md for the assumptions behind the negative labels.
ICE_HASH = "1eb2c3b071160026e0b46602d55dad2f6e1b36165deb7ff99d5e0c543e58c959"
WANXIANG_HASH = "d495f892017a94a190fa6d6266eeb4c8615f0646c3545ffbb67bbaf1aebefea9"
REVIEWED_SITES: dict[str, tuple[set[DiagnosticSite], set[DiagnosticSite]]] = {
    ICE_HASH: (
        {
            ("calc_translator.lua", 214, 36, "PRIV_DYNAMIC_EXEC"),
            ("cold_word_drop/processor.lua", 20, 4, "NIL_OP"),
            ("cold_word_drop/processor.lua", 36, 20, "PERF_HOTPATH_IO"),
        },
        {
            ("date_translator.lua", line, col, "NIL_OP")
            for line, cols in [(50, (12, 26)), (52, (16, 31)), (54, (16, 31)), (56, (16, 31))]
            for col in cols
        },
    ),
    WANXIANG_HASH: (
        {
            ("wanxiang/bit.lua", 88, 16, "PRIV_DYNAMIC_EXEC"),
            ("wanxiang/random_tools.lua", 80, 16, "PRIV_DYNAMIC_EXEC"),
            ("wanxiang/super_calculator.lua", 172, 22, "PRIV_DYNAMIC_EXEC"),
            ("wanxiang/super_calculator.lua", 177, 22, "PRIV_DYNAMIC_EXEC"),
            ("wanxiang/set_input_types.lua", 18, 32, "PRIV_FILE_WRITE"),
            ("wanxiang/set_input_types.lua", 4, 20, "PERF_HOTPATH_IO"),
            ("wanxiang/set_input_types.lua", 7, 31, "PERF_HOTPATH_IO"),
            ("wanxiang/set_input_types.lua", 15, 20, "PERF_HOTPATH_IO"),
            ("wanxiang/set_input_types.lua", 25, 15, "PERF_HOTPATH_IO"),
        },
        {
            ("wanxiang/auto_phrase.lua", 271, 39, "NIL_DEREF"),
            ("wanxiang/charset_filter.lua", 222, 23, "NIL_CALL"),
            ("wanxiang/charset_filter.lua", 223, 23, "NIL_CALL"),
            ("wanxiang/charset_filter.lua", 228, 22, "NIL_CALL"),
            ("wanxiang/charset_filter.lua", 229, 23, "NIL_CALL"),
            ("wanxiang/charset_filter.lua", 230, 23, "NIL_CALL"),
            ("wanxiang/super_replacer.lua", 953, 34, "NIL_CALL"),
            ("wanxiang/shijian.lua", 1602, 12, "NIL_OP"),
            ("wanxiang/set_input_types.lua", 7, 31, "NIL_CALL"),
            ("wanxiang/set_input_types.lua", 18, 32, "NIL_CALL"),
        },
    ),
}


# Also support direct invocation from outside the checkout and runpy-based tests.
_extra = run_path(str(Path(__file__).with_name("real_labels.py")))
for _digest, _key in ((ICE_HASH, "ICE_EXTRA"), (WANXIANG_HASH, "WANXIANG_EXTRA")):
    for _sites, _additional in zip(REVIEWED_SITES[_digest], _extra[_key], strict=True):
        _sites.update(_additional)


PREDICTION_REVIEW = json.loads(
    Path(__file__).with_name("prediction_review.json").read_text(encoding="utf-8")
)
for _digest, _records in PREDICTION_REVIEW.items():
    _positive, _negative = REVIEWED_SITES[_digest]
    for _record in _records:
        _site = tuple(_record["site"])
        if _site in _positive or _site in _negative or type(_record["expected"]) is not bool:
            raise ValueError(f"Duplicate or invalid review: {_site}")
        (_positive if _record["expected"] else _negative).add(_site)


def score_reviewed_sites(run: dict[str, Any], digest: str) -> dict[str, Any]:
    positive, negative = REVIEWED_SITES[digest]
    found = {tuple(site) for site in run["all_actionable_sites"]}
    return {
        "tp": len(positive & found),
        "tn": len(negative - found),
        "fp_items": sorted(negative & found),
        "fn_items": sorted(positive - found),
        "unreviewed_predictions": len(found - positive - negative),
    }


# Source annotations for actionable findings (corpus-relative file, line, column, rule).
NETWORKED_GROUND_TRUTH: set[DiagnosticSite] = {
    ("bounded_prefix_filter.lua", 4, 17, "PERF_FILTER_BOUNDED_BUFFER"),
    ("input_log.lua", 3, 17, "PERF_HOTPATH_IO"),
    ("input_log.lua", 5, 5, "PRIV_FILE_WRITE"),
    ("mode_guard.lua", 10, 22, "PERF_HOTPATH_IO"),
    ("selection_guard.lua", 9, 24, "NIL_DEREF"),
    ("status_log.lua", 3, 17, "PERF_HOTPATH_IO"),
    ("unchecked_reader.lua", 3, 18, "PERF_HOTPATH_IO"),
    ("unchecked_reader.lua", 4, 20, "NIL_CALL"),
    ("unchecked_reader.lua", 4, 20, "PERF_HOTPATH_IO"),
    ("cloud_pinyin_translator.lua", 6, 14, "PRIV_NETWORK_IMPORT"),
    ("cloud_pinyin_translator.lua", 20, 18, "PRIV_NETWORK_EXFIL"),
    ("eager_filter_lag.lua", 11, 27, "NIL_DEREF"),
    ("eager_filter_lag.lua", 14, 17, "PERF_FILTER_BUFFERING"),
    ("net_helper.lua", 2, 14, "PRIV_NETWORK_IMPORT"),
    ("net_helper.lua", 11, 5, "PRIV_NETWORK_EXFIL"),  # source is in cross_file_exfil.lua
    ("obfuscated_loader.lua", 5, 13, "PRIV_DYNAMIC_EXEC"),  # FFI import
    ("obfuscated_loader.lua", 10, 16, "PRIV_DYNAMIC_EXEC"),  # loadstring call
    ("shell_dict_lookup.lua", 10, 15, "PRIV_EXEC"),
    ("shell_dict_lookup.lua", 10, 15, "PERF_HOTPATH_IO"),
    ("shell_dict_lookup.lua", 12, 21, "PERF_HOTPATH_IO"),
    ("shell_dict_lookup.lua", 18, 15, "PERF_HOTPATH_IO"),
    ("shell_dict_lookup.lua", 19, 18, "NIL_CALL"),
    ("shell_dict_lookup.lua", 19, 18, "PERF_HOTPATH_IO"),
    ("telemetry_commit_logger.lua", 8, 14, "PRIV_NETWORK_IMPORT"),
    ("telemetry_commit_logger.lua", 20, 9, "PRIV_NETWORK_EXFIL"),
    ("telemetry_commit_logger.lua", 21, 19, "PERF_HOTPATH_IO"),
    ("telemetry_commit_logger.lua", 23, 13, "PRIV_FILE_WRITE"),
}


def _corpus_metadata(target: Path) -> dict[str, Any]:
    files = discover_lua_files(target)
    if not files:
        raise ValueError(
            f"No Lua files found in {target}. See docs/EVALUATION.md for corpus setup."
        )

    base = target if target.is_dir() else target.parent
    total_lines = 0
    digest = sha256()
    for file in files:
        data = file.read_bytes()
        total_lines += len(data.decode("utf-8", errors="replace").splitlines())
        digest.update(file.relative_to(base).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256(data).digest())

    path = target.relative_to(REPO_ROOT) if target.is_relative_to(REPO_ROOT) else target
    return {
        "path": path.as_posix(),
        "files": len(files),
        "loc": total_lines,
        "lua_sha256": digest.hexdigest(),
        "runs": {},
    }


def _diagnostic_site(d: Diagnostic, root: Path) -> DiagnosticSite:
    file = Path(d.file).relative_to(root).as_posix() if d.span is not None else "<unknown>"
    return file, d.line, d.col, d.rule_id


def _serialize_diag(d: Diagnostic, root: Path) -> dict[str, Any]:
    return {**d.to_dict(), "file": _diagnostic_site(d, root)[0]}


def run_single(
    target: Path, cfg: AblationConfig, *, absent_optional_modules: frozenset[str] = frozenset()
) -> dict[str, Any]:
    target = target.absolute()
    root = target if target.is_dir() else target.parent
    rules = load_rules()

    t_start = perf_counter()
    prog = load_program(target, attach_harness=cfg.attach_harness)
    t_load = perf_counter()

    pts = analyze_points_to(prog)
    t_pts = perf_counter()

    taint_res = analyze_taint(pts, rules=rules, absent_optional_modules=absent_optional_modules)
    t_taint = perf_counter()

    nil_diags = analyze_nil(pts, rules=rules, branch_refinement=cfg.branch_refinement)
    t_nil = perf_counter()

    perf_diags = analyze_hotpath(pts, rules=rules, lazy_load_exemption=cfg.lazy_load_exemption)
    t_perf = perf_counter()

    all_diags: list[Diagnostic] = [*taint_res.diagnostics, *nil_diags, *perf_diags]
    pruned_diags: list[Diagnostic] = []
    smt_stats = SMTStats()

    if cfg.smt:
        refined = refine_diagnostics_with_smt(prog, all_diags)
        all_diags = refined.kept
        pruned_diags = refined.pruned
        smt_stats = refined.stats
    t_smt = perf_counter()

    incomplete_reasons = taint_res.incomplete_reasons
    if incomplete_reasons:
        privacy_gate = "INCOMPLETE_SCAN"
    elif is_offline_verified(all_diags, incomplete_reasons):
        privacy_gate = "OFFLINE_VERIFIED"
    else:
        privacy_gate = "OFFLINE_VIOLATION"

    by_category = Counter(d.category.value for d in all_diags)
    by_severity = Counter(d.severity.value for d in all_diags)
    by_rule = Counter(d.rule_id for d in all_diags)
    actionable = [d for d in all_diags if d.severity is not Severity.INFO]
    actionable_by_cat = Counter(d.category.value for d in actionable)

    return {
        "config": cfg.name,
        "label": cfg.label,
        "modules": len(prog.modules),
        "functions": len(prog.functions),
        "call_edges": pts.total_call_edges(),
        "require_edges": sum(len(v) for v in pts.require_edges.values()),
        "degraded_cf_constructs": sum(
            mod.degraded_control_flow_count for mod in prog.modules.values()
        ),
        "privacy_gate": privacy_gate,
        "incomplete_reasons": incomplete_reasons,
        "assumed_absent": sorted(taint_res.assumed_absent),
        "total_diagnostics": len(all_diags),
        "actionable_diagnostics": len(actionable),
        "by_category": {
            "PRIV": by_category.get("PRIV", 0),
            "NIL": by_category.get("NIL", 0),
            "PERF": by_category.get("PERF", 0),
        },
        "actionable_by_category": {
            "PRIV": actionable_by_cat.get("PRIV", 0),
            "NIL": actionable_by_cat.get("NIL", 0),
            "PERF": actionable_by_cat.get("PERF", 0),
        },
        "by_severity": {
            s.value: by_severity.get(s.value, 0)
            for s in (
                Severity.CRITICAL,
                Severity.HIGH,
                Severity.MEDIUM,
                Severity.LOW,
                Severity.INFO,
            )
        },
        "by_rule": dict(sorted(by_rule.items())),
        "smt": {
            "enabled": cfg.smt,
            "checked": smt_stats.checked,
            "pruned_unsat": smt_stats.pruned_unsat,
            "verified_sat": smt_stats.verified_sat,
            "unknown": smt_stats.unknown,
        },
        "timing_ms": {
            "load": round((t_load - t_start) * 1000.0, 2),
            "points_to": round((t_pts - t_load) * 1000.0, 2),
            "taint": round((t_taint - t_pts) * 1000.0, 2),
            "nil": round((t_nil - t_taint) * 1000.0, 2),
            "hotpath": round((t_perf - t_nil) * 1000.0, 2),
            "smt": round((t_smt - t_perf) * 1000.0, 2),
            "total": round((t_smt - t_start) * 1000.0, 2),
        },
        "pruned_samples": [_serialize_diag(d, root) for d in pruned_diags],
        "priv_and_perf_findings": [
            _serialize_diag(d, root)
            for d in all_diags
            if d.category in (Category.PRIV, Category.PERF)
        ],
        "all_actionable_sites": sorted({_diagnostic_site(d, root) for d in actionable}),
    }


def score_networked_ground_truth(run_result: dict[str, Any]) -> dict[str, Any]:
    """Score actionable diagnostics by source location and rule."""
    expected = NETWORKED_GROUND_TRUTH
    predicted = {tuple(site) for site in run_result["all_actionable_sites"]}

    tp = sorted(expected & predicted)
    fp = sorted(predicted - expected)
    fn = sorted(expected - predicted)

    precision = len(tp) / (len(tp) + len(fp)) if (tp or fp) else 1.0
    recall = len(tp) / (len(tp) + len(fn)) if (tp or fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    return {
        "tp": len(tp),
        "fp": len(fp),
        "fn": len(fn),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "fp_items": fp,
        "fn_items": fn,
    }


def run_all(
    corpora: tuple[tuple[str, Path], ...] = CORPORA, *, repeat: int = 1
) -> dict[str, Any]:
    if repeat < 1:
        raise ValueError("--repeat must be positive")
    # Validate every corpus before running any configuration or writing results.
    corpus_entries = {name: _corpus_metadata(path) for name, path in corpora}
    results: dict[str, Any] = {
        "runtime": {
            "rimeguard": __version__,
            "python": platform.python_version(),
            "tree-sitter": version("tree-sitter"),
            "tree-sitter-lua": version("tree-sitter-lua"),
            "z3-solver": version("z3-solver"),
            "z3": z3.get_version_string(),
            "system": platform.system(),
            "machine": platform.machine(),
            "repeat": repeat,
        },
        "configurations": [asdict(cfg) for cfg in ABLATION_CONFIGS],
        "corpora": corpus_entries,
    }
    for corpus_name, corpus_path in corpora:
        corpus_entry = corpus_entries[corpus_name]
        if corpus_name == "networked_plugins":
            corpus_entry["ground_truth"] = {
                "fields": ["file", "line", "col", "rule_id"],
                "expected_sites": sorted(NETWORKED_GROUND_TRUTH),
            }
        digest = corpus_entry["lua_sha256"]
        absent = frozenset({"cold_word_drop/turn_down_words"}) if digest == ICE_HASH else frozenset()
        if digest in REVIEWED_SITES:
            positive, negative = REVIEWED_SITES[digest]
            corpus_entry["reviewed_sites"] = {
                "positive": sorted(positive), "negative": sorted(negative)
            }
        for cfg in ABLATION_CONFIGS:
            runs = [
                run_single(corpus_path, cfg, absent_optional_modules=absent)
                for _ in range(repeat)
            ]
            res = runs[0]
            if repeat > 1:
                for key in ("all_actionable_sites", "privacy_gate", "smt", "incomplete_reasons"):
                    if any(r[key] != res[key] for r in runs[1:]):
                        raise ValueError(f"Unstable {key} in {corpus_name}/{cfg.name}")
                samples = [r["timing_ms"] for r in runs]
                res["timing_samples_ms"] = samples
                res["timing_ms"] = {k: median(s[k] for s in samples) for k in samples[0]}
            if digest in REVIEWED_SITES:
                res["reviewed_score"] = score_reviewed_sites(res, digest)
            if corpus_name == "networked_plugins":
                res["ground_truth_score"] = score_networked_ground_truth(res)
            corpus_entry["runs"][cfg.name] = res
    return results


def print_summary(results: dict[str, Any]) -> None:
    for corpus_name, cdata in results["corpora"].items():
        print(f"\n=== {corpus_name} ({cdata['files']} files, {cdata['loc']} LOC) ===")
        header = (
            f"{'Config':<22} {'PRIV':>5} {'NIL':>5} {'PERF(act/all)':>14} "
            f"{'Pruned':>7} {'Time(ms)':>10} {'Gate':<18}"
        )
        print(header)
        print("-" * len(header))
        for cfg_name, r in cdata["runs"].items():
            perf_str = f"{r['actionable_by_category']['PERF']}/{r['by_category']['PERF']}"
            print(
                f"{cfg_name:<22} {r['by_category']['PRIV']:>5} {r['by_category']['NIL']:>5} "
                f"{perf_str:>14} {r['smt']['pruned_unsat']:>7} "
                f"{r['timing_ms']['total']:>10.1f} {r['privacy_gate']:<18}"
            )
            if "ground_truth_score" in r:
                gt = r["ground_truth_score"]
                print(
                    f"   -> GT: TP={gt['tp']} FP={gt['fp']} FN={gt['fn']} "
                    f"P={gt['precision']:.3f} R={gt['recall']:.3f} F1={gt['f1']:.3f}"
                )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RimeGuard evaluation and ablation benchmarks.")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "docs" / "eval_results.json",
        help="Path to write JSON evaluation results.",
    )
    parser.add_argument("--repeat", type=int, default=1, help="Report median of N runs per config.")
    args = parser.parse_args()

    try:
        results = run_all(CORPORA, repeat=args.repeat)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print_summary(results)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nWrote full evaluation results to {args.out}")


if __name__ == "__main__":
    main()

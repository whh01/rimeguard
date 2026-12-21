"""Exercise performance guardrails without relying on runner speed."""

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/benchmark.py"
BENCH = run_path(str(SCRIPT))


def test_benchmark_measurement(tmp_path):
    out = tmp_path / "results.json"
    subprocess.run(
        [sys.executable, str(SCRIPT), "--repeat", "1", "--out", str(out)],
        check=True,
        cwd=tmp_path,
    )
    result = json.loads(out.read_text("utf-8"))
    reference = json.loads(BENCH["BASELINE"].read_text("utf-8"))["cases"]
    for name, run in result["cases"].items():
        assert run["lua_sha256"] == reference[name]["lua_sha256"]
        assert run["samples"] == [run["median"]]
        assert run["median"]["elapsed_ms"] > 0 and run["median"]["peak_rss_mib"] > 0
    assert result["cases"]["networked_smt"]["smt_checked"] == 33
    assert result["cases"]["large"]["modules"] == 64


def test_benchmark_budgets_and_workload_identity():
    reference = json.loads(BENCH["BASELINE"].read_text("utf-8"))["cases"]
    current = deepcopy(reference)
    compare = BENCH["compare"]
    assert compare(current, reference) == []
    for metric, (floor, factor) in BENCH["BUDGETS"].items():
        old = reference["large"]["median"][metric]
        limit = max(floor, old * factor)
        current["large"]["median"][metric] = limit
        assert compare(current, reference) == []
        current["large"]["median"][metric] += 1
        (failure,) = compare(current, reference)
        assert metric in failure
        current["large"]["median"][metric] = old
    current["large"]["modules"] -= 1
    with pytest.raises(ValueError, match="modules"):
        compare(current, reference)


@pytest.mark.parametrize("args", [["--repeat", "0"], ["--check", "--out", str(BENCH["BASELINE"])]])
def test_invalid_benchmark_args(args):
    result = subprocess.run([sys.executable, str(SCRIPT), *args], check=False, capture_output=True)
    assert result.returncode == 2

"""Keep quality checks effective when build or workflow configuration changes."""

import re
from pathlib import Path
from runpy import run_path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_coverage_floors_are_independent():
    gate = run_path(str(ROOT / "scripts/check_coverage.py"))
    totals = {
        "num_statements": 100,
        "covered_lines": gate["FLOORS"]["statements"],
        "num_branches": 100,
        "covered_branches": gate["FLOORS"]["branches"],
    }
    assert gate["check"](totals)
    for metric in ("covered_lines", "covered_branches"):
        assert not gate["check"]({**totals, metric: totals[metric] - 1})
    assert not gate["check"]({**totals, "num_branches": 0, "covered_branches": 0})


@pytest.mark.skipif(not (ROOT / ".github").exists(), reason="workflows absent from sdist")
def test_external_actions_are_pinned_and_checkout_drops_credentials():
    workflows = list((ROOT / ".github/workflows").glob("*.y*ml"))
    assert workflows
    for path in workflows:
        workflow = yaml.safe_load(path.read_text("utf-8"))
        for job in workflow["jobs"].values():
            for item in (job, *job.get("steps", [])):
                action = item.get("uses", "")
                if not action or action.startswith("./"):
                    continue
                assert re.fullmatch(r"[^@]+@[a-f0-9]{40}", action), (path, action)
                if action.startswith("actions/checkout@"):
                    assert item["with"]["persist-credentials"] is False

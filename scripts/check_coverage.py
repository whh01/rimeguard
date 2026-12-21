"""Report the last coverage run and enforce separate statement and branch floors."""

import json
from pathlib import Path

from coverage import Coverage

FLOORS = {"statements": 94, "branches": 88}


def check(totals: dict[str, int]) -> bool:
    passed = True
    for kind, floor in FLOORS.items():
        covered = totals["covered_lines" if kind == "statements" else "covered_branches"]
        count = totals[f"num_{kind}"]
        if count <= 0:
            print(f"No {kind} measured. Check the coverage configuration.")
            return False
        print(f"{kind}: {covered}/{count} ({100 * covered / count:.2f}%, minimum {floor}%)")
        if covered * 100 < floor * count:
            passed = False
    return passed


if __name__ == "__main__":
    cov = Coverage()
    cov.load()
    cov.report()
    output = Path("reports/coverage.json")
    output.parent.mkdir(exist_ok=True)
    cov.json_report(outfile=str(output))
    totals = json.loads(output.read_text("utf-8"))["totals"]
    raise SystemExit(0 if check(totals) else 1)

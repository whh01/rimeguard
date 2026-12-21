"""Check an installed wheel from outside the checkout using its own Python."""

import json
import re
import shutil
import subprocess
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import rimeguard
from rimeguard.analysis.models import default_rules_path

ROOT = Path(__file__).resolve().parents[1]


def check(condition: bool, detail: str) -> None:
    if not condition:
        raise SystemExit(detail)


def main() -> None:
    prefix = Path(sys.prefix).resolve()
    package = Path(rimeguard.__file__).resolve().parent
    check(not prefix.is_relative_to(ROOT), "Use a fresh virtualenv outside the checkout")
    check(package.is_relative_to(prefix), f"Unexpected package location: {package}")

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    expected = project["version"]
    check(version("rimeguard") == rimeguard.__version__ == expected, "Version mismatch")
    rules = default_rules_path().resolve()
    check(rules == package / "rules/rime_default.yaml", f"Unexpected rules file: {rules}")
    check(rules.read_bytes() == (ROOT / "rules/rime_default.yaml").read_bytes(), "Rules differ")

    schema = package / "report/scan-v1.schema.json"
    check(schema.is_file(), "Missing JSON report schema")
    check(schema.read_bytes() == (ROOT / "src/rimeguard/report" / schema.name).read_bytes(),
          "Schema differs from source")

    cli = Path(sys.executable).with_name("rimeguard.exe" if sys.platform == "win32" else "rimeguard")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        result = subprocess.run([cli, "version"], cwd=work, text=True, capture_output=True, check=True)
        check(result.stdout.strip() == f"RimeGuard v{expected}", "CLI version mismatch")
        cases = (
            ("offline_whitelisted_logger.lua", 0, "OFFLINE_VERIFIED"),
            ("cloud_pinyin_translator.lua", 1, "OFFLINE_VIOLATION"),
            ("incomplete.lua", 2, "INCOMPLETE_SCAN"),
        )
        for name, code, status in cases:
            if code == 2:
                (work / name).write_text("return require('missing_dependency')", encoding="utf-8")
            else:
                shutil.copyfile(ROOT / "benchmarks/networked_plugins" / name, work / name)
            result = subprocess.run(
                [cli, "scan", name, "--smt", "--format", "json", "--fail-on-violation"],
                cwd=work,
                check=False,
                capture_output=True,
                text=True,
            )
            check(result.returncode == code, f"{name}: exit {result.returncode}, {result.stderr}")
            check(not result.stderr, f"{name}: unexpected stderr: {result.stderr}")
            report = json.loads(result.stdout)
            check(report["schema_version"] == 1, "Unexpected schema version")
            check(report["tool_version"] == expected, "Unexpected report version")
            check(bool(re.fullmatch("[0-9a-f]{64}", report["rules_sha256"])), "Bad rule digest")
            summary = report["summary"]
            check(summary["privacy_status"] == status, f"{name}: {summary}")
            check(summary["complete"] is (code != 2), f"{name}: {summary}")
            check(summary["offline_verified"] is (code == 0), f"{name}: {summary}")
            check(report["smt"]["enabled"], "Expected SMT")
            if code == 1:
                rules_hit = {d["rule_id"] for d in report["diagnostics"]}
                check("PRIV_NETWORK_EXFIL" in rules_hit, f"Unexpected findings: {rules_hit}")
            if code == 2:
                check("missing_dependency" in str(summary["incomplete_reasons"]), str(summary))
            print(f"{name}: {status} (exit {code})")


        # Exercise the packaged CLI from a project with its own TOML and baseline.
        plugin = work / "example.lua"
        plugin.write_text('load("return 1")\n', encoding="utf-8")
        subprocess.run(
            [cli, "scan", plugin.name, "--write-baseline", "base.json", "--format", "json"],
            cwd=work, capture_output=True, check=True,
        )
        (work / "rimeguard.toml").write_text(
            'format="sarif"\nbaseline="base.json"\nfail_on_new=true\n', encoding="utf-8"
        )
        for code in (0, 1):
            if code:
                plugin.write_text('load("return 2")\n', encoding="utf-8")
            result = subprocess.run([cli, "scan", plugin.name], cwd=work, capture_output=True, check=False)
            check(result.returncode == code, f"Unexpected baseline gate: {result.returncode}")
            document = json.loads(result.stdout)
            check(document["version"] == "2.1.0", "Expected SARIF")
            state = document["runs"][0]["results"][0]["baselineState"]
            check(state == ("new" if code else "unchanged"), "Unexpected baseline state")
            print(f"SARIF: {state} (exit {code})")


if __name__ == "__main__":
    main()

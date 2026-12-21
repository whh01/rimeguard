"""Offline speed and memory smoke checks on fixed Lua workloads."""

import argparse
import json
import os
import platform
import subprocess
import sys
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "docs/performance_baseline.json"
# Maximum of an absolute floor and a multiple of the baseline median.
BUDGETS = {"elapsed_ms": (500, 8), "peak_rss_mib": (256, 3)}


def generate_plugins(directory: Path) -> None:
    """Stress the front end and interprocedural analysis without requiring downloads."""
    for index in range(64):
        helpers = "".join(
            f"local function get{i}(env)\n"
            f"  local item = env.slot{i}\n"
            "  if not item then return '' end\n"
            "  return item.value or ''\nend\n"
            for i in range(12)
        )
        calls = " .. ".join(f"get{i}(env)" for i in range(12))
        code = helpers + f"return {{func = function(input, seg, env) return {calls} end}}\n"
        (directory / f"plugin_{index}.lua").write_bytes(code.encode())


def corpus_id(directory: Path) -> str:
    digest = sha256()
    for file in sorted(directory.rglob("*.lua")):
        digest.update(file.relative_to(directory).as_posix().encode() + b"\0")
        digest.update(sha256(file.read_bytes().replace(b"\r\n", b"\n")).digest())
    return digest.hexdigest()


def peak_rss_mib() -> float:
    if sys.platform == "win32":
        import ctypes as ct

        # PROCESS_MEMORY_COUNTERS: two DWORDs followed by eight SIZE_Ts.
        class Counters(ct.Structure):
            _fields_ = [("size", ct.c_uint32), ("faults", ct.c_uint32), ("sizes", ct.c_size_t * 8)]

        counters = Counters()
        handle = ct.windll.kernel32.GetCurrentProcess
        handle.restype = ct.c_void_p
        if not ct.windll.psapi.GetProcessMemoryInfo(
            ct.c_void_p(handle()), ct.byref(counters), ct.sizeof(counters)
        ):
            raise ct.WinError()
        return counters.sizes[0] / (1024 * 1024)

    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)


def worker(directory: Path, config: str) -> None:
    from evaluate import ABLATION_CONFIGS, run_single

    result = run_single(directory, next(c for c in ABLATION_CONFIGS if c.name == config))
    if result["incomplete_reasons"]:
        raise ValueError("Benchmark scan incomplete")
    print(
        json.dumps(
            {
                "elapsed_ms": result["timing_ms"]["total"],
                "peak_rss_mib": round(peak_rss_mib(), 2),
                "modules": result["modules"],
                "functions": result["functions"],
                "smt_checked": result["smt"]["checked"],
            }
        )
    )


def measure(directory: Path, config: str, repeat: int) -> dict:
    samples = []
    for _ in range(repeat):
        raw = subprocess.check_output(
            [sys.executable, __file__, "--worker", str(directory), config],
            env={**os.environ, "PYTHONHASHSEED": "0"},
            timeout=30,
        )
        samples.append(json.loads(raw))
    sizes = {k: samples[0][k] for k in ("modules", "functions", "smt_checked")}
    if any(sample[k] != v for sample in samples for k, v in sizes.items()):
        raise ValueError("Workload changed between runs")
    return {
        "lua_sha256": corpus_id(directory),
        **sizes,
        "samples": [{k: sample[k] for k in BUDGETS} for sample in samples],
        "median": {k: median(s[k] for s in samples) for k in BUDGETS},
    }


def compare(current: dict, reference: dict) -> list[str]:
    if current.keys() != reference.keys():
        raise ValueError("Benchmark cases changed")
    failures = []
    for name, run in current.items():
        old = reference[name]
        for key in ("lua_sha256", "modules", "functions", "smt_checked"):
            if run[key] != old[key]:
                raise ValueError(f"{name}: changed {key}, review baseline")
        for key, (floor, factor) in BUDGETS.items():
            limit = max(floor, factor * old["median"][key])
            value = run["median"][key]
            if value > limit:
                failures.append(f"{name}: {key} {value:.2f} exceeds {limit:.2f}")
    return failures


def main() -> int:
    from rimeguard import __version__

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--check", action="store_true", help="Compare against the committed baseline"
    )
    parser.add_argument("--worker", nargs=2, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), args.worker[1])
        return 0
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    if args.check and args.out and args.out.resolve() == BASELINE.resolve():
        parser.error("Cannot overwrite the reference during comparison")

    try:
        with TemporaryDirectory() as tmp:
            generate_plugins(Path(tmp))
            cases = {
                "networked_smt": measure(
                    ROOT / "benchmarks/networked_plugins", "full_smt", args.repeat
                ),
                "large": measure(Path(tmp), "no_smt", args.repeat),
            }
        failures = (
            compare(cases, json.loads(BASELINE.read_text("utf-8"))["cases"]) if args.check else []
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))

    result = {
        "rimeguard": __version__,
        "python": platform.python_version(),
        "system": platform.system(),
        "arch": platform.machine(),
        "packages": {p: version(p) for p in ("tree-sitter", "tree-sitter-lua", "z3-solver")},
        "cases": cases,
    }
    output = json.dumps(result, indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    for message in failures:
        print(message, file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())

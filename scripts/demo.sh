#!/usr/bin/env bash
set -euo pipefail

# RimeGuard End-to-End Offline Demo
# Usage: bash scripts/demo.sh [output_dir]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${1:-$ROOT_DIR/reports/demo}"
mkdir -p "$OUT_DIR"

if [[ -x "$ROOT_DIR/.venv/bin/rimeguard" ]]; then
    RG=("$ROOT_DIR/.venv/bin/rimeguard")
elif command -v rimeguard >/dev/null 2>&1; then
    RG=("rimeguard")
else
    RG=("uv" "run" "--offline" "--no-sync" "rimeguard")
fi

banner() {
    printf '\n====================================================================\n'
    printf '  %s\n' "$1"
    printf '====================================================================\n'
}

expect_exit() {
    local expected="$1"
    shift
    local rc=0
    set +e
    "$@"
    rc=$?
    set -e
    if [[ "$rc" -ne "$expected" ]]; then
        printf '[FAIL] Expected exit code %s, got %s\n' "$expected" "$rc" >&2
        exit 1
    fi
    printf '[OK] Verified expected exit code: %s\n' "$rc"
}

cd "$ROOT_DIR"

banner "RimeGuard End-to-End Offline Demo ($( "${RG[@]}" version ))"
printf 'Output directory: %s\n' "$OUT_DIR"

banner "1/5 Clean Offline Plugin CI Gate (expect OFFLINE_VERIFIED, exit 0)"
expect_exit 0 "${RG[@]}" scan \
    benchmarks/networked_plugins/offline_whitelisted_logger.lua \
    --smt --show-info --fail-on-violation

banner "2/5 Malicious Networked Plugin CI Gate (expect OFFLINE_VIOLATION, exit 1)"
expect_exit 1 "${RG[@]}" scan \
    benchmarks/networked_plugins/cloud_pinyin_translator.lua \
    --smt --verbose --fail-on-violation

banner "3/5 Full Benchmark Scan with Z3 SMT Refinement (PRIV + NIL + PERF + PRUNED_UNSAT)"
"${RG[@]}" scan benchmarks/networked_plugins --smt --show-info --verbose

banner "4/5 Export Audit Reports (Markdown / JSON) and Graphviz DOT (CFG / Call Graph)"
"${RG[@]}" scan benchmarks/networked_plugins \
    --smt --show-info --format markdown --out "$OUT_DIR/networked_report.md"
"${RG[@]}" scan benchmarks/networked_plugins \
    --smt --show-info --format json --out "$OUT_DIR/networked_report.json"
"${RG[@]}" cfg benchmarks/synthetic/sample_rime_plugin.lua \
    --out "$OUT_DIR/sample_cfg.dot"
"${RG[@]}" cg benchmarks/networked_plugins \
    --out "$OUT_DIR/networked_cg.dot"

for artifact in \
    "$OUT_DIR/networked_report.md" \
    "$OUT_DIR/networked_report.json" \
    "$OUT_DIR/sample_cfg.dot" \
    "$OUT_DIR/networked_cg.dot"
do
    if [[ ! -s "$artifact" ]]; then
        printf '[FAIL] Expected non-empty artifact: %s\n' "$artifact" >&2
        exit 1
    fi
done
printf '[OK] All 4 report/graph artifacts generated and verified non-empty.\n'

banner "5/5 Optional Real-World Rime Corpus Scan (rime-ice)"
if [[ -d "$ROOT_DIR/benchmarks/real_world/rime-ice/lua" ]]; then
    "${RG[@]}" scan benchmarks/real_world/rime-ice/lua \
        --smt --format markdown --out "$OUT_DIR/rime_ice_report.md"
    "${RG[@]}" scan benchmarks/real_world/rime-ice/lua --smt
    printf '[OK] Real-world rime-ice scan completed -> %s/rime_ice_report.md\n' "$OUT_DIR"
else
    printf '[SKIP] benchmarks/real_world/rime-ice/lua not found locally.\n'
    printf '       See docs/EVALUATION.md#1-评测语料与复现 to clone pinned snapshots.\n'
fi

banner "Demo Completed Successfully"
printf 'Artifacts written to: %s\n' "$OUT_DIR"
ls -lh "$OUT_DIR"

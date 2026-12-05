# RimeGuard

> Static privacy, nil-safety, and keystroke hot-path analyzer for the Rime Lua (`librime-lua`) plugin ecosystem.

RimeGuard analyzes Rime Lua plugins **statically without executing target scripts**, targeting three practical engineering risks in offline input method plugins:

1. **Privacy Exfiltration & Offline Gate (`PRIV`)** — Interprocedural table-field taint analysis tracking keystroke, context, candidate, and local file data toward network sinks (`socket.http`, `curl`), shell execution (`os.execute`, `io.popen`), dynamic code loading (`load`, `loadstring`, `ffi`), or non-whitelisted disk writes. Produces deterministic `OFFLINE_VERIFIED` / `OFFLINE_VIOLATION` / `INCOMPLETE_SCAN` CI gates.
2. **Runtime Nil Crashes (`NIL`)** — Flow- and branch-sensitive abstract interpretation over the 4-element Nil lattice $\{\bot, \text{Nil}, \text{NonNil}, \top\}$, accurately handling Lua idioms (`if not x then return end`, `x or default`, `x and x.f`, `assert(x)`) and `librime-lua` nullable APIs (`get_selected_candidate`, `get_string`, `io.open`, `string.match`, `tonumber`).
3. **Keystroke Hot-Path Lag (`PERF`)** — Call-graph reachability from keystroke callbacks (`translator.func`, `filter.func`, `processor.func`, `connect` event listeners) to blocking I/O, with **control-dependence lazy-load cache exemption** and **filter eager-buffering (`input:iter()`) detection**.
4. **Demand-Driven Z3 SMT Path Refinement** — Over-approximate Z3 path feasibility checking that soundly prunes infeasible false positives (`PRUNED_UNSAT`) and emits candidate witnesses (`VERIFIED_SAT_MODEL`).

---

## Architecture

```mermaid
flowchart LR
    A["Lua Plugins / Directory"] --> B["Frontend<br/>tree-sitter-lua"]
    B --> C["IR & CFG Builder<br/>TAC + Rime Lifecycle Harness"]
    C --> D["Points-to & Call Graph<br/>Table Fields + require()"]
    D --> E1["Privacy Taint"]
    D --> E2["Nil Abstract Interpreter"]
    D --> E3["Hot-Path Analyzer"]
    E1 --> F["Z3 Path Refiner"]
    E2 --> F
    E3 --> G["Reporter<br/>Rich CLI / JSON / Markdown / DOT"]
    F --> G
```

Key architectural mechanisms:
- **Rime Lifecycle Harness (`synthetic_main`)**: Automatically synthesizes `module_top_level() -> init(env) -> while(*) { func(...); callbacks(...) } -> fini(env)` sharing one abstract `env` table object so state initialized in `init` flows cleanly into hot-path callbacks.
- **Zero-Crash Real-World Frontend**: Unsupported corner syntax (e.g., `goto`/`label`) degrades conservatively into explicit IR placeholders rather than crashing, and propagates to `INCOMPLETE_SCAN` so soundness is never silently compromised.

---

## Quickstart

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Sync environment & dev dependencies
uv sync --locked --extra dev

# 2. Run test suite & linter
uv run pytest
uv run ruff check src tests scripts

# 3. Scan a plugin or Rime lua/ directory (with Rich terminal output)
uv run rimeguard scan benchmarks/networked_plugins --smt --show-info --verbose

# 4. Export Markdown / JSON reports or enforce CI offline gate
uv run rimeguard scan benchmarks/networked_plugins --smt --format markdown --out report.md
uv run rimeguard scan benchmarks/networked_plugins/offline_whitelisted_logger.lua --fail-on-violation

# 5. Export CFG or Interprocedural Call Graph as Graphviz DOT
uv run rimeguard cfg benchmarks/synthetic/sample_rime_plugin.lua --out cfg.dot
uv run rimeguard cg benchmarks/networked_plugins --out cg.dot
```

With `--fail-on-violation`, incomplete scans exit with code 2 and complete scans with HIGH or CRITICAL findings exit with code 1. `--no-harness` marks a `scan` as incomplete and remains available for ablation. Single-file scans follow local literal dependencies. Unresolved imports outside the modeled libraries make a scan incomplete.

To reproduce all 15 Phase 5 runs, prepare the two pinned snapshots from the [corpus setup guide](docs/EVALUATION.md#1-评测语料与复现). The evaluator checks all three corpora before replacing the output.

```bash
uv run python scripts/evaluate.py --out docs/eval_results.json
```

### CLI Commands Overview

| Command | Description |
| :--- | :--- |
| `rimeguard scan <path>` | Full static analysis (`PRIV` + `NIL` + `PERF`) with optional `--smt`, `--format {rich,json,markdown}`, `--out`, `--fail-on-violation`, and ablation flags (`--no-harness`, `--no-branch-refinement`, `--no-lazy-load-exemption`). |
| `rimeguard cg <path>` | Run Andersen-style table-field points-to analysis, cross-file `require()` resolution, and export Call Graph DOT. |
| `rimeguard cfg <path>` | Build TAC IR + CFG (with optional `--no-harness`) and export per-function or module DOT graphs. |
| `rimeguard inspect <path>` | Parse Lua files with `tree-sitter-lua` and report syntax health + AST node frequency. |

---

## Evaluation & Ablation Highlights

All 15 runs completed across **67 Lua files (24,985 LOC, 1,262 IR functions)**. Both real-world snapshots reported `INCOMPLETE_SCAN` due to degraded control flow and unresolved dependencies. The synthetic benchmark scores 18 labeled findings by relative path, line, column, and rule ID.

| Corpus | Files / LOC | Base Time (ms) | With SMT (ms) | Z3 Pruned / Checked | Full Pipeline Findings |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`rime-ice`** | 29 / 2,708 | 115.9 | 1,066.6 | **2 / 34** | 1 dynamic execution, 30 Nil, and 1 hot-path I/O diagnostic |
| **`rime_wanxiang`** | 28 / 22,036 | 1,533.0 | 41,027.7 | **31 / 205** | 5 privacy, 163 Nil, and 6 hot-path I/O diagnostics |
| **`networked_plugins`** | 10 / 241 | 5.6 | 83.4 | **4 / 23** | All 18 labeled findings matched |

### Ablation Summary on Ground-Truth `networked_plugins` & Real-World Corpora

`No SMT` is the baseline for each single-feature comparison. The real-world columns count diagnostics, and the synthetic metrics cover the labeled examples.

| Configuration | `rime-ice` NIL | `rime_wanxiang` NIL | `rime_wanxiang` PERF | `networked_plugins` P / R / **F1** |
| :--- | :---: | :---: | :---: | :---: |
| **Full + Z3 SMT** | **30** | **163** | **6** | **1.000 / 1.000 / 1.000** |
| No SMT | 32 | 194 | 6 | 0.818 / 1.000 / 0.900 |
| No Lifecycle Harness | 32 | 185 | 6 | 0.652 / 0.833 / 0.732 |
| No Branch Refinement | 72 | 545 | 6 | 0.600 / 1.000 / 0.750 |
| No Lazy-Load Exemption | 32 | 194 | 6 | 0.783 / 1.000 / 0.878 |

See the full report in [docs/EVALUATION.md](docs/EVALUATION.md) and raw metrics in [docs/eval_results.json](docs/eval_results.json).

---

## Documentation
- [Sample Audit Report (Markdown + Mermaid + Z3)](docs/SAMPLE_REPORT.md)
- [Evaluation & Ablation Report (Phase 5)](docs/EVALUATION.md)
- [Technical Specification & Roadmap](docs/SPEC.md)
- [Real-World Corpus Baseline (Phase 0)](docs/CORPUS_BASELINE.md)
- [Lua & Rime Plugin Quick Cheatsheet](docs/LUA_RIME_CHEATSHEET.md)
- [CI Workflow Example (GitHub Actions)](.github/workflows/ci.yml)
- [Multi-Agent Collaboration Guide](AGENTS.md)

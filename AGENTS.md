# AGENTS.md — RimeGuard Collaborator Guide

This repository is developed collaboratively by the user and multiple coding agents (e.g., Antigravity and Codex). Read this file first before making architectural or code changes.

## Project Summary
**RimeGuard** is a static program analysis tool for the Rime Lua (`librime-lua`) plugin ecosystem (and extensible to embedded Lua plugins). It targets three real-world issues:
1. **Privacy Exfiltration** (Interprocedural Taint Analysis)
2. **Runtime Nil Crashes** (Branch-Sensitive Nil Abstract Interpretation)
3. **Keystroke Hot-Path Lag** (Hot-Path Reachability + Control-Dependence Guarded Lazy-Load Exemption + Filter Streaming-Break Detection)
4. **SMT Path Refinement** (Demand-driven Z3 over-approximate feasibility checking & candidate counterexamples)

See [docs/SPEC.md](docs/SPEC.md) for the full specification and schedule (deadline: **2026-12-22**).

## Environment & Commands
- **Python**: `3.11` (managed with `uv`, virtualenv at `.venv/`)
- **Install / sync dependencies**:
  ```bash
  uv sync --extra dev
  ```
- **Run tests**:
  ```bash
  uv run pytest
  ```
- **Lint / format check**:
  ```bash
  uv run ruff check src tests
  ```
- **Run CLI**:
  ```bash
  uv run rimeguard --help
  ```

## Architecture & Coding Conventions
- Keep modules strictly separated across layers:
  - `src/rimeguard/frontend/`: `tree-sitter-lua` parsing (`parser.py`), TAC IR + CFG (`ir.py`, `builder.py`), Rime lifecycle harness (`harness.py`).
  - `src/rimeguard/analysis/`: Andersen-style table points-to + Call Graph (`points_to.py`), taint (`taint.py`), nil abstract interpretation (`nil_ai.py`), hot-path (`hotpath.py`), Z3 path refiner (`smt_refiner.py`).
  - `src/rimeguard/report/`: Rich CLI output, JSON/Markdown+Mermaid reporters, DOT exporters.
- **Never crash on real-world Lua**: unsupported corner syntax (e.g., `goto`, coroutines) must degrade gracefully into a conservative IR placeholder (`UnsupportedStmt` / `OpaqueExpr`) with a warning counter, never raise an unhandled exception.
- **Preserve source spans**: every IR instruction and diagnostic must carry `(file, line, col)` metadata so reports can highlight exact source snippets and traces.
- **Rime Lifecycle Harness**: always model `module_top_level() -> init(env) -> while(*) { func(...); callbacks(...) } -> fini(env)` sharing one abstract `env` table object so `env.*` state initialized in `init` flows cleanly into `func`.
- **Lua-specific semantics required for low false positives**:
  - `local x = a or default` returns the *value* of operands, not a boolean; desugar into CFG branches so `NonNil` fallback yields `NonNil`.
  - `if not x then return end` (guard clauses) must refine `x` to `NonNil` on the fall-through path.
  - `obj:m(a)` desugars to `obj.m(obj, a)` without evaluating `obj` twice.
- **Z3 Soundness Discipline**: use partial over-approximate encoding (model simple booleans, nil checks, scalar/config comparisons; leave complex Lua tables/APIs as unconstrained symbolic variables). `UNSAT` safely prunes false positives; `SAT` is reported as a *candidate witness* (`VERIFIED_SAT_MODEL`), not an unconditional concrete proof.

## Current Progress
- [x] **Phase 0**: Project skeleton, Python 3.11 `.venv`, `tree-sitter-lua` parser wrapper, starter rules & docs
- [x] **Phase 1**: TAC IR, CFG builder, Rime Lifecycle Harness, DOT export
- [x] **Phase 2**: Table-field points-to analysis, `require` resolution, interprocedural Call Graph
- [x] **Phase 3**: Nil Abstract Interpreter, Interprocedural Privacy Taint, Hot-Path Analyzer, Synthetic Benchmark (25–30 cases)
- [x] **Phase 4**: Z3 Path Refiner, Rich CLI + JSON/Markdown reports
- [x] **Phase 5**: Real-world evaluation (`rime-ice`, `rime_wanxiang`, networked plugins), ablation study, polished README & docs

# RimeGuard

[简体中文](README.md) · [Demo](docs/DEMO.md) · [Sample report](docs/SAMPLE_REPORT.md)

[![Version v0.1.1](https://img.shields.io/badge/version-v0.1.1-5865AB)](https://github.com/whh01/rimeguard/releases/tag/v0.1.1)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![CI](https://img.shields.io/badge/CI-Linux%20%7C%20macOS-43556B)](https://github.com/whh01/rimeguard/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-287850)](LICENSE)

RimeGuard checks Rime Lua plugins without running the scripts or starting an input method. It traces input and candidate text to network calls, commands and files, flags potential nil accesses, and looks for blocking I/O and candidate buffering in keystroke callbacks.

## Install

**[Wheel](https://github.com/whh01/rimeguard/releases/tag/v0.1.1)** · With the v0.1.1 wheel in your working directory, use a Python 3.11+ virtual environment.

```bash
python -m pip install ./rimeguard-0.1.1-py3-none-any.whl
rimeguard --help
```

**Source** · With repository access and uv installed, sync the locked dependencies and scan a bundled example.

```bash
git clone https://github.com/whh01/rimeguard.git
cd rimeguard
uv sync --locked
uv run rimeguard scan benchmarks/networked_plugins/unchecked_reader.lua --smt
```

Expect two hot-path I/O findings and one call on a possibly nil file handle. See the [review walkthrough](docs/CASE_STUDY.md) in Chinese.

## Scan a plugin

Replace `lua/` with a directory or a Lua file. Prefix each command with `uv run` when working from source.

```bash
rimeguard scan lua/ --verbose
rimeguard scan lua/ --smt --format markdown --out report.md
rimeguard scan lua/ --format json --out report.json --fail-on-violation
```

The report field `summary.privacy_status` considers scan completeness and **HIGH or CRITICAL privacy findings**. Complete scans return `OFFLINE_VERIFIED` when there are none and `OFFLINE_VIOLATION` otherwise. An `INCOMPLETE_SCAN` takes precedence, for example when imports are unresolved, control flow is degraded or the lifecycle harness is disabled.

With `--fail-on-violation`, the exit code covers **all categories**. Incomplete scans return `2`. Complete scans return `1` for any HIGH or CRITICAL finding and `0` otherwise. Input or configuration errors can also return `2`. A performance finding can therefore block a merge even when privacy checks pass.

## Limits and roadmap

- Results depend on the scanned code, [rules](docs/RULES.md) and environment assumptions. Dynamic calls, external APIs and dynamic table keys can lead to missed findings or false alarms. A passing scan cannot guarantee offline behavior.
- Use `--assume-absent MODULE` only after confirming that an optional module is absent at runtime. Reports list applied assumptions.
- `--smt` adds Z3 path checks and can increase scan time. RimeGuard prunes only unsatisfiable paths. SAT models are candidate counterexamples. Unknown results retain the finding.
- The [evaluation](docs/EVALUATION.md) separates [27 synthetic labels from 30 real-world spot checks](docs/BENCHMARKS.md). Planned work includes more real-world labels, fewer numeric conversion false positives and scan-time tracking on larger plugins.

## Contribute

See the [contributing guide](CONTRIBUTING.md), [technical specification](docs/SPEC.md) and [CI workflow](.github/workflows/ci.yml). Most technical documentation is in Chinese. Use [Issues](https://github.com/whh01/rimeguard/issues) for sanitized reproductions and suggestions. Report security concerns privately following the [security policy](SECURITY.md).

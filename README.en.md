# RimeGuard

[简体中文](README.md) · [Demo](docs/DEMO.md) · [Sample report](docs/SAMPLE_REPORT.md)

[![Version v0.1.2](https://img.shields.io/badge/version-v0.1.2-5865AB)](https://github.com/whh01/rimeguard/releases/tag/v0.1.2)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![CI](https://github.com/whh01/rimeguard/actions/workflows/ci.yml/badge.svg)](https://github.com/whh01/rimeguard/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-287850)](LICENSE)

RimeGuard checks Rime Lua plugins without running the scripts or starting an input method. It traces input and candidate text to network calls, commands and files, flags potential nil accesses, and looks for blocking I/O and candidate buffering in keystroke callbacks.

## Install

The working tree targets **v0.2.0 (unreleased)**. Install it from a local checkout with `python -m pip install .`. The commands below target v0.1.2.

In a Python 3.11+ virtual environment, install directly from Git or download the wheel from [Releases](https://github.com/whh01/rimeguard/releases/tag/v0.1.2).

```bash
# Install directly from Git
python -m pip install "git+https://github.com/whh01/rimeguard.git@v0.1.2"

# Or install a downloaded wheel from Releases
python -m pip install ./rimeguard-0.1.2-py3-none-any.whl

rimeguard --version
rimeguard --help
```

### Try the bundled example

To run the examples from source, install [uv](https://docs.astral.sh/uv/) and clone the repository.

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
rimeguard scan lua/ --smt --format markdown --out reports/report.md
rimeguard scan lua/ --format json --out reports/report.json --fail-on-violation
```

### Block only new findings with v0.2.0

Create the baseline once on a reviewed revision. Run the second command on subsequent changes.

```bash
rimeguard scan lua/ --smt --write-baseline .rimeguard-baseline.json
rimeguard scan lua/ --smt --baseline .rimeguard-baseline.json --fail-on-new --format sarif --out reports/rimeguard.sarif
```

Existing findings stay visible. New HIGH or CRITICAL findings exit 1. Incomplete scans exit 2. Set defaults in `rimeguard.toml` or `[tool.rimeguard]` in `pyproject.toml`. See the [project guide](docs/PROJECTS.md) for exclusions and baseline updates.

## Read the result

Start with the terminal's **Privacy Gate** or the JSON field `summary.privacy_status`.

| Status | What to check next |
| --- | --- |
| `INCOMPLETE_SCAN` | Read `summary.incomplete_reasons`. Check missing dependencies, parse errors and disabled lifecycle modeling before relying on the result. |
| `OFFLINE_VIOLATION` | Review HIGH or CRITICAL privacy findings. Follow the reported path to see what data can reach the operation. An import alone does not establish that data was sent. |
| `OFFLINE_VERIFIED` | The scan completed without HIGH or CRITICAL privacy findings under the selected rules. Check lower-severity findings, nil risks and performance separately. |

### CI exit codes

| Scan outcome | Default | `--fail-on-violation` |
| --- | --- | --- |
| Complete, no HIGH or CRITICAL finding | 0 | 0 |
| Complete, HIGH or CRITICAL in any category | 0 | 1 |
| Incomplete, even with blocking findings | 0 | 2 |

Input and configuration errors can also return 2 without a report. For example, the sample above passes the privacy check but its two HIGH I/O findings block CI. After installing RimeGuard, add this GitHub Actions step.

```yaml
- name: Check Lua plugins
  run: rimeguard scan lua/ --format json --out reports/report.json --fail-on-violation
```

Starting in v0.1.3, JSON reports include `tool_version`, `schema_version` and `rules_sha256` for the merged policy. See the [v1 schema](src/rimeguard/report/scan-v1.schema.json). Ignore extra fields within a version. Check traces and literals before sharing any report.

## Check the scope

- Dynamic calls, external APIs and computed table keys can cause missed findings or false positives. A passing scan cannot guarantee offline behavior.
- Use `--assume-absent MODULE` only after confirming that the optional module is absent at runtime. The report lists applied assumptions in `summary.assumed_absent`.
- Use `--smt` to check whether a finding's conditions can hold together. A SAT model suggests a case to investigate. Unknown results retain the finding.
- See the [rules guide](docs/RULES.md), [evaluation](docs/EVALUATION.md) and [sample selection](docs/BENCHMARKS.md) (in Chinese) for details.

See the [Lua quick reference](docs/LUA_RIME_CHEATSHEET.md) for plugin examples and the [changelog](CHANGELOG.md) for upgrade notes. Both are in Chinese.

## Contribute

See the [performance baseline](docs/PERFORMANCE.md), [contributing guide](CONTRIBUTING.md), [code of conduct](CODE_OF_CONDUCT.md), [technical specification](docs/SPEC.md) and [CI workflow](.github/workflows/ci.yml). Most technical documentation is in Chinese. Use [Issues](https://github.com/whh01/rimeguard/issues) for sanitized reproductions and suggestions. Report security concerns privately following the [security policy](SECURITY.md).

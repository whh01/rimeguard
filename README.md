# RimeGuard

[English](README.en.md) · [使用演示](docs/DEMO.md) · [报告样例](docs/SAMPLE_REPORT.md)

[![版本 v0.1.2](https://img.shields.io/badge/version-v0.1.2-5865AB)](https://github.com/whh01/rimeguard/releases/tag/v0.1.2)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![CI](https://github.com/whh01/rimeguard/actions/workflows/ci.yml/badge.svg)](https://github.com/whh01/rimeguard/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-287850)](LICENSE)

RimeGuard 静态检查 Rime Lua 插件，无需启动输入法或执行目标脚本。它追踪输入和候选词流向网络、命令或文件的路径，定位可能的 nil 访问，并检查按键回调中的阻塞 I/O 和候选流缓冲。

## 安装

当前源码为 **v0.2.0（未发布）**，在本地仓库根目录执行 `python -m pip install .` 即可安装。以下命令适用于 v0.1.2。

激活 Python 3.11 或更高版本的虚拟环境后，可直接从 Git 仓库安装，或从[发布页](https://github.com/whh01/rimeguard/releases/tag/v0.1.2)下载对应版本的 `.whl` 文件安装。

```bash
# 直接从仓库安装
python -m pip install "git+https://github.com/whh01/rimeguard.git@v0.1.2"

# 或在下载目录安装发布页的 wheel
python -m pip install ./rimeguard-0.1.2-py3-none-any.whl

rimeguard --version
rimeguard --help
```

### 用自带样例试扫

如果想先看看报告长什么样，可以安装 [uv](https://docs.astral.sh/uv/)，从源码运行样例。

```bash
git clone https://github.com/whh01/rimeguard.git
cd rimeguard
uv sync --locked
uv run rimeguard scan benchmarks/networked_plugins/unchecked_reader.lua --smt
```

这个样例会报告两处热路径 I/O 和一次可能的空文件句柄调用。参见[如何复核告警](docs/CASE_STUDY.md)。

## 扫描你的插件

将 `lua/` 换成插件目录或单个 Lua 文件。源码安装时在命令前加 `uv run`。

```bash
rimeguard scan lua/ --verbose
rimeguard scan lua/ --smt --format markdown --out reports/report.md
rimeguard scan lua/ --format json --out reports/report.json --fail-on-violation
```

### v0.2.0 只阻断新增告警

在已复核的提交上运行第一条命令生成基线。后续检查只运行第二条。

```bash
rimeguard scan lua/ --smt --write-baseline .rimeguard-baseline.json
rimeguard scan lua/ --smt --baseline .rimeguard-baseline.json --fail-on-new --format sarif --out reports/rimeguard.sarif
```

已有告警仍会显示。新增 HIGH 或 CRITICAL 告警返回 1，扫描不完整返回 2。可在 `rimeguard.toml` 或 `pyproject.toml` 的 `[tool.rimeguard]` 中设置默认值。参见[项目配置、排除规则和基线更新](docs/PROJECTS.md)。

## 怎么看扫描结果

先看终端的 **Privacy Gate**，或 JSON 报告中的 `summary.privacy_status`。

| 状态 | 含义和下一步 |
| --- | --- |
| `INCOMPLETE_SCAN` | 扫描不完整。查看 `summary.incomplete_reasons`，检查缺失的依赖、语法错误或被关闭的生命周期分析，再重新扫描。 |
| `OFFLINE_VIOLATION` | 存在 HIGH 或 CRITICAL 级隐私告警。沿调用链检查哪些数据能到达相关操作。仅导入网络模块也可能触发告警，不能据此断定数据已经发出。 |
| `OFFLINE_VERIFIED` | 扫描已完成，当前规则下未发现 HIGH 或 CRITICAL 级隐私告警。仍需查看其他级别的告警、nil 风险和性能问题。 |

### CI 退出码

| 扫描结果 | 默认 | `--fail-on-violation` |
| --- | --- | --- |
| 完整，无 HIGH 或 CRITICAL 告警 | 0 | 0 |
| 完整，任意类别有 HIGH 或 CRITICAL 告警 | 0 | 1 |
| 不完整，即使同时存在阻断级告警 | 0 | 2 |

输入或配置错误也可能返回 2 且不生成报告。上面的试扫样例通过隐私检查，但两处 HIGH 性能告警会阻断 CI。在已安装 RimeGuard 的 GitHub Actions 作业中加入以下步骤。

```yaml
- name: Check Lua plugins
  run: rimeguard scan lua/ --format json --out reports/report.json --fail-on-violation
```

从 v0.1.3 起，JSON 包含工具版本 `tool_version`、格式版本 `schema_version` 和合并后的规则摘要 `rules_sha256`。参见 [v1 Schema](src/rimeguard/report/scan-v1.schema.json)。同一格式版本允许新增字段，读取时可忽略未知字段。分享前请检查调用追踪和源码字面量。

## 哪些情况需要人工复核

- 动态调用、外部 API 和运行时才确定的表键可能造成漏报或误报。扫描通过不能保证插件在运行时始终离线。
- 仅在确认运行环境中缺少指定可选模块时使用 `--assume-absent MODULE`。可在 `summary.assumed_absent` 核对实际采用的假设。
- 想知道触发告警的条件能否同时成立时，可以加 `--smt`。SAT 模型提供一种待验证的情况，求解结果未知时会保留告警。
- 进一步了解[如何自定义规则](docs/RULES.md)、[评测结果](docs/EVALUATION.md)和[样本选择](docs/BENCHMARKS.md)。

编写插件时可查阅 [Lua 速查表](docs/LUA_RIME_CHEATSHEET.md)。升级前请查看[版本变更](CHANGELOG.md)。

## 参与

查阅[性能基线](docs/PERFORMANCE.md)了解测量方法和回归预算。参与开发前请阅读[开发指南](CONTRIBUTING.md)、[行为准则](CODE_OF_CONDUCT.md)、[技术规格](docs/SPEC.md)与 [CI 工作流](.github/workflows/ci.yml)。通过 [Issues](https://github.com/whh01/rimeguard/issues) 提交脱敏复现或建议。涉及安全问题请按[安全报告指南](SECURITY.md)私下联系。

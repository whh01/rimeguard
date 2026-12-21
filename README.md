# RimeGuard

[English](README.en.md) · [使用演示](docs/DEMO.md)

[![版本 v0.2.0](https://img.shields.io/badge/version-v0.2.0-5865AB)](https://github.com/whh01/rimeguard/releases/tag/v0.2.0)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![CI](https://github.com/whh01/rimeguard/actions/workflows/ci.yml/badge.svg)](https://github.com/whh01/rimeguard/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-287850)](LICENSE)

RimeGuard 静态检查 Rime Lua 插件中的**隐私泄露、nil 访问和按键卡顿风险**。扫描无需启动输入法，也不会执行目标脚本。

![终端扫描 input_log.lua，报告第 3 行的阻塞 I/O 和第 5 行的输入写入风险](docs/assets/scan.gif)

[查看样例源码](benchmarks/networked_plugins/input_log.lua) · [复现扫描](#从源码运行) · [阅读完整报告样例](docs/SAMPLE_REPORT.md)

## 安装

需要 Python 3.11 或更高版本。

### 从发布页或 Git 安装

激活虚拟环境后，可直接从 Git 标签安装，或从[发布页](https://github.com/whh01/rimeguard/releases/tag/v0.2.0)下载 `.whl` 文件安装。

```bash
# 直接从 Git 标签安装
python -m pip install "git+https://github.com/whh01/rimeguard.git@v0.2.0"

# 或在下载目录安装发布页的 wheel
python -m pip install ./rimeguard-0.2.0-py3-none-any.whl

rimeguard --version
rimeguard --help
```

### 从源码运行

安装 [uv](https://docs.astral.sh/uv/) 后，克隆仓库并用锁定的依赖运行示例扫描。

```bash
git clone https://github.com/whh01/rimeguard.git
cd rimeguard
uv sync --locked
uv run rimeguard --version
uv run rimeguard scan benchmarks/networked_plugins/input_log.lua --smt
```

这段代码在按键回调中打开文件（第 3 行），并把用户输入写入 `history.txt`（第 5 行）。前者可能拖慢响应，后者触发隐私告警。另见[如何复核文件读取和 nil 风险](docs/CASE_STUDY.md)。

## 基本扫描

将 `lua/` 换成插件目录或单个 Lua 文件。源码安装时在命令前加 `uv run`。

```bash
rimeguard scan lua/ --verbose
rimeguard scan lua/ --smt --format markdown --out reports/report.md
rimeguard scan lua/ --format json --out reports/report.json --fail-on-violation
```

## 新增告警检查与基线

在已复核的提交上运行第一条命令生成基线，后续变更只运行第二条。源码目录下运行请加 `uv run` 前缀。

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

输入或配置错误也可能返回 2 且不生成报告。`input_log.lua` 触发一条 HIGH 隐私告警和一条 HIGH 性能告警。扫描默认返回 0，加上 `--fail-on-violation` 后返回 1。在已安装 RimeGuard 的 GitHub Actions 作业中加入以下步骤。

```yaml
- name: Check Lua plugins
  run: rimeguard scan lua/ --format json --out reports/report.json --fail-on-violation
```

JSON 报告包含工具版本 `tool_version`、格式版本 `schema_version` 和合并后的规则摘要 `rules_sha256`。参见 [v1 Schema](src/rimeguard/report/scan-v1.schema.json)。同一格式版本允许新增字段，读取时可忽略未知字段。分享前请检查调用追踪和源码字面量。

## 哪些情况需要人工复核

- 动态调用、外部 API 和运行时才确定的表键可能造成漏报或误报。扫描通过不能保证插件在运行时始终离线。
- 仅在确认运行环境中缺少指定可选模块时使用 `--assume-absent MODULE`。可在 `summary.assumed_absent` 核对实际采用的假设。
- 想知道触发告警的条件能否同时成立时，可以加 `--smt`。SAT 模型提供一种待验证的情况，求解结果未知时会保留告警。
- 进一步了解[如何自定义规则](docs/RULES.md)、[评测结果](docs/EVALUATION.md)和[样本选择](docs/BENCHMARKS.md)。

编写插件时可查阅 [Lua 速查表](docs/LUA_RIME_CHEATSHEET.md)。升级前请查看[版本变更](CHANGELOG.md)。

## 参与

查阅[性能基线](docs/PERFORMANCE.md)了解测量方法和回归预算。参与开发前请阅读[开发指南](CONTRIBUTING.md)、[行为准则](CODE_OF_CONDUCT.md)、[技术规格](docs/SPEC.md)与 [CI 工作流](.github/workflows/ci.yml)。通过 [Issues](https://github.com/whh01/rimeguard/issues) 提交脱敏复现或建议。涉及安全问题请按[安全报告指南](SECURITY.md)私下联系。

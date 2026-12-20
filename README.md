# RimeGuard

[English](README.en.md) · [使用演示](docs/DEMO.md) · [报告样例](docs/SAMPLE_REPORT.md)

[![版本 v0.1.2](https://img.shields.io/badge/version-v0.1.2-5865AB)](https://github.com/whh01/rimeguard/releases/tag/v0.1.2)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![CI](https://github.com/whh01/rimeguard/actions/workflows/ci.yml/badge.svg)](https://github.com/whh01/rimeguard/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-287850)](LICENSE)

RimeGuard 静态检查 Rime Lua 插件，无需启动输入法或执行目标脚本。它追踪输入和候选词流向网络、命令或文件的路径，定位可能的 nil 访问，并检查按键回调中的阻塞 I/O 和候选流缓冲。

## 安装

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
rimeguard scan lua/ --smt --format markdown --out report.md
rimeguard scan lua/ --format json --out report.json --fail-on-violation
```

## 怎么看扫描结果

先看终端的 **Privacy Gate**，或 JSON 报告中的 `summary.privacy_status`。

| 状态 | 含义和下一步 |
| --- | --- |
| `INCOMPLETE_SCAN` | 扫描不完整。查看 `summary.incomplete_reasons`，检查缺失的依赖、语法错误或被关闭的生命周期分析，再重新扫描。 |
| `OFFLINE_VIOLATION` | 存在 HIGH 或 CRITICAL 级隐私告警。沿调用链检查哪些数据能到达相关操作。仅导入网络模块也可能触发告警，不能据此断定数据已经发出。 |
| `OFFLINE_VERIFIED` | 扫描已完成，当前规则下未发现 HIGH 或 CRITICAL 级隐私告警。仍需查看其他级别的告警、nil 风险和性能问题。 |

**为什么隐私检查通过，命令却返回 1？** 启用 `--fail-on-violation` 后，任何类别的 HIGH 或 CRITICAL 告警都会让完整扫描返回 `1`，例如上面样例中的两处文件操作。完整扫描没有此类告警时返回 `0`。扫描不完整、输入或配置有误时可能返回 `2`。如果没有生成报告，请检查终端的错误提示。

## 哪些情况需要人工复核

- 动态调用、外部 API 和运行时才确定的表键可能造成漏报或误报。扫描通过不能保证插件在运行时始终离线。
- 仅在确认运行环境中缺少指定可选模块时使用 `--assume-absent MODULE`。可在 `summary.assumed_absent` 核对实际采用的假设。
- 想知道触发告警的条件能否同时成立时，可以加 `--smt`。SAT 模型提供一种待验证的情况，求解结果未知时会保留告警。
- 进一步了解[如何自定义规则](docs/RULES.md)、[评测结果](docs/EVALUATION.md)和[样本选择](docs/BENCHMARKS.md)。

编写插件时可查阅 [Lua 速查表](docs/LUA_RIME_CHEATSHEET.md)。升级前请查看[版本变更](CHANGELOG.md)。

## 参与

查看[开发指南](CONTRIBUTING.md)、[行为准则](CODE_OF_CONDUCT.md)、[技术规格](docs/SPEC.md)与 [CI 工作流](.github/workflows/ci.yml)。通过 [Issues](https://github.com/whh01/rimeguard/issues) 提交脱敏复现或建议。涉及安全问题请按[安全报告指南](SECURITY.md)私下联系。

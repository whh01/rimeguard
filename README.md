# RimeGuard

[English](README.en.md) · [使用演示](docs/DEMO.md) · [报告样例](docs/SAMPLE_REPORT.md)

[![版本 v0.1.1](https://img.shields.io/badge/version-v0.1.1-5865AB)](https://github.com/whh01/rimeguard/releases/tag/v0.1.1)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![CI](https://img.shields.io/badge/CI-Linux%20%7C%20macOS-43556B)](https://github.com/whh01/rimeguard/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-287850)](LICENSE)

RimeGuard 静态检查 Rime Lua 插件，无需启动输入法或执行目标脚本。它追踪输入和候选词流向网络、命令或文件的路径，定位可能的 nil 访问，并检查按键回调中的阻塞 I/O 和候选流缓冲。

## 安装

**[Wheel](https://github.com/whh01/rimeguard/releases/tag/v0.1.1)** · 已取得 v0.1.1 构建包时，在包所在目录用 Python 3.11+ 的虚拟环境安装。

```bash
python -m pip install ./rimeguard-0.1.1-py3-none-any.whl
rimeguard --help
```

**源码** · 在有仓库访问权限的环境中，使用 uv 安装锁定的依赖并扫描自带样例。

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

报告的 `summary.privacy_status` 只看扫描完整性和 **HIGH / CRITICAL 隐私告警**。扫描完整时，无此类告警为 `OFFLINE_VERIFIED`，有则为 `OFFLINE_VIOLATION`。若依赖未解析、控制流降级或关闭生命周期建模等导致扫描不完整，优先返回 `INCOMPLETE_SCAN`。

开启 `--fail-on-violation` 后，退出码检查**所有类别**。扫描不完整返回 `2`，完整扫描中存在 HIGH 或 CRITICAL 告警返回 `1`，其余返回 `0`。输入或配置错误也可能返回 `2`。因此即使隐私检查通过，性能告警仍可阻止合并。

## 边界与计划

- 结论限于扫描范围、[规则](docs/RULES.md)和环境假设。动态调用、外部 API、动态表键可能引入漏报或误报。通过检查无法保证运行时离线。
- 仅在确认运行环境缺少指定可选模块时使用 `--assume-absent MODULE`。报告会列出采纳的假设。
- `--smt` 启用 Z3 路径检查，增加分析成本。仅裁剪证明不可满足的路径，SAT 模型只提供候选反例，未知结果保留告警。
- [评测](docs/EVALUATION.md)区分 [27 个合成标注点与 30 个真实抽查点](docs/BENCHMARKS.md)。后续计划扩大真实样本标注、减少数值转换误报并跟踪大型插件的分析耗时。

## 参与

查看[开发指南](CONTRIBUTING.md)、[技术规格](docs/SPEC.md)与 [CI 工作流](.github/workflows/ci.yml)。通过 [Issues](https://github.com/whh01/rimeguard/issues) 提交脱敏复现或建议。涉及安全问题请按[安全报告指南](SECURITY.md)私下联系。

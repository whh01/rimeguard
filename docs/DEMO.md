# 用样例试扫 Rime 插件

想了解一条告警为什么出现，可以先看[文件读取示例](CASE_STUDY.md)。想比较不同插件的退出码，或生成 JSON、Markdown 和调用图，请按下面的步骤运行。

## 运行离线演示

演示使用源码仓库中的脚本和样例。仅安装 wheel 的用户可以按[源码安装说明](../README.md#用自带样例试扫)获取它们。

在仓库根目录运行以下命令（macOS / Linux / Git Bash）。首次安装依赖可能需要联网。依赖就绪后，演示脚本可离线运行，不会执行待扫描的 Lua 脚本。Windows PowerShell 用户可直接运行下方对应的 `rimeguard scan` 命令。

```bash
uv sync --locked
bash scripts/demo.sh
```

默认输出到 `reports/demo/`。如果要保留上一次的报告，可指定其他目录，例如 `bash scripts/demo.sh reports/second-run`。

## 核对结果

| 样例 | 预期结果 | 如何理解 |
| --- | --- | --- |
| `offline_whitelisted_logger.lua` | `OFFLINE_VERIFIED`，退出码 0 | 日志路径符合默认白名单，没有阻断级告警。 |
| `cloud_pinyin_translator.lua` | `OFFLINE_VIOLATION`，退出码 1 | 输入数据可能流向网络请求。脚本会检查这个预期的退出码，然后继续演示。 |
| 整个 `networked_plugins` 目录 | 保留 28 条诊断，另有 5 条被排除 | 保留项中有 1 条 INFO。查看报告末尾的 `PRUNED_UNSAT`，了解哪些分支条件无法同时成立。 |

如果已按[评测说明](EVALUATION.md#1-评测语料与复现)下载雾凇拼音，脚本还会扫描该快照。默认扫描无法确认可选旧词表是否存在，会报告 `INCOMPLETE_SCAN`。没有下载该仓库时，脚本会跳过这一步。

## 打开报告和调用图

- `networked_report.md` 适合逐条阅读。可对照[中文报告样例](SAMPLE_REPORT.md)查看规则和源码位置。
- `networked_report.json` 适合自动检查。先读 `summary.privacy_status`，再检查 `diagnostics` 中的级别和规则。
- `sample_cfg.dot` 显示单个插件的控制流，`networked_cg.dot` 显示样例目录中的函数调用关系。

安装 Graphviz 后，可用以下命令将两张图转换为 SVG。

```bash
dot -Tsvg reports/demo/sample_cfg.dot -o reports/demo/sample_cfg.svg
dot -Tsvg reports/demo/networked_cg.dot -o reports/demo/networked_cg.svg
```

## 扫描自己的插件

将下方路径替换为插件目录或 Lua 文件（已安装 CLI 时可省略 `uv run`）。分享报告前请检查是否包含本机路径、输入内容或源码片段。

- **macOS（鼠须管）**：`~/Library/Rime/lua`
- **Linux（fcitx5 / ibus）**：`~/.local/share/fcitx5/rime/lua` 或 `~/.config/ibus/rime/lua`
- **Windows（小狼毫）**：`%APPDATA%\Rime\lua`

```bash
# macOS / Linux 示例
uv run rimeguard scan ~/Library/Rime/lua --verbose
uv run rimeguard scan ~/Library/Rime/lua --smt --format markdown --out reports/my_rime_audit.md

# Windows PowerShell 示例
uv run rimeguard scan "$env:APPDATA\Rime\lua" --smt --format markdown --out reports/my_rime_audit.md
```

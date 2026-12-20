# RimeGuard 端到端离线演示指南（Phase 6 Demo）

本指南提供一套**完全离线、可一键复现**的演示流程，用于展示 RimeGuard 在 Rime Lua 插件静态审计中的核心能力：隐私离线门禁、Nil 分支敏感精化、按键热路径性能分析、Z3 SMT 不可达误报裁剪，以及报告与控制流/调用图导出。

---

## 1. 一键运行端到端离线演示

前提：已完成本地依赖同步（`uv sync --locked --extra dev`）。以下命令全程**无需联网**：

```bash
bash scripts/demo.sh
```

默认输出产物保存在 `reports/demo/`（也可自定义目录，如 `bash scripts/demo.sh /tmp/rimeguard-demo`）。

---

## 2. 演示流程与关键看点

脚本依次执行并自动校验 5 个场景：

| 步骤 | 目标命令 / 样本 | 核心展示点 | 预期结果 |
| :--- | :--- | :--- | :--- |
| **1. 干净离线门禁** | `offline_whitelisted_logger.lua --smt --fail-on-violation` | 白名单日志写入不触发误报，未发现阻断级隐私告警 | `OFFLINE_VERIFIED`，退出码 **`0`** |
| **2. 联网外泄拦截** | `cloud_pinyin_translator.lua --smt --verbose --fail-on-violation` | Lifecycle Harness 将宿主按键输入污点传入 `func`，跨语句追踪到 `socket.http.request` | `OFFLINE_VIOLATION`，退出码 **`1`** |
| **3. 全套基准 + Z3 精化** | `benchmarks/networked_plugins --smt --show-info --verbose` | 同步展示 `PRIV`（含跨文件 `require` 外泄与 `commit_notifier` 回调）、`NIL`、`PERF`（含 `env.dict_loaded` 惰性加载豁免）及 Z3 裁剪 `guarded_dead_branch.lua` 中的 4 条死分支误报 | 28 条输出（27 非 INFO + 1 INFO），另有 `mode_guard.lua` 的 1 处不可达 I/O，共裁剪 5 条 |
| **4. 报告与图谱导出** | `scan --format markdown/json` + `cfg --out` + `cg --out` | 导出含 Mermaid 依赖图的 Markdown 审计报告、结构化 JSON、含 `synthetic_main` 的 CFG DOT 与跨文件 Call Graph DOT | 生成 4 份非空产物文件 |
| **5. 真实仓库实测（可选）** | `benchmarks/real_world/rime-ice/lua --smt` | 若本地已按 [EVALUATION.md](EVALUATION.md#1-评测语料与复现) 检出 `rime-ice`，默认保留缺失可选词表的 `INCOMPLETE_SCAN` 提示，评测假设见评测文档 | 自动检测存在即运行，否则优雅跳过 |

---

## 3. 将 DOT 图谱渲染为 SVG / PNG（可选）

若本机安装了 Graphviz（`dot`），可将步骤 4 导出的控制流图与调用图直接渲染为矢量图用于文档或幻灯片：

```bash
dot -Tsvg reports/demo/sample_cfg.dot -o reports/demo/sample_cfg.svg
dot -Tsvg reports/demo/networked_cg.dot -o reports/demo/networked_cg.svg
```

---

## 4. 扫描你自己的 Rime 插件目录

直接指向任意本地 Rime 配置的 `lua/` 目录（如 macOS 鼠须管默认路径 `~/Library/Rime/lua`）：

```bash
# 终端彩色报告（带调用链与 Z3 候选反例）
uv run rimeguard scan ~/Library/Rime/lua --smt --show-info --verbose

# 导出 Markdown 审计报告
uv run rimeguard scan ~/Library/Rime/lua --smt --show-info --format markdown --out reports/my_rime_audit.md

# 在 CI 中强制离线隐私与高危门禁（0=通过，1=高危/严重告警，2=扫描不完整）
uv run rimeguard scan path/to/your_plugin/lua --smt --fail-on-violation
```

更多真实案例与精度数据请参阅：
- 插件告警复核示例：[CASE_STUDY.md](CASE_STUDY.md)
- 完整报告样例：[SAMPLE_REPORT.md](SAMPLE_REPORT.md)
- Phase 5 系统评测与消融实验：[EVALUATION.md](EVALUATION.md)

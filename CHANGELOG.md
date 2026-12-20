# 更新日志（Changelog）

本文档记录 **RimeGuard** 的所有重要变更。

## [0.1.1] - 2026-12-20

- 修复空规则和局部配置可能导致的错误通过。无效配置返回 2，检测列表改为追加，例外列表替换。迁移前请核对[规则说明](docs/RULES.md)。
- 支持深层表达式与静态跳转。调用图未收敛时返回 2，保留已有 DOT。可显式声明缺失的可选模块。
- SMT 复用路径前缀和增量求解，Nil 分析识别标准时间库的数字字段。
- 扩充基准、真实快照抽查和三轮评测。新增双语入门、贡献与安全报告指南，CI 验证 Linux 和 macOS 上 Python 3.11、3.12 的 wheel 安装。

## [0.1.0] - 2026-12-06

首个完整发布版本，全面完成技术规格说明书中的 Phase 0–6。

### 新增功能
- **Lua 前端与 IR / CFG（`rimeguard.frontend`）**：
  - 基于 `tree-sitter-lua` 的容错解析前端，对不支持的冷门语法提供保守降级占位符（`UnsupportedStmt` / `OpaqueExpr`）。
  - 三地址码（TAC）IR 与 CFG 构建器，完整支持 Lua `and` / `or` 保留值语义脱糖、冒号方法调用无重复求值脱糖与源码行列号追踪。
  - 自动生成 **Rime 生命周期 Harness（`synthetic_main`）**，在共享抽象 `env` 表对象上建模 `module_top_level() -> init(env) -> while(*) { func(...); callbacks(...) } -> fini(env)`。
- **过程间静态分析引擎（`rimeguard.analysis`）**：
  - 基于分配点的 Andersen 风格表字段指向分析、跨文件静态 `require()` 解析、元表 `__index` 传播与过程间调用图构建。
  - **隐私污点分析（`PRIV`）**：追踪按键输入、提交文本、候选词及本地文件数据流向网络、外部命令、动态执行及非白名单文件写入汇聚点，输出确定性的 `OFFLINE_VERIFIED` / `OFFLINE_VIOLATION` / `INCOMPLETE_SCAN` 离线门禁结论。
  - **分支敏感 Nil 抽象解释（`NIL`）**：基于四元 Nil 格，支持 Lua 常见惯用法（`if not x then return end`、`x or default`、`x and x.f`、`assert(x)`、链式表字段守卫与确定性十进制正则捕获流向 `tonumber()`）。
  - **按键热路径性能分析（`PERF`）**：沿调用图追踪热路径可达阻塞 I/O、支持控制依赖守卫惰性加载豁免（`PERF_LAZY_LOAD_EXEMPT`），并精准区分全量缓冲与有界缓冲过滤器。
  - **按需 Z3 SMT 路径精化**：过近似路径可行性检查，支持不可达误报裁剪（`PRUNED_UNSAT`）与候选反例生成（`VERIFIED_SAT_MODEL`）。
- **CLI、报告与可视化（`rimeguard.cli`、`rimeguard.report`）**：
  - 提供 `rimeguard scan`、`rimeguard cfg`、`rimeguard cg`、`rimeguard inspect`、`rimeguard version` 五大子命令。
  - 支持 Rich 彩色终端界面、JSON、Markdown（含 Mermaid 依赖图）与 Graphviz DOT 导出。
  - 内置 `rules/rime_default.yaml` 规则集，支持 `--rules` 自定义覆盖与 `--fail-on-violation` CI 退出码门禁（`0` / `1` / `2`）。
- **评测体系、外部案例与离线演示**：
  - 可复现的 Phase 5 评测与消融脚本（`scripts/evaluate.py`、`docs/EVALUATION.md`、`docs/eval_results.json`），覆盖 `rime-ice`、`rime_wanxiang` 与带真值标注的 `networked_plugins`（F1 = 1.000）。
  - 插件告警复核示例（`docs/CASE_STUDY.md`）以及完整 Markdown 审计报告样例（`docs/SAMPLE_REPORT.md`）。
  - 一键端到端离线演示脚本与指南（`scripts/demo.sh`、`docs/DEMO.md`）、MIT 协议（`LICENSE`）及 GitHub Actions CI 流水线（`.github/workflows/ci.yml`）。

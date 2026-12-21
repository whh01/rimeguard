# AGENTS.md — RimeGuard 协作开发指南

本仓库由用户与多个编程智能体（如 Antigravity、Codex 等）协同开发。进行架构调整或代码修改前请先阅读本文档。

## 项目概览
**RimeGuard** 是面向 Rime Lua（`librime-lua`）插件生态（并可扩展至通用嵌入式 Lua 插件）的静态程序分析工具，聚焦四项核心能力：
1. **隐私外泄审计**（过程间表字段污点分析）
2. **运行时 Nil 崩溃预防**（分支敏感 Nil 抽象解释）
3. **按键热路径卡顿检测**（热路径可达性 + 控制依赖守卫惰性加载豁免 + Filter 流式破坏检测）
4. **SMT 路径精化**（按需 Z3 过近似可行性检查与候选反例生成）

完整技术规格与里程碑路线见 [docs/SPEC.md](docs/SPEC.md)。

## 环境与常用命令
- **Python 版本**：`3.11`（使用 `uv` 管理，虚拟环境位于 `.venv/`）
- **安装 / 同步依赖**：
  ```bash
  uv sync --extra dev
  ```
- **运行测试**：
  ```bash
  uv run pytest
  ```
- **代码风格检查**：
  ```bash
  uv run ruff check src tests scripts
  ```
- **运行 CLI**：
  ```bash
  uv run rimeguard --help
  ```

## 架构分层与编码约定
- 严格保持各模块分层解耦：
  - `src/rimeguard/frontend/`：`tree-sitter-lua` 解析器（`parser.py`）、TAC IR 与 CFG 构建（`ir.py`、`builder.py`）、Rime 生命周期 Harness（`harness.py`）。
  - `src/rimeguard/analysis/`：Andersen 风格表字段指向分析与调用图（`points_to.py`）、污点分析（`taint.py`）、Nil 抽象解释（`nil_ai.py`）、热路径分析（`hotpath.py`）、Z3 路径精化（`smt_refiner.py`）。
  - `src/rimeguard/report/`：Rich 彩色终端输出、JSON / Markdown+Mermaid / SARIF 2.1.0 报告生成器（`reporter.py`、`sarif.py`）、基线比较（`baseline.py`）、原子安全写出（`output.py`）、Graphviz DOT 导出器（`dot.py`）。
- **真实 Lua 代码零崩溃**：支持按词法作用域解析静态 `goto`/标签以及迭代式深层表达式降级；遇到无法解析的跳转、超限嵌套或暂不支持的冷门语法（如协程）时，必须保守降级为显式 IR 占位符（`UnsupportedStmt` / `OpaqueExpr`）并累加降级计数（触发 `INCOMPLETE_SCAN`），绝不允许抛出未捕获异常。
- **完整保留源码位置信息**：每条 IR 指令与诊断结果都必须携带 `(file, line, col)` 元数据，用于精准高亮源码片段与污点/调用追踪路径。
- **Rime 生命周期 Harness**：统一建模 `module_top_level() -> init(env) -> while(*) { func(...); callbacks(...) } -> fini(env)`，并共享同一个抽象 `env` 表对象，确保 `init` 中初始化的 `env.*` 状态能准确流入 `func`。
- **降低误报必备的 Lua 语义建模**：
  - `local x = a or default` 返回的是操作数的**值**而非布尔值；必须在 CFG 中拆分为分支，确保 `NonNil` 默认值分支收敛为 `NonNil`。
  - `if not x then return end` 等早退守卫子句必须在顺序直落路径上将 `x` 精化为 `NonNil`。
  - `obj:m(a)` 必须脱糖为 `obj.m(obj, a)` 且不能对 `obj` 重复求值。
- **Z3 健全性纪律**：坚持部分过近似编码（仅建模简单布尔条件、Nil 检查、标量与配置比较；复杂 Lua 表操作与外部 API 保留为无约束符号变量）。`UNSAT` 可安全裁剪误报；`SAT` 仅作为**候选反例**（`VERIFIED_SAT_MODEL`）报告，而非无条件具体可达性证明。

## 当前进度
- [x] **Phase 0**：项目骨架、Python 3.11 `.venv`、`tree-sitter-lua` 解析封装、初始规则库与语料基线文档
- [x] **Phase 1**：TAC IR、CFG 构建器、Rime 生命周期 Harness、DOT 图导出
- [x] **Phase 2**：表字段指向分析、跨文件 `require` 解析、过程间调用图
- [x] **Phase 3**：Nil 抽象解释、过程间隐私污点分析、热路径性能分析、合成测试基准
- [x] **Phase 4**：Z3 路径精化、Rich 彩色 CLI 与 JSON / Markdown 报告导出
- [x] **Phase 5**：真实仓库评测（`rime-ice`、`rime_wanxiang`、联网插件）、消融实验、外部案例审计与文档精修
- [x] **Phase 6**：端到端离线演示（`scripts/demo.sh`、`docs/DEMO.md`）、wheel 独立打包验证、`LICENSE`、`CHANGELOG.md` 与 v0.1.0 收官
- [x] **v0.1.1–v0.1.4 加固**：校验型自定义规则叠加、静态 `goto`/深层表达式支持、增量 SMT 路径前缀复用、日期字段 Nil 建模、报告隐私脱敏与 JSON v1 Schema、覆盖率门禁（94%/88%）、Hypothesis 属性测试、性能基线、SHA 锁定 CI 与 Git 历史敏感信息检查
- [x] **v0.2.0 公开准备**：SARIF 2.1.0 导出、`rimeguard.toml`/`pyproject.toml` 项目配置与路径排除、基线 v2 与 `--fail-on-new` 门禁、安全原子写出、六仓库扩展评测与开源治理收尾

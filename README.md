# RimeGuard

> 面向 Rime Lua（`librime-lua`）插件生态的静态隐私、Nil 安全性与按键热路径性能分析工具。

RimeGuard **无需执行目标脚本即可完成静态审计**，专注解决离线输入法 Lua 插件中的三类高频工程风险：

1. **隐私外泄与离线门禁（`PRIV`）** — 过程间表字段污点分析，追踪按键输入、上下文、候选词及本地敏感文件流向网络接口（`socket.http`、`curl`）、外部命令（`os.execute`、`io.popen`）、动态代码加载（`load`、`loadstring`、`ffi`）或非白名单磁盘写入，输出确定性的 `OFFLINE_VERIFIED` / `OFFLINE_VIOLATION` / `INCOMPLETE_SCAN` CI 门禁结论。
2. **运行时 Nil 崩溃预防（`NIL`）** — 基于四元格 $\{\bot, \text{Nil}, \text{NonNil}, \top\}$ 的流敏感与分支敏感抽象解释，精确支持 Lua 高频惯用法（`if not x then return end`、`x or default`、`x and x.f`、`assert(x)`、链式表字段守卫与十进制正则捕获）及 `librime-lua` 易空 API（`get_selected_candidate`、`get_string`、`io.open`、`string.match`、`tonumber`）。
3. **按键热路径性能分析（`PERF`）** — 沿过程间调用图检测热路径回调（`translator.func`、`filter.func`、`processor.func`、`connect` 事件监听器）可达的阻塞 I/O，内置**控制依赖守卫惰性加载豁免**与 **Filter 全量缓冲（`input:iter()`）检测**。
4. **按需 Z3 SMT 路径精化** — 采用过近似编码检查告警路径可行性，安全裁剪不可达误报（`PRUNED_UNSAT`）并输出候选反例（`VERIFIED_SAT_MODEL`）。

---

## 系统架构

```mermaid
flowchart LR
    A["Lua 插件 / 目录"] --> B["前端解析<br/>tree-sitter-lua"]
    B --> C["IR 与 CFG 构建<br/>TAC + Rime 生命周期 Harness"]
    C --> D["指向分析与调用图<br/>表字段 + require()"]
    D --> E1["隐私污点分析"]
    D --> E2["Nil 抽象解释"]
    D --> E3["热路径性能分析"]
    E1 --> F["Z3 路径精化"]
    E2 --> F
    E3 --> G["报告输出<br/>Rich CLI / JSON / Markdown / DOT"]
    F --> G
```

核心架构机制：
- **Rime 生命周期合成入口（`synthetic_main`）**：自动为每个插件模块合成 `module_top_level() -> init(env) -> while(*) { func(...); callbacks(...) } -> fini(env)`，并共享同一个抽象 `env` 表对象，使 `init` 阶段写入的状态精确流向按键热路径回调。
- **零崩溃真实语料前端**：遇到暂不支持的冷门语法（如 `goto` / `::label::`）时保守降级为显式 IR 占位符而不崩溃，并将降级信息透传至 `INCOMPLETE_SCAN`，避免静默破坏分析健全性。

---

## 快速开始

环境要求：Python 3.11+ 与 [`uv`](https://docs.astral.sh/uv/)。

```bash
# 1. 同步锁定依赖与开发工具
uv sync --locked --extra dev

# 2. 运行测试套件与代码检查
uv run pytest
uv run ruff check src tests scripts

# 3. 扫描单个插件或 Rime lua/ 目录（Rich 彩色终端输出）
uv run rimeguard scan benchmarks/networked_plugins --smt --show-info --verbose

# 4. 导出 Markdown / JSON 审计报告或启用 CI 离线门禁
uv run rimeguard scan benchmarks/networked_plugins --smt --format markdown --out report.md
uv run rimeguard scan benchmarks/networked_plugins/offline_whitelisted_logger.lua --fail-on-violation

# 5. 导出 CFG 或过程间 Call Graph（Graphviz DOT 格式）
uv run rimeguard cfg benchmarks/synthetic/sample_rime_plugin.lua --out cfg.dot
uv run rimeguard cg benchmarks/networked_plugins --out cg.dot

# 6. 一键运行端到端离线演示（默认输出至 reports/demo/）
bash scripts/demo.sh

# 7. 构建独立 wheel 与源码包（已内置 rules/rime_default.yaml）
uv build
```

启用 `--fail-on-violation` 时：扫描不完整返回退出码 `2`，完整扫描发现 `HIGH` 或 `CRITICAL` 告警返回退出码 `1`，通过则返回 `0`。`--no-harness` 会将 `scan` 标记为不完整（保留用于消融实验）。单文件扫描会自动追踪本地字面量依赖；超出内置建模库的未解析外部导入会使扫描标记为不完整。

如需完整复现 Phase 5 的 15 组评测与消融实验，请先按[语料复现指南](docs/EVALUATION.md#1-评测语料与复现)检出两个固定提交快照（脚本会在覆盖结果前检查全部三套语料）：

```bash
uv run python scripts/evaluate.py --out docs/eval_results.json
```

### CLI 命令一览

| 命令 | 说明 |
| :--- | :--- |
| `rimeguard scan <path>` | 运行完整静态分析（`PRIV` + `NIL` + `PERF`），支持 `--smt`、`--format {rich,json,markdown}`、`--out`、`--fail-on-violation` 及消融开关（`--no-harness`、`--no-branch-refinement`、`--no-lazy-load-exemption`）。 |
| `rimeguard cg <path>` | 运行 Andersen 风格表字段指向分析、跨文件 `require()` 解析，并导出 Call Graph DOT 图。 |
| `rimeguard cfg <path>` | 构建 TAC IR 与 CFG（可选 `--no-harness`），支持导出单函数或整模块 DOT 图。 |
| `rimeguard inspect <path>` | 使用 `tree-sitter-lua` 解析 Lua 文件，报告解析健康度与 AST 节点频率统计。 |

---

## 评测与消融核心结果

全部 15 组实验覆盖 **67 个 Lua 文件（24,985 LOC、1,262 个 IR 函数）**。两套真实仓库快照因含降级控制流与未解析依赖而报告 `INCOMPLETE_SCAN`；合成基准按相对路径、行、列与规则 ID 对 18 个标注正例进行精确计分。

| 语料集 | 文件数 / LOC | 基础耗时（ms） | 含 SMT 耗时（ms） | Z3 裁剪 / 检查数 | 全流程告警摘要 |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`rime-ice`** | 29 / 2,708 | 155.0 | 314.7 | **0 / 22** | 1 条动态执行、20 条 Nil、1 条热路径 I/O |
| **`rime_wanxiang`** | 28 / 22,036 | 3,226.4 | 31,261.1 | **0 / 134** | 5 条隐私、123 条 Nil、6 条热路径 I/O |
| **`networked_plugins`** | 10 / 241 | 6.6 | 86.6 | **4 / 23** | 18 个标注正例全部命中 |

### 消融实验对比（真实仓库与真值合成基准）

各项单特性消融均以 `No SMT` 为基准对照；真实仓库列统计告警数，合成基准列统计真值 Precision / Recall / F1。

| 实验配置 | `rime-ice` NIL | `rime_wanxiang` NIL | `rime_wanxiang` PERF | `networked_plugins` P / R / **F1** |
| :--- | :---: | :---: | :---: | :---: |
| **Full + Z3 SMT** | **20** | **123** | **6** | **1.000 / 1.000 / 1.000** |
| 关闭 SMT | 20 | 123 | 6 | 0.818 / 1.000 / 0.900 |
| 关闭 Lifecycle Harness | 20 | 115 | 6 | 0.652 / 0.833 / 0.732 |
| 关闭 Nil 分支精化 | 76 | 572 | 6 | 0.600 / 1.000 / 0.750 |
| 关闭惰性加载豁免 | 20 | 123 | 6 | 0.783 / 1.000 / 0.878 |

完整实验分析见 [docs/EVALUATION.md](docs/EVALUATION.md)，原始指标数据见 [docs/eval_results.json](docs/eval_results.json)。

---

## 文档索引
- [端到端离线演示指南（Phase 6）](docs/DEMO.md)
- [审计报告样例（Markdown + Mermaid + Z3）](docs/SAMPLE_REPORT.md)
- [系统评测与消融实验报告（Phase 5）](docs/EVALUATION.md)
- [技术规格说明书与里程碑路线](docs/SPEC.md)
- [真实语料基线统计（Phase 0）](docs/CORPUS_BASELINE.md)
- [Lua 与 Rime 插件 5 分钟速查卡](docs/LUA_RIME_CHEATSHEET.md)
- [更新日志（Changelog）](CHANGELOG.md)
- [CI 工作流示例（GitHub Actions）](.github/workflows/ci.yml)
- [多智能体协作指南](AGENTS.md)

## 开源协议

本项目基于 MIT 协议开源，详见 [LICENSE](LICENSE)。

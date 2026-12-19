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
- **前端容错**支持深层二元表达式和词法作用域内的静态跳转。无效跳转、无法安全解析的标签及超过嵌套限制的模块会显式降级并触发 `INCOMPLETE_SCAN`。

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

如需完整复现 Phase 5 的 18 组评测与消融实验，请先按[语料复现指南](docs/EVALUATION.md#1-评测语料与复现)检出两个固定提交快照（脚本会在覆盖结果前检查全部三套语料）：

```bash
uv run python scripts/evaluate.py --repeat 3 --out docs/eval_results.json
```

### CLI 命令一览

| 命令 | 说明 |
| :--- | :--- |
| `rimeguard scan <path>` | 运行完整静态分析（`PRIV` + `NIL` + `PERF`），支持 `--smt`、`--format {rich,json,markdown}`、`--out`、`--fail-on-violation` 及消融开关（`--no-harness`、`--no-branch-refinement`、`--no-lazy-load-exemption`）。 |
| `rimeguard cg <path>` | 运行 Andersen 风格表字段指向分析、跨文件 `require()` 解析，并导出 Call Graph DOT 图。`--max-iterations` 默认为 256。未收敛时退出码为 2，保留原 DOT 文件。 |
| `rimeguard cfg <path>` | 构建 TAC IR 与 CFG（可选 `--no-harness`），支持导出单函数或整模块 DOT 图。 |
| `rimeguard inspect <path>` | 使用 `tree-sitter-lua` 解析 Lua 文件，报告解析健康度与 AST 节点频率统计。 |

---

## 评测与消融核心结果

三套语料共 75 个 Lua 文件，6 种配置各运行 3 次，表中耗时为中位数。两个真实快照的控制流降级由 44 处降至 0。两者在评测环境下均触发 `OFFLINE_VIOLATION`，原因包括计算器的动态代码加载。该门禁反映静态规则命中，不能据此断言发生了外泄。

| 语料 | 文件数 / LOC | 基础耗时（ms） | 含 SMT（ms） | Z3 裁剪 / 检查 | 隐私 / Nil / 性能（含 INFO） |
| --- | ---: | ---: | ---: | ---: | ---: |
| `rime-ice` | 29 / 2,708 | 156.3 | 213.5 | 0 / 22 | 1 / 20 / 1 |
| `rime_wanxiang` | 28 / 22,036 | 2,823.3 | 3,218.4 | 0 / 127 | 5 / 116 / 6 |
| `networked_plugins` | 18 / 329 | 9.7 | 50.0 | 5 / 33 | 11 / 4 / 13 |

雾凇快照缺少可选旧词表。确认运行环境中也没有该词表时，可使用以下命令复现评测。默认扫描保留 `INCOMPLETE_SCAN`。该选项可重复，仅适用于未解析的受保护导入，报告会列出采用的假设。直接导入、动态导入和本地实际存在的依赖仍会检查。

```bash
uv run rimeguard scan benchmarks/real_world/rime-ice/lua --smt --assume-absent cold_word_drop/turn_down_words
```

[标注说明](docs/BENCHMARKS.md)区分 27 个合成正例与 30 个真实抽查点。完整配置命中全部合成正例，裁剪 5 条误报。真实抽查仍发现 9 个小时格式转换相关误报。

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

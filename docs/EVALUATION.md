# RimeGuard 系统评测与消融实验报告（Phase 5 Evaluation & Ablation）

评测于 2026-12-06 在 macOS arm64 上运行，使用 RimeGuard v0.1.0、Python 3.11.15、`tree-sitter` 0.27.0、`tree-sitter-lua` 0.5.0 和 `z3-solver` 5.4.1.0。运行版本、配置、告警位置和分阶段耗时均记录在 [eval_results.json](eval_results.json)。

真实语料用于观察告警、分析覆盖和耗时。合成基准用于按标注位置计算 Precision、Recall 和 F1。

---

## 1. 评测语料与复现

在仓库根目录同步锁定的依赖，并将两个真实语料检出到指定提交。已有本地克隆时，在各克隆目录用 `git rev-parse HEAD` 核对提交，用 `git status --short -- lua` 核对 Lua 工作树。

```bash
uv sync --locked --extra dev

git clone --no-checkout https://github.com/iDvel/rime-ice.git benchmarks/real_world/rime-ice
git -C benchmarks/real_world/rime-ice checkout --detach 927e1cf1d3eeb9bf4be85e3f684dba4dd485b6f6

git clone --no-checkout https://github.com/amzxyz/rime_wanxiang.git benchmarks/real_world/rime_wanxiang
git -C benchmarks/real_world/rime_wanxiang checkout --detach 9d644369e4f8757843be3e062630f27230582bfa

uv run python scripts/evaluate.py --out docs/eval_results.json
```

`networked_plugins` 随 RimeGuard 仓库提供。脚本在实验开始前检查三套语料。任一语料缺失或没有 Lua 文件时，命令返回退出码 2，保留已有结果。JSON 中的 `lua_sha256` 由排序后的 Lua 相对路径和文件内容哈希计算，可用于核对实际扫描的快照。

| 语料集 | 来源 / 定位 | Lua 文件数 | 代码行数 (LOC) | IR 函数数 | 调用图边数 | 跨文件 `require` 边 | 降级控制流 (`goto`/`label`) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`rime-ice`** | `iDvel/rime-ice` 雾凇拼音 `lua/` | 29 | 2,708 | 184 | 121 | 9 | 4 |
| **`rime_wanxiang`** | `amzxyz/rime_wanxiang` 万象拼音 `lua/` | 28 | 22,036 | 1,043 | 1,530 | 28 | 40 |
| **`networked_plugins`** | 含真值标注的合成样本与辅助模块 | 10 | 241 | 35 | 26 | 1 | 0 |
| **合计** | **真实快照与合成基准** | **67** | **24,985** | **1,262** | **1,677** | **38** | **44** |

三套语料的 15 次扫描均完成。两个真实快照都含有降级控制流，门禁为 `INCOMPLETE_SCAN`。雾凇另有未解析的 `cold_word_drop/turn_down_words`，万象另有未解析的 `bit32`。

---

## 2. 消融实验设计

以 `no_smt` 为共同对照。`full_smt` 开启 SMT，其余三组各关闭一项基础分析机制。

| 配置 | Lifecycle Harness | Nil 分支精化 | 惰性加载豁免 | Z3 SMT |
| :--- | :---: | :---: | :---: | :---: |
| `full_smt` | 开 | 开 | 开 | 开 |
| `no_smt` | 开 | 开 | 开 | 关 |
| `no_harness` | 关 | 开 | 开 | 关 |
| `no_branch_refinement` | 开 | 关 | 开 | 关 |
| `no_lazy_exemption` | 开 | 开 | 关 | 关 |

`no_harness` 保留已解析的通知回调，并对各模块使用名称或裸函数导出识别热入口。该组缺少共享 `env` 和宿主输入污点种子，隐私门禁标记为 `INCOMPLETE_SCAN`。

---

## 3. 核心实验结果

### 3.1 真实仓库评测与消融对比

#### A. `rime-ice`（29 文件，2,708 LOC）

| 配置 | PRIV | NIL | PERF（非 INFO / 总计） | Z3 裁剪（UNSAT） | 总耗时（ms） | 隐私门禁 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`full_smt`** | 1 | 20 | 1 / 1 | 0 | 314.7 | `INCOMPLETE_SCAN` |
| `no_smt` | 1 | 20 | 1 / 1 | 0 | 155.0 | `INCOMPLETE_SCAN` |
| `no_harness` | 1 | 20 | 1 / 1 | 0 | 124.9 | `INCOMPLETE_SCAN` |
| `no_branch_refinement` | 1 | 76 | 1 / 1 | 0 | 157.2 | `INCOMPLETE_SCAN` |
| `no_lazy_exemption` | 1 | 20 | 1 / 1 | 0 | 157.4 | `INCOMPLETE_SCAN` |

#### B. `rime_wanxiang`（28 文件，22,036 LOC）

| 配置 | PRIV | NIL | PERF（非 INFO / 总计） | Z3 裁剪（UNSAT） | 总耗时（ms） | 隐私门禁 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`full_smt`** | 5 | 123 | 6 / 6 | 0 | 31,261.1 | `INCOMPLETE_SCAN` |
| `no_smt` | 5 | 123 | 6 / 6 | 0 | 3,226.4 | `INCOMPLETE_SCAN` |
| `no_harness` | 5 | 115 | 6 / 6 | 0 | 2,443.9 | `INCOMPLETE_SCAN` |
| `no_branch_refinement` | 5 | 572 | 6 / 6 | 0 | 2,391.8 | `INCOMPLETE_SCAN` |
| `no_lazy_exemption` | 5 | 123 | 6 / 6 | 0 | 2,882.3 | `INCOMPLETE_SCAN` |

### 3.2 联网 / 恶意 / 对照插件基准（`networked_plugins`，10 文件，含真值标注）

样本覆盖联网调用、提交回调、跨文件污点流、动态执行、惰性加载、主候选流缓冲、不可达分支和白名单日志。18 个正例按语料内相对路径、行、列和规则 ID 标注。计分匹配非 INFO 告警的这四个字段。未匹配的预测记为 FP，未匹配的标注记为 FN。

| 配置 | PRIV | NIL | PERF（非 INFO / 总计） | Z3 裁剪 | TP | FP | FN | Precision | Recall | **F1** | 耗时（ms） |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`full_smt`** | 10 | 2 | 6 / 7 | 4 | 18 | 0 | 0 | 1.000 | 1.000 | **1.000** | 86.6 |
| `no_smt` | 11 | 3 | 8 / 9 | 0 | 18 | 4 | 0 | 0.818 | 1.000 | 0.900 | 6.6 |
| `no_harness` | 11 | 3 | 9 / 9 | 0 | 15 | 8 | 3 | 0.652 | 0.833 | 0.732 | 4.7 |
| `no_branch_refinement` | 11 | 11 | 8 / 9 | 0 | 18 | 12 | 0 | 0.600 | 1.000 | 0.750 | 6.5 |
| `no_lazy_exemption` | 11 | 3 | 9 / 9 | 0 | 18 | 5 | 0 | 0.783 | 1.000 | 0.878 | 6.1 |

---

## 4. 消融结论与定性案例剖析

### 4.1 分支精化大幅降低 Nil 告警数

与 `no_branch_refinement` 相比，`no_smt` 将雾凇的 Nil 告警从 76 条降至 20 条（−73.7%），将万象的 Nil 告警从 572 条降至 123 条（−78.5%）。合成基准保留全部 18 个标注点，少报 8 个未匹配的 Nil 告警点，精确率从 0.600 提升到 0.818。真实语料的精确率与召回率需要逐条标注后评估。

### 4.2 Lifecycle Harness 影响宿主输入的污点追踪

关闭 Harness 后，雾凇和万象仍分别保留同一组 1 条和 6 条热路径 I/O 告警。万象的 Nil 告警总数由 123 降至 115。按路径、行、列和规则去重后，告警位置由 121 个降至 113 个（8 个依赖共享 `env` 状态的告警消失，0 个新增）。

合成基准的召回率由 1.000 降至 0.833。`cloud_pinyin_translator.lua`、`net_helper.lua` 和 `telemetry_commit_logger.lua` 的三个 `PRIV_NETWORK_EXFIL` 被同位置的 `PRIV_NETWORK_CALL` 取代。按精确规则计分，分别记入三个 FN 和三个 FP。`lazy_dict_cache.lua` 还因为缺少共享 `env` 抽象对象而多报一条非 INFO 告警。

### 4.3 惰性加载豁免降低重复 I/O 的告警级别

`lazy_dict_cache.lua` 使用 `env.dict_loaded` 守卫一次性字典加载。`no_smt` 将该点报告为 `INFO PERF_LAZY_LOAD_EXEMPT`。`no_lazy_exemption` 报告 `HIGH PERF_HOTPATH_IO`，合成基准精确率由 0.818 降至 0.783。

### 4.4 抽象解释精化与 Z3 SMT 的协同分工

| 语料 | 检查数 | `PRUNED_UNSAT` | `VERIFIED_SAT_MODEL` | `UNKNOWN` |
| :--- | ---: | ---: | ---: | ---: |
| `rime-ice` | 22 | 0 | 22 | 0 |
| `rime_wanxiang` | 134 | 0 | 92 | 42 |
| `networked_plugins` | 23 | 4 | 19 | 0 |

在引入链式 `and`/`or` 表字段与变量守卫精化以及十进制正则捕获追踪后，原先需依赖 Z3 在真实仓库中裁剪的 33 条结构性守卫误报（含雾凇 `corrector.lua` 第 20–21 行 `if delimiter and #delimiter > 0 and delimiter:sub(1,1) ~= ' '` 等）以及另外 50 条真实仓库 Nil 误报，现已全部在抽象解释阶段原生消除，`rime-ice` 含 SMT 扫描耗时从 1,066.6 ms 降至 314.7 ms，`rime_wanxiang` 从 41,027.7 ms 降至 31,261.1 ms。

而在合成基准 `networked_plugins` 中（检查数含 1 条 INFO 诊断），Z3 仍精准裁剪了 `guarded_dead_branch.lua` 中由跨变量关系矛盾（如 `enable_net == false` 与 `if enable_net then`）导致的全部 4 条不可达路径告警，将基准 F1 由 0.900 提升至 1.000。这清晰体现了两阶段分工：结构性 Lua 守卫惯用法在抽象域快速收敛，跨变量关系不可达路径交由 Z3 精确裁剪。

### 4.5 真实快照中的隐私与性能告警

- 两个 `lua/` 快照的网络导入、网络调用、网络外泄和外部命令告警数均为 0。雾凇有 1 条动态执行告警，位于 `calc_translator.lua` 第 214 行。万象有 4 条动态执行告警，以及 `wanxiang/set_input_types.lua` 第 18 行的 1 条文件写入告警。
- 雾凇的热路径 I/O 告警位于 `cold_word_drop/processor.lua` 第 36 行。万象的 6 条热路径 I/O 告警位于 `wanxiang/set_input_types.lua` 和 `wanxiang/wanxiang.lua`。
- 万象的 `wanxiang/custom_phrase.lua` 在第 107 行缓存自定义短语查询结果，在第 171 行起迭代主候选流并在循环内产出候选。主候选流全量缓冲的合成正例在 `eager_filter_lag.lua` 第 14 行。

---

## 5. 性能开销

基础阶段取 `no_smt` 的分阶段计时，SMT 阶段和含 SMT 总耗时取 `full_smt`。每组是同一台机器上的单次运行，单位为毫秒。

| 语料 | LOC | 加载/IR | Points-to | Taint | Nil AI | Hot-Path | **基础总耗时** | SMT 阶段 | **含 SMT 总耗时** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `networked_plugins` | 241 | 2.4 | 1.4 | 1.1 | 1.5 | 0.3 | **6.6** | 75.5 | **86.6** |
| `rime-ice` | 2,708 | 31.0 | 21.8 | 28.6 | 71.9 | 1.7 | **155.0** | 154.2 | **314.7** |
| `rime_wanxiang` | 22,036 | 232.1 | 243.0 | 267.2 | 2,467.9 | 16.3 | **3,226.4** | 28,448.0 | **31,261.1** |

万象基础扫描耗时 3.23 秒（约 6.8 kLOC/s），开启 SMT 后总耗时由迭代前的 41.03 秒降至 31.26 秒（因待检查告警由 205 条降至 134 条）。路径枚举优先探索距目标较近的后继，并使用 `max_steps=4096` 上限。遇到截断且未得到 SAT 候选时，保留告警并标记 `UNKNOWN`。

---

## 6. 威胁与局限性（Threats to Validity）

1. 真实仓库只扫描了所列提交的 `lua/` 目录。降级控制流与未解析依赖使两套扫描均不完整，告警数用于描述当前分析覆盖。
2. Precision、Recall 和 F1 来自这 10 个合成文件的 18 个标注点，适用于现有规则和样本。真实仓库的告警需要独立核验。
3. 流式检测跟踪主候选流的局部复制和已解析调用的实参传递。惰性加载豁免要求证明缓存状态能保留到下次调用。
4. 动态表键折叠到 `t[*]`，可能合并不同字段的数据流。SMT 的 SAT 模型描述已建模的路径约束，只提供候选反例。

# RimeGuard 系统评测与消融实验报告（Phase 5 Evaluation & Ablation）

本次在 macOS arm64 上用 Python 3.11 运行工作树代码。各配置独立运行 3 次，耗时取中位数。版本、内容哈希、原始计时和告警位置见 [eval_results.json](eval_results.json)。复现实验请使用对应的代码提交，包版本号仍为 0.1.0。

## 1. 评测语料与复现

在仓库根目录同步锁定的依赖，并将两个真实语料检出到指定提交。已有本地克隆时，在各克隆目录用 `git rev-parse HEAD` 核对提交，用 `git status --short -- lua` 核对 Lua 工作树。

```bash
uv sync --locked --extra dev

git clone --no-checkout https://github.com/iDvel/rime-ice.git benchmarks/real_world/rime-ice
git -C benchmarks/real_world/rime-ice checkout --detach 927e1cf1d3eeb9bf4be85e3f684dba4dd485b6f6

git clone --no-checkout https://github.com/amzxyz/rime_wanxiang.git benchmarks/real_world/rime_wanxiang
git -C benchmarks/real_world/rime_wanxiang checkout --detach 9d644369e4f8757843be3e062630f27230582bfa

uv run python scripts/evaluate.py --repeat 3 --out docs/eval_results.json
```

`networked_plugins` 随 RimeGuard 仓库提供。脚本在实验开始前检查三套语料。任一语料缺失或没有 Lua 文件时，命令返回退出码 2，保留已有结果。JSON 中的 `lua_sha256` 由排序后的 Lua 相对路径和文件内容哈希计算，可用于核对实际扫描的快照。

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

[标注说明](BENCHMARKS.md)区分 27 个合成正例与 30 个真实抽查点。完整配置命中全部合成正例，裁剪 5 条误报。真实抽查仍发现 9 个小时格式转换相关误报。

评测按 Lua 树内容哈希绑定雾凇词表缺失假设和真实抽查标注。快照变化会取消对应假设与计分。万象的 `bit32` 按 Lua 5.2 标准库处理，扫描范围内有同名模块时优先分析本地源码。

## 2. 消融结果

以 `no_smt` 为基础。各组依次开启 SMT、保持基础配置、关闭生命周期 Harness、关闭 Nil 分支精化、关闭惰性加载豁免，以及仅关闭 Nil 分支精化并开启 SMT。关闭 Harness 时缺失宿主输入和共享 env，门禁为 `INCOMPLETE_SCAN`。

| 语料 | 配置 | PRIV | NIL | PERF（非 INFO / 总计） | UNSAT | SAT 候选 | UNKNOWN | 总耗时 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rime-ice | `full_smt` | 1 | 20 | 1 / 1 | 0 | 22 | 0 | 213.5 |
| rime-ice | `no_smt` | 1 | 20 | 1 / 1 | 0 | 0 | 0 | 156.3 |
| rime-ice | `no_harness` | 1 | 20 | 1 / 1 | 0 | 0 | 0 | 119.9 |
| rime-ice | `no_branch_refinement` | 1 | 76 | 1 / 1 | 0 | 0 | 0 | 157.6 |
| rime-ice | `no_lazy_exemption` | 1 | 20 | 1 / 1 | 0 | 0 | 0 | 150.8 |
| rime-ice | `smt_without_branch` | 1 | 59 | 1 / 1 | 17 | 31 | 30 | 613.6 |
| rime_wanxiang | `full_smt` | 5 | 116 | 6 / 6 | 0 | 87 | 40 | 3,218.4 |
| rime_wanxiang | `no_smt` | 5 | 116 | 6 / 6 | 0 | 0 | 0 | 2,823.3 |
| rime_wanxiang | `no_harness` | 5 | 108 | 6 / 6 | 0 | 0 | 0 | 2,374.2 |
| rime_wanxiang | `no_branch_refinement` | 5 | 572 | 6 / 6 | 0 | 0 | 0 | 2,176.0 |
| rime_wanxiang | `no_lazy_exemption` | 5 | 116 | 6 / 6 | 0 | 0 | 0 | 2,831.5 |
| rime_wanxiang | `smt_without_branch` | 5 | 425 | 6 / 6 | 147 | 157 | 279 | 5,259.7 |
| networked_plugins | `full_smt` | 11 | 4 | 12 / 13 | 5 | 28 | 0 | 50.0 |
| networked_plugins | `no_smt` | 12 | 5 | 15 / 16 | 0 | 0 | 0 | 9.7 |
| networked_plugins | `no_harness` | 11 | 5 | 16 / 16 | 0 | 0 | 0 | 6.9 |
| networked_plugins | `no_branch_refinement` | 12 | 23 | 15 / 16 | 0 | 0 | 0 | 9.8 |
| networked_plugins | `no_lazy_exemption` | 12 | 5 | 16 / 16 | 0 | 0 | 0 | 9.5 |
| networked_plugins | `smt_without_branch` | 11 | 5 | 12 / 13 | 22 | 29 | 0 | 60.9 |

## 3. 准确性与覆盖

合成样本按相对路径、行、列和规则 ID 匹配非 INFO 告警。未匹配的预测计 FP，遗漏的标注计 FN。真实样本仅对抽查点计分，其余位置既不计错也不计对。

| 合成基准配置 | TP | FP | FN | 精确率 | 召回率 | F1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `full_smt` | 27 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `no_smt` | 27 | 5 | 0 | 0.844 | 1.000 | 0.915 |
| `no_harness` | 23 | 9 | 4 | 0.719 | 0.852 | 0.780 |
| `no_branch_refinement` | 27 | 23 | 0 | 0.540 | 1.000 | 0.701 |
| `no_lazy_exemption` | 27 | 6 | 0 | 0.818 | 1.000 | 0.900 |
| `smt_without_branch` | 27 | 1 | 0 | 0.964 | 1.000 | 0.982 |

- 两个真实快照的完整配置合计命中 12 个抽查正例，正确排除 9 个反例，另有 9 个误报。标注来自定向抽查，不能外推整体精确率或召回率。
- 万象的 7 个原有 Nil 告警因跳转建模而消失。空候选或空规则直接跳至循环末尾，避免了未判空访问。其余两个正确排除的反例是有早退检查的文件句柄。
- 合成样本中，`guarded_dead_branch.lua` 的 4 处告警和 `mode_guard.lua` 的 1 处告警被判定不可达。关闭惰性豁免会把 `lazy_dict_cache.lua` 的初始化 I/O 升为高危。关闭 Harness 会影响宿主输入到网络与文件的追踪。

## 4. SMT 开销与收益

按函数与基本块共享路径枚举，使用 Z3 增量求解复用公共前缀。不同分支独立维护符号绑定，Nil 查询只约束当前目标。路径截断、控制流降级或未能排除的未知结果均保留告警。SAT 只表示候选模型。

| 语料 | 加载与 IR | 指向 | 污点 | Nil | 热路径 | SMT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| rime-ice | 32.80 | 21.57 | 27.94 | 71.46 | 1.80 | 57.37 |
| rime_wanxiang | 243.45 | 243.56 | 262.66 | 2,024.51 | 15.42 | 437.23 |
| networked_plugins | 3.74 | 2.18 | 1.58 | 2.21 | 0.44 | 39.87 |

各阶段取 `full_smt` 的毫秒中位数，分项相加可能与总计略有差异。旧版万象单次 SMT 阶段为 28,448 ms，本次中位数为 437.23 ms。两次测量的 CFG 和检查数有变化，不能把所有加速归因于求解器。

开启分支精化后，两套真实语料的 SMT 额外裁剪数均为 0。关闭分支精化时，SMT 分别裁剪 17 和 147 条。两种方法有重叠，默认扫描仍使用分支精化并关闭 SMT。需要候选模型或针对复杂条件做额外检查时可加 `--smt`。

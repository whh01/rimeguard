# RimeGuard 开发版评测

六个真实仓库共 70 个 Lua 文件，另有 18 个合成文件。每套语料在同一进程中依次运行六种配置，每种重复三次，共 126 次。以毫秒中位数报告耗时。环境为 macOS arm64、Python 3.11.15、Z3 5.5.0。部分轮次与本地测试同时运行，计时仅作参考。详细版本、Lua 树摘要、逐轮计时、消融结果、告警位置与标注见[原始结果](eval_results.json)。

## 扫描结果

默认配置启用生命周期、分支精化和惰性加载豁免。完整配置额外开启 SMT。下表的告警数包含 INFO，门禁仅反映静态隐私规则和完整性。违规不能证明发生外泄。扫描不完整时，某类告警为零也不能据此判断安全。

| 语料 | 文件 / 行 | 默认 ms | 完整 ms | 完整配置的隐私 / Nil / 性能 | SMT 裁剪 / 检查 | 完整配置门禁 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| rime-ice | 29 / 2,708 | 235.3 | 256.1 | 1 / 6 / 1 | 0 / 8 | `OFFLINE_VIOLATION` |
| rime_wanxiang | 28 / 22,036 | 4656.8 | 4680.9 | 5 / 17 / 6 | 0 / 28 | `OFFLINE_VIOLATION` |
| select-character | 1 / 74 | 3.3 | 4.3 | 0 / 1 / 0 | 0 / 1 | `OFFLINE_VERIFIED` |
| google-translate | 7 / 596 | 23.7 | 25.4 | 0 / 1 / 0 | 0 / 1 | `INCOMPLETE_SCAN` |
| collection | 2 / 464 | 18.2 | 36.2 | 1 / 4 / 0 | 0 / 5 | `INCOMPLETE_SCAN` |
| aux-code | 3 / 2,016 | 228.2 | 307.2 | 8 / 3 / 11 | 0 / 22 | `OFFLINE_VIOLATION` |
| networked_plugins | 18 / 329 | 14.9 | 68.8 | 11 / 4 / 13 | 4 / 32 | `OFFLINE_VIOLATION` |

- 雾凇沿用钉住快照的可选旧词表缺失假设。默认 CLI 未加 `--assume-absent cold_word_drop/turn_down_words` 时会保留不完整状态。只在确认运行环境也不含该模块时采用此假设。
- GoogleTranslate 的三个模块依赖未解析的 `simplehttp`。collection 的 `unicode_translator.lua` 出现一处解析错误。保留两者的不完整结果，不排除失败样本。评测脚本仅做静态扫描。另在隔离的 Lua 环境中对少量日期和计算器案例做了复现。
- 六个真实快照在启用分支精化后均无额外 SMT 裁剪。雾凇有 1 次求解结果未知，万象有 3 次，aux-code 有 1 次，告警均保留。SAT 仅表示候选模型。

## 真实标注与已知偏差

[原始 30 个点](BENCHMARKS.md)、[第一批追加 93 个点](REAL_LABELS.md)和[本轮逐项复核 79 个预测](PREDICTION_REVIEW.md)合计 202 个标注点，绑定雾凇和万象的特定 Lua 树。按相对路径、行、UTF-8 字节列和规则 ID 匹配非 INFO 告警。其余四个真实仓库用于评估覆盖范围、完整性与耗时，不参与准确性计分。

| 默认和完整配置 | 命中正例 | 正确排除 | 误报 | 漏报 | 未标注预测 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 雾凇 | 8 | 33 | 0 | 0 | 0 |
| 万象 | 28 | 133 | 0 | 0 | 0 |
| 合计 | 36 | 166 | 0 | 0 | 0 |

原有 123 个标注点、两份 Lua 树哈希和可选模块假设保持不变。本轮从原 79 个预测中保留 21 个风险点，排除 58 个误报。逐点比较两种配置，雾凇减少 4 条、万象减少 54 条，均与新增反例对应。其余四个真实仓库和合成基准的非 INFO 告警集合不变。

其中 W43 只在早期公历模拟时钟下复现。若将当前日期限制在现代年份，并将该位置改按反例计分，两份快照合计为 35 个命中、166 个正确排除、1 个误报和 0 个漏报。参见[跨年边界与对照](CALENDAR_BOUNDARY.md)。

以上结果只适用于给定标注和配置。选点参考历史告警，同一守卫可能保护多个操作数，未进行独立盲审。零未标注预测仅表示这两种配置输出的非 INFO 位置均已复核，不能据此估计全仓库召回率。关闭分支精化等消融配置仍有额外的未标注预测，详见[原始结果](eval_results.json)。

## 合成基准消融

合成语料有 27 个标注正例，其他位置期待无非 INFO 告警。各配置的精确率和召回率仅适用于这些样本。除最后一行外，各关闭选项均从默认配置出发。

| 配置 | TP | FP | FN | 精确率 | 召回率 | F1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `full_smt` | 27 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| `no_smt` | 27 | 4 | 0 | 0.871 | 1.000 | 0.931 |
| `no_harness` | 23 | 8 | 4 | 0.742 | 0.852 | 0.793 |
| `no_branch_refinement` | 27 | 23 | 0 | 0.540 | 1.000 | 0.701 |
| `no_lazy_exemption` | 27 | 5 | 0 | 0.844 | 1.000 | 0.915 |
| `smt_without_branch` | 27 | 1 | 0 | 0.964 | 1.000 | 0.982 |

`full_smt` 排除 guarded_dead_branch 的三条和 mode_guard 的一条不可达告警。第 15 行的重复条件已由 Nil 分析处理，无需 SMT。关闭生命周期会遗漏四个标注点。最后一行关闭 Nil 分支精化但启用 SMT。单次成功不能保证其他插件得到相同结果。

## 复现

在仓库根目录、空的第三方语料目录下执行。已有快照时先核对提交及工作树，避免覆盖本地改动。以下六个第三方开源仓库的版权与许可证归各自原作者所有，本仓库不包含其源码副本，也不纳入发行包；文中的静态分析结果仅反映特定提交快照下的工具输出，不构成安全漏洞披露。克隆路径和扫描子目录见[脚本](../scripts/evaluate.py)的 CORPORA，Lua 内容摘要可与原始结果逐一比较。哈希变化时撤销相应标注及可选模块假设。

```bash
uv sync --locked --extra dev
mkdir -p benchmarks/real_world
git clone --no-checkout https://github.com/iDvel/rime-ice.git benchmarks/real_world/rime-ice
git -C benchmarks/real_world/rime-ice checkout --detach 927e1cf1d3eeb9bf4be85e3f684dba4dd485b6f6
git clone --no-checkout https://github.com/amzxyz/rime_wanxiang.git benchmarks/real_world/rime_wanxiang
git -C benchmarks/real_world/rime_wanxiang checkout --detach 9d644369e4f8757843be3e062630f27230582bfa
git clone --no-checkout https://github.com/BlindingDark/rime-lua-select-character.git benchmarks/real_world/rime-lua-select-character
git -C benchmarks/real_world/rime-lua-select-character checkout --detach d08b21864f452a1d4e774e45c1d1916c35c3bc28
git clone --no-checkout https://github.com/JACKCHAN000/Rime-Lua-GoogleTranslate.git benchmarks/real_world/Rime-Lua-GoogleTranslate
git -C benchmarks/real_world/Rime-Lua-GoogleTranslate checkout --detach 3759db8f4df7881d220883302fa9fa659f17e72f
git clone --no-checkout https://github.com/baopaau/rime-lua-collection.git benchmarks/real_world/rime-lua-collection
git -C benchmarks/real_world/rime-lua-collection checkout --detach 1ac56c78a0d6b04fe756cf8cb1a2f8388b4d960d
git clone --no-checkout https://github.com/HowcanoeWang/rime-lua-aux-code.git benchmarks/real_world/rime-lua-aux-code
git -C benchmarks/real_world/rime-lua-aux-code checkout --detach f9780033396f8998697c2a004d40bd543c46308b
uv run python scripts/evaluate.py --repeat 3 --out reports/candidate.json
uv run pytest tests/test_reviewed_cases.py -rx
```

任一目录缺失或为空时脚本退出 2。三轮的告警点、门禁、SMT 统计或不完整原因不一致时中止。请先比较候选结果和旧快照，逐条复核差异后再更新快照。语料分布的早期统计见[历史基线](CORPUS_BASELINE.md)，调用链复核见[案例](CASE_STUDY.md)。

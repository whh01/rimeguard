# 性能基线与回归检查

从源码仓库根目录运行。首次同步依赖后，测量无需下载真实插件。

```bash
uv sync --locked --extra dev
uv run --offline --locked python scripts/benchmark.py --out reports/performance.json
uv run --offline --locked python scripts/benchmark.py --check --repeat 3
```

## 测量范围

[首份基线](performance_baseline.json)来自 macOS arm64、Python 3.11.15，记录五轮独立进程测量及依赖版本。每个进程固定 `PYTHONHASHSEED=0`，单轮超时 30 秒。

| 场景 | 工作负载 | 中位耗时 | 峰值内存中位数 |
| --- | --- | ---: | ---: |
| networked_smt | 仓库内 18 个 Lua 文件，含跨文件分析和 33 次 SMT 检查 | 51.71 ms | 65.41 MiB |
| large | 临时生成 64 个插件共 3,904 行，包含字段访问、早退与辅助调用，关闭 SMT | 136.76 ms | 51.09 MiB |

耗时复用 [evaluate.py](../scripts/evaluate.py) 的计时，从加载 Lua 开始，到可选的 SMT 精化结束。解释器启动、读取规则、生成语料和渲染报告不计时。内存统计进程生命周期的峰值驻留集，包含解释器、原生库及分析结果整理。Linux 和 macOS 读取 `ru_maxrss`，Windows 读取峰值工作集。不同系统的内存口径和运行时开销有差异。

## 如何解释结果

默认仅测量。`--check` 按场景比较中位数。耗时上限取基线的 8 倍与 500 ms 中的较大值，内存上限取基线的 3 倍与 256 MiB 中的较大值。宽松阈值用于在共享 CI 机器上识别严重退化。较小的波动请在相同硬件与依赖下重复对照，同时查看原始样本。

- 退出 0 表示测量成功且所有启用的检查通过。
- 退出 1 表示超出预算。先检查同机复测结果和异常样本。
- 退出 2 表示参数、测量或可比性问题。脚本校验语料哈希（统一 CRLF 为 LF）、模块数、函数数及 SMT 检查数。遇到超时或分析不完整也会拒绝比较。

有意改变语料或分析范围时，先检查差异，再在稳定环境中用默认五轮生成候选 JSON。核对结果后人工替换 `docs/performance_baseline.json`，同步表格并说明原因。真实语料上的评测另见[消融实验](EVALUATION.md)。

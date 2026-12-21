# 项目配置、告警基线与 SARIF

从项目根目录执行以下命令。先在已复核的提交上生成基线，再用相同的目标、规则和分析选项检查后续改动。示例假设插件位于 `lua/`。

## 从全量检查切换到新增告警检查

```bash
rimeguard scan lua/ --smt --write-baseline .rimeguard-baseline.json
rimeguard scan lua/ --smt --baseline .rimeguard-baseline.json --fail-on-new \
  --format sarif --out reports/rimeguard.sarif
```

第一条命令仍会显示告警。确认结果后，把基线纳入版本管理。第二条命令读取基线，保留全部当前告警，在每条结果上标明 `new` 或 `unchanged`。即使新增检查退出 0，仍可能有既有隐私告警，隐私状态仍按全部当前诊断计算。

| 结果 | 默认 | `--fail-on-violation` | `--baseline FILE --fail-on-new` |
| --- | ---: | ---: | ---: |
| 完整，无 HIGH 或 CRITICAL | 0 | 0 | 0 |
| 完整，仅有既存的 HIGH 或 CRITICAL | 0 | 1 | 0 |
| 完整，有新增 HIGH 或 CRITICAL | 0 | 1 | 1 |
| 扫描不完整 | 0 | 2 | 2 |

`--baseline` 单独使用时只比较。两种阻断选项互斥。缺少所需基线、无效配置、没有可扫描文件、基线读写错误均退出 2。不完整扫描禁止写基线，旧基线保持原样。

## 项目默认值

建立基线后，可将以下内容保存为项目根的 `rimeguard.toml`。也可以把同一组键写在 `pyproject.toml` 的 `[tool.rimeguard]` 下。

```toml
smt = true
format = "sarif"
baseline = ".rimeguard-baseline.json"
fail_on_new = true
# 按需启用。变更分析范围和策略后请重新复核基线。
# rules = "rules/local.yaml"
# exclude = ["vendor/", "tests/**/fixture.lua"]
```

此时只需运行 `rimeguard scan lua/ --out reports/rimeguard.sarif`。要核对全量告警，运行 `rimeguard scan lua/ --format rich --fail-on-violation`。

- 仅从当前工作目录自动读取配置。优先使用 `rimeguard.toml`，其次为 `pyproject.toml`，两者不合并。不会向上搜索或进入扫描目标寻找配置。`--config FILE` 指定单个文件，`--no-config` 禁用自动读取。
- 优先级从高到低为命令行、配置文件、内置默认值。命令行正向指定一种门禁会覆盖配置里的另一种。`--no-smt` 等否定选项可关闭对应开关。重复的 `--exclude` 或 `--assume-absent` 作为整组替换配置列表。
- 配置内的 `rules` 和 `baseline` 相对配置文件目录解析，命令行路径相对当前工作目录解析。输出路径和写入基线只能由命令行指定。未知键和错误类型会被拒绝。
- 布尔键包括 `smt`、`harness`、`branch_refinement`、`lazy_load_exemption`、`show_info`、`verbose`、`fail_on_violation`、`fail_on_new`。默认启用生命周期、分支精化和惰性加载豁免。`format` 支持 `rich`（默认）、`json`、`markdown`、`md`、`sarif`。`assume_absent` 仅用于已核实不存在的可选模块。
- `exclude` 为区分大小写的相对路径模式列表，使用正斜杠。单段名称匹配任意深度，末尾斜杠限定目录。多段模式从扫描根开始，`**` 匹配零或多段。例如 `--exclude 'vendor/' --exclude 'tests/**/mock*.lua'`。目录扫描以目标目录为根，单文件以最近的 `lua/` 祖先或所在目录为根。已排除的本地依赖被导入时，扫描会标记不完整。

## 如何维护基线

新建的 v2 快照在告警指纹之外保存扫描上下文。规则取合并后的 SHA-256 摘要，分析开关包括 SMT、生命周期、分支精化与惰性加载豁免。排除模式和假设缺失的模块各自去重、排序后计算摘要。目标按文件或目录类型和工作目录相对路径计算摘要；工作目录外的目标使用绝对路径计算，换机器时可能触发提示。快照不保存路径、模块名或源码明文。新增和删除文件不改变目标摘要。

读取 v1 快照时，工具提示缺少上下文。读取 v2 时，工具列出发生变化的项目。提示写入标准错误，也可在 JSON 的 `summary.baseline_warning`、SARIF 的 `runs[0].properties.baseline_warning` 和文本报告中查看。提示不改变指纹匹配或退出码。遇到提示时请复核差异，再决定是否更新基线。升级 v1 时可在原提交上用相同选项写出新的候选文件，核对后再替换。

指纹由相对路径、规则、类别、严重级别、函数、消息和诊断覆盖的源码行生成，忽略行号、行尾格式和片段首尾空白。同一指纹逐条匹配，复制一条已有告警仍会得到一条新增告警。行号平移通常不影响匹配。重命名、改写同一行或规则消息变化可能导致重新计数。相同位置和内容下的上游数据流变化也可能无法区分。

扫描比较所有保留的诊断，包括 INFO，排除 SMT 裁剪结果。JSON 的 `summary.baseline` 汇总 `new`、`unchanged` 和 `resolved`，诊断提供 `fingerprint` 和 `baseline_state`。不完整时 `resolved` 为 `null`。该数值仅表示本次未再匹配，排除文件、变更规则也会改变结果。

基线固定后，CI 中只读使用。检查外部贡献时，从可信目标分支读取配置、规则和基线，避免待审变更自行批准新告警。定期从修复后的提交生成候选基线，例如 `rimeguard scan lua/ --write-baseline reports/candidate.json --no-fail-on-new`，人工复核后替换旧文件。比较输入、快照输出和报告必须使用不同路径。只在复核过的状态下更新，避免让重新出现的旧问题继续通过。

## SARIF 2.1.0

`--format sarif` 生成 [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/sarif-v2.1.0-os.html) JSON。省略 `--out` 时写入标准输出。默认 Rich 模式可通过 `--out report.sarif` 或 `--out report.sarif.json` 同时保存报告。RimeGuard 不会上传文件。

- HIGH 和 CRITICAL 对应 `error`，MEDIUM 对应 `warning`，LOW 和 INFO 对应 `note`。位置采用从 1 开始的行号和 UTF-16 列号。仓库内运行时优先使用相对工作目录的 URI，外部目标回退到相对扫描根的路径。
- `runs[0].properties` 提供隐私状态、完整性、排除文件数、规则摘要和可选基线统计。扫描不完整时，`invocations[0].executionSuccessful` 为 `false`，通知中包含原因。
- `results` 保留现存诊断，包含 `partialFingerprints["rimeguard/1"]` 和比较时的 `baselineState`。已消失的告警仅计入统计。共享前仍需检查路径、消息和模块名称。

## 输出文件保护

`cfg`、`cg` 和 `scan` 会拒绝写入 Lua 源码、TOML、YAML、当前输入文件、符号链接、多硬链接和非普通文件。报告与基线必须使用不同路径。失败时返回 2。普通输出文件可以被替换，请专门指定输出目录。每份文件在同目录写完临时文件后单独替换，第二份失败时第一份可能已经更新。

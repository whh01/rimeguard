# 误报、漏报与工具对照

## Nil 回归记录

[完整清单](eval_results.json)位于每套已标注语料的 `runs.full_smt.reviewed_score`。其中 `fp_items` 为误报，`fn_items` 为漏报，条目依次记录相对文件、行、列和规则。两批追加标注的条件与边界见[第一批复核](REAL_LABELS.md)和[79 个预测的逐条依据](PREDICTION_REVIEW.md)。

| 类型 | 实例 | 预期与复核方法 |
| --- | --- | --- |
| 已修复漏报 | 雾凇 select_character.lua 第 45 行 | 动态模式匹配可能失败，使用第二个返回值加一前需判空。常量模式可得到不同结果，复现时保留动态参数。 |
| 已修复漏报 | 万象 super_replacer.lua 第 351 行 | 调用者直接对包装函数的首个返回值调用 lines。沿 wanxiang.lua 第 220–236 行检查缺失路径和打开失败分支。 |
| 已修复误报 | 雾凇 unicode.lua 第 21、27、29 行 | 前缀经单字节截取，缓存字段只有该来源。成功匹配后的首捕获是非空十六进制串，可按基数 16 转换。 |
| 已修复误报 | 万象 super_replacer.lua 第 1543、1545–1547 行等 | 工作区中两个表共同初始化。复核复用路径上的字段约定，不要全局假定任意表字段存在。 |
| 已修复误报 | 雾凇 lunar.lua 第 73 行 | 当前日期和成功匹配的数字串都至少含一位数字。早退排除 nil 后，截取前四位至少得到一位，足以保证转换成功。 |
| 已修复误报 | 万象 auto_phrase.lua 第 25 行 | 外层判真后立即用内置 `pcall` 调用匿名闭包。闭包第一次读取同一捕获变量的字段前没有其他操作。 |

[离线回归用例](../tests/test_reviewed_cases.py)覆盖两个已修复的漏报、关联初始化、循环出口和守卫失效。[字符串回归](../tests/test_string_shapes.py)检查动态前缀、模式捕获、日期切片和分支合并。[闭包回归](../tests/test_nil_closure_guards.py)同时验证同步调用、重绑定、逃逸和中间写入。遇到动态键写入、前缀可能引入额外捕获、切片可能为空或守卫失效时，仍需保留告警。真实快照可用且哈希匹配时，默认和开启 SMT 两种配置均须通过全部标注。

### 本轮复核

- 雾凇 `reduce_english_filter.lua` 第 67 行的列表为空时循环上界为 -1，循环体不会执行。第 99 行的索引来自第 15 行的 `get_int`，配置缺失时仍有空值风险。分别作为 I5、I6 验证。
- 万象 `super_replacer.lua` 第 984、985 行在 `kList` 检查后使用 `get_list()`，已核实绑定契约，排除两条误报。普通 Lua 表有同名属性时不能这样推断。
- 万象 `shijian.lua` 第 2896 行的处理要求日期以数字结尾。早期公历模拟时钟下可以触发错误，详见[现场复核和现代日期对照](CALENDAR_BOUNDARY.md)。
- 历史评测中，雾凇 `lunar.lua` 第 73 行第 28 列与第 8 列共用一次转换，只有后者纳入标注。万象另有七个位置在本轮开始前已消除，分别是 shijian.lua 第 2490 行的另外两次调用、super_calculator.lua 第 3159 行的另一次访问、super_lookup.lua 第 1530 行和 super_replacer.lua 第 542、1503、1506 行的长度操作。它们都不属于本轮 79 个预测。

新增案例时先固定版本、输入假设、源码坐标与规则，尽量用脱敏代码复现。给正例补一个带守卫的反例。先对照旧结果复核，再更新标注及评测快照。未复核的告警不计入误报。

## 共用样本对照

在 macOS arm64 上对 [18 个合成文件](../benchmarks/networked_plugins)分别运行三个工具。保留默认宿主环境，不预声明 Rime 全局变量。LuaLS 使用 Warning 及以上，RimeGuard 统计非 INFO。各工具的规则和阈值不同，不按总数排名。

| 工具 | 本次输出 |
| --- | --- |
| Luacheck 1.2.0，Lua 5.5 | 37 条。25 条 W212 未使用参数，12 条 W113 未定义变量。 |
| LuaLS 3.19.4 | 16 条。12 条 undefined-global、2 条 need-check-nil、各 1 条 deprecated 和 discard-returns。 |
| RimeGuard 0.2.0，开启 SMT | 27 条。11 条隐私、4 条 Nil、12 条性能。另有 1 条 INFO 惰性加载豁免。 |

- LuaLS 和 RimeGuard 都在 unchecked_reader.lua 第 4 行、shell_dict_lookup.lua 第 19 行提示文件句柄可能为空。RimeGuard 另标出 selection_guard.lua 第 9 行和 eager_filter_lag.lua 第 11 行的字段访问。
- input_log.lua 第 5 行的输入写入、net_helper.lua 第 11 行的跨文件网络流和 eager_filter_lag.lua 第 14 行的候选缓冲，仅在本次 RimeGuard 输出中出现对应风险提示。
- Luacheck 与 LuaLS 指出了未声明的宿主全局变量。LuaLS 还提示 obfuscated_loader.lua 第 10 行使用弃用的 API，RimeGuard 在同一行提示动态执行。这些差异只代表本次版本和配置。

### 复现

预先安装上述版本并从仓库根目录运行。Luacheck 和 LuaLS 发现问题时可返回 1。LuaLS 的 check.json 可能含本机路径，保留在本地。

```bash
luacheck --no-config --no-color --codes --formatter plain benchmarks/networked_plugins
lua-language-server --check="$PWD/benchmarks/networked_plugins" --checklevel=Warning --check_format=json --logpath="$PWD/reports/luals"
uv run rimeguard scan benchmarks/networked_plugins --no-config --smt --format json --out reports/compare.json
```

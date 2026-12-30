# 联网插件基准的标注依据

[基准目录](../benchmarks/networked_plugins)含 18 个 Lua 文件、27 个非 INFO 标注点。每个点以相对路径、行、列、规则 ID 区分，见 [NETWORKED_GROUND_TRUTH](../scripts/evaluate.py)。未标注处期待无非 INFO 告警。同一次调用可同时触发 Nil 与性能规则。

以下 8 个新增样例按 [评测快照](EVALUATION.md)中的代码模式手工推导，含 9 个新增标注点。样例改变了输入、调用时机或保护条件，仅用来检验规则，不代表原项目存在相同问题。分析只读取 Lua 源码，无需运行这些插件。

| 样例 | 参考位置 | 人工判定 |
| --- | --- | --- |
| `guarded_reader`、`unchecked_reader` | 万象 `lua/wanxiang/set_input_types.lua` 第 3–12 行 | 初始化时读文件且打开失败即返回，无告警。改为按键时调用辅助函数并移除早退后，打开与读取各有一次热路径 I/O，读取还可能调用 nil 接收者的方法。 |
| `bounded_prefix_filter`、`streaming_filter` | 雾凇 `lua/long_word_filter.lua` 第 21–49 行 | 前者最多缓存三项，计一处低风险有界缓冲。后者通过别名遍历并逐项输出，无缓冲。 |
| `input_log`、`status_log` | 雾凇 `lua/cold_word_drop/logger.lua` 第 17–26 行 | 两个版本在热路径打开日志，各记一次 I/O。只有将输入拼接后传给辅助函数的版本计一次隐私写入。 |
| `selection_guard` | 雾凇 `lua/select_character.lua` 第 28–29 行 | 首次读取有早退保护。清空上下文后重新查找候选，未检查就访问字段，计一次 Nil 解引用。 |
| `mode_guard` | 自拟的配置早退对照 | 第 4 行排除 disabled，故第 6 行热路径 I/O 应被 SMT 裁剪。第 10 行的 enabled 分支仍可执行，保留一处 I/O。 |

运行 `uv run pytest tests/test_phase5_evaluation.py` 可离线验证基准。更改样例行列后，应按源码重新核对标注。完整消融实验还需要六份真实快照。

## 真实快照抽查

[评测脚本](../scripts/evaluate.py) 将标注绑定到两个 Lua 目录的内容哈希。原始抽查有 12 个正例、18 个反例，另有[第一批追加标注](REAL_LABELS.md) 3 正 90 反和[第二批追加标注](PREDICTION_REVIEW.md) 21 正 58 反，共 202 个标注点，逐点匹配文件、行、列与规则。正例表示符合静态规则，例如常量字符串交给 `load` 也符合动态执行规则。命中这类规则不能据此认定发生外泄。样本从已知告警和受保护访问中选取，存在选择偏差，未标注预测单列，不计算全仓库 F1。

| 来源 | 正反例 | 源码依据 |
| --- | --- | --- |
| 雾凇 `calc_translator.lua:214`、`cold_word_drop/processor.lua:20,36` | 3 正 | 输入表达式传入 `load`，可能未设置的 HOME 直接参与拼接，按键处理函数调用写入助手打开文件。 |
| 万象 `bit.lua:88`、`random_tools.lua:80`、`super_calculator.lua:172,177` | 4 正 | 前两处加载常量位运算实现，后两处按 Lua 版本选择表达式编译入口。 |
| 万象 `set_input_types.lua:4,7,15,18,25` | 5 正、2 反 | 方案切换从输入入口触发三处打开和一次读取，读入的文件内容经替换后写回。第 7、18 行的句柄均有早退检查，不应触发 NIL_CALL。 |
| 万象 `auto_phrase.lua:271`、`charset_filter.lua:222–230`、`super_replacer.lua:953` | 7 反 | 访问前的空值分支跳至循环末尾或返回。覆盖一个候选字段读取和六个规则方法调用。 |
| 雾凇 `date_translator.lua:50–56`、万象 `shijian.lua:1602` | 9 反 | 假设使用标准时间库、有效时间且 `%H` 正常返回两位小时数，此时转为数字再比较不会因 nil 出错。v0.1.1 已对标准库的单个十进制日期字段建模。 |

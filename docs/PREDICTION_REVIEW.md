# 79 个预测的逐项复核

两份固定快照的上一轮默认与完整配置在原 123 个标注点以外给出了相同的 79 个非 INFO 预测。逐点对照源码后，雾凇的 7 项中保留 3 项、排除 4 项，万象的 72 项中保留 18 项、排除 54 项。本轮原有标注不变。按[评测方法](EVALUATION.md)固定 Lua 树摘要、相对路径、行、UTF-8 字节列与规则。

“保留”表示该操作数或调用点应提示风险。“排除”表示在列出的条件下可以排除该处风险。相同根因可能对应多个操作数，先前抛错、调用者捕获异常或不同的宿主配置都可能影响最终表现。W43 的标签依据包含[早期公历模拟时钟复现](CALENDAR_BOUNDARY.md)，只考虑现代日期时应单独报告。W59、W61 的函数体还在隔离环境中用 Lua 5.3、5.4、5.5 复验过，分别在 2805、2898 报错。W60 与 W59 共享失败的模式匹配。

Rime 契约参考 [Context 的菜单及预编辑读取](https://github.com/rime/librime/blob/master/src/rime/context.cc#L42-L60)、[末段与候选选择](https://github.com/rime/librime/blob/master/src/rime/segmentation.cc#L42-L50)、[Lua 选中索引写入](https://github.com/hchunhui/librime-lua/blob/master/src/types.cc#L178-L187)、[空组字区的 back](https://github.com/hchunhui/librime-lua/blob/master/src/types.cc#L839-L842)、[配置列表类型](https://github.com/rime/librime/blob/master/src/rime/config/config_types.h#L62)和 [Lua 配置绑定](https://github.com/hchunhui/librime-lua/blob/master/src/types.cc#L1131-L1186)。非空菜单可以证明存在末段，仍需单独核实选中索引。配置项的类型检查只保护已验证的那个对象。

[机器可读清单](../scripts/prediction_review.json)由评测脚本读取。分析器不加载标注、快照哈希或路径清单。标注覆盖的是这批预测，在关闭分支精化等消融配置下仍有额外的未标注预测。

## 雾凇

| 编号 | 文件与位置 | 规则 | 判断 | 源码依据 |
| --- | --- | --- | --- | --- |
| I1 | `cold_word_drop/processor.lua:111:15` | `NIL_DEREF` | 保留 | 107–111 仅检查菜单存在，当前索引可被改写，越界时所选候选仍可能为空。 |
| I2 | `convert_ar_num_to_zh.lua:110:50` | `NIL_OP` | 保留 | 99–110、117–120 导出的 digits 可接收含符号或小数点的值，逐字转换非数字会得到 nil。 |
| I3 | `number_translator.lua:17:30` | `NIL_OP` | 排除 | 11–20 局部函数只声明、从未读取或导出，无法进入。若将来接入调用，12 行的转换仍需判空。 |
| I4 | `number_translator.lua:54:30` | `NIL_OP` | 排除 | 7、51–54、76–82、119–134 仅传入十进制捕获或其片段，倒序枚举在字符串长度内，空串不进循环。 |
| I5 | `reduce_english_filter.lua:67:22` | `NIL_CALL` | 排除 | 64–67 列表缺失时上界为 -1，初值为 0 的递增循环不执行。只判断调用接收者。 |
| I6 | `reduce_english_filter.lua:99:25` | `NIL_OP` | 保留 | 15、99 缺少 idx 时 get_int 可返回 nil，候选循环首次计算位置前未判空。 |
| I7 | `search.lua:219:29` | `NIL_OP` | 排除 | 209–219 同一次回调对同一输入和同一模式重复匹配。首次已排除失败，读取预编辑文本不改变输入。 |

## 万象

| 编号 | 文件与位置 | 规则 | 判断 | 源码依据 |
| --- | --- | --- | --- | --- |
| W1 | `wanxiang/charset_filter.lua:205:20` | `NIL_DEREF` | 排除 | 183–205、213–230 从 ConfigMap:get 取得的 ConfigItem 已确认 type 为 kList，get_list() 的 ConfigList 转型成立，size 可读。 |
| W2 | `wanxiang/charset_filter.lua:205:44` | `NIL_CALL` | 排除 | 同一列表由 203–204 行保证非空，get_value_at 的接收者安全。元素本身在 187 行另判空。 |
| W3 | `wanxiang/force_upper_aux.lua:185:29` | `NIL_OP` | 排除 | 24–40、69–71、169–185 初始化计数为 0。每轮首次递增前存入必返表的切分结果，此后仅重置计数，直到 fini 才清除表。 |
| W4 | `wanxiang/force_upper_aux.lua:207:25` | `NIL_DEREF` | 排除 | 24–40、169–185、206–207 同一快照用 table.insert 连续构造，遍历范围是 1 到快照长度。 |
| W5 | `wanxiang/number_conversion.lua:84:39` | `NIL_OP` | 排除 | 46–56、91–129、436–447 十进制捕获经去前导零、分组后逐字取数，循环只访问已有数字。 |
| W6 | `wanxiang/number_conversion.lua:183:39` | `NIL_OP` | 排除 | 46–56、158–169、457–463 小数部分只含数字，截取与删除尾零不引入其他字符，空串提前返回。 |
| W7 | `wanxiang/number_conversion.lua:370:27` | `NIL_OP` | 排除 | 355–381、395–399 初始是十进制串。基数为 2、8 或 16，余数小于基数，商位为 0–9，下一轮仍为数字串。 |
| W8 | `wanxiang/shijian.lua:110:36` | `NIL_OP` | 排除 | 103–107 行从 1 步进 5，最迟在 96 将 x 赋给 i 并跳出，i 非空。 |
| W9 | `wanxiang/shijian.lua:113:18` | `NIL_OP` | 排除 | 103–107 行从 1 步进 5，最迟在 96 将 x 赋给 i 并跳出，i 非空。 |
| W10 | `wanxiang/shijian.lua:113:29` | `NIL_OP` | 排除 | 103–107 行从 1 步进 5，最迟在 96 将 x 赋给 i 并跳出，i 非空。 |
| W11 | `wanxiang/shijian.lua:113:45` | `NIL_OP` | 排除 | 103–107 行从 1 步进 5，最迟在 96 将 x 赋给 i 并跳出，i 非空。 |
| W12 | `wanxiang/shijian.lua:113:61` | `NIL_OP` | 排除 | 103–107 行从 1 步进 5，最迟在 96 将 x 赋给 i 并跳出，i 非空。 |
| W13 | `wanxiang/shijian.lua:1258:22` | `NIL_OP` | 保留 | 1254 定义全局 Dec2bin，外部可传入非数值串，1257 转数为空。 |
| W14 | `wanxiang/shijian.lua:1273:24` | `NIL_OP` | 保留 | 1254 定义全局 Dec2bin，外部可传入非数值串，1257 转数为空。按独立使用点评分，前一处异常可阻止本处实际执行。 |
| W15 | `wanxiang/shijian.lua:1426:28` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W16 | `wanxiang/shijian.lua:1428:23` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W17 | `wanxiang/shijian.lua:1433:25` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W18 | `wanxiang/shijian.lua:1434:53` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W19 | `wanxiang/shijian.lua:1439:16` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W20 | `wanxiang/shijian.lua:1440:23` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W21 | `wanxiang/shijian.lua:1443:26` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W22 | `wanxiang/shijian.lua:1444:25` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W23 | `wanxiang/shijian.lua:1445:53` | `NIL_OP` | 排除 | 1422 要求 1388–1393 的校验通过，年月日均非空，循环内增减和 1–12 月份回绕维持该条件。 |
| W24 | `wanxiang/shijian.lua:1610:19` | `NIL_OP` | 保留 | 1605 定义全局 CnDate_translator，输入 123456Z 时第七位转数为空。 |
| W25 | `wanxiang/shijian.lua:1622:23` | `NIL_OP` | 保留 | 1605 定义全局 CnDate_translator，输入 123456Z 时第七位转数为空。按独立使用点评分，前一处异常可阻止本处实际执行。 |
| W26 | `wanxiang/shijian.lua:1935:28` | `NIL_CALL` | 排除 | 1933 的两个捕获同时成功，首项等于指定节气名时日期捕获非空。 |
| W27 | `wanxiang/shijian.lua:1937:27` | `NIL_CALL` | 排除 | 1933 的两个捕获同时成功，首项等于指定节气名时日期捕获非空。 |
| W28 | `wanxiang/shijian.lua:2043:31` | `NIL_OP` | 排除 | 2025 已要求 1388–1393 的校验通过，year 转数成功。 |
| W29 | `wanxiang/shijian.lua:2151:5` | `NIL_OP` | 排除 | 仅 2212 传入 2203 的当前日期，时间来自 2202 或 2873、2924，前四位年份为数字。 |
| W30 | `wanxiang/shijian.lua:2151:30` | `NIL_OP` | 排除 | 仅 2212 传入 2203 的当前日期，时间来自 2202 或 2873、2924，前四位年份为数字。 |
| W31 | `wanxiang/shijian.lua:2163:5` | `NIL_OP` | 排除 | 仅 2240 传入 2203 的当前日期，时间来自 2202 或 2873、2924，前四位年份为数字。 |
| W32 | `wanxiang/shijian.lua:2163:30` | `NIL_OP` | 排除 | 仅 2240 传入 2203 的当前日期，时间来自 2202 或 2873、2924，前四位年份为数字。 |
| W33 | `wanxiang/shijian.lua:2174:5` | `NIL_OP` | 排除 | 仅 2247 传入 2203 的当前日期，时间来自 2202 或 2873、2924，前四位年份为数字。 |
| W34 | `wanxiang/shijian.lua:2174:36` | `NIL_OP` | 排除 | 仅 2247 传入 2203 的当前日期，时间来自 2202 或 2873、2924，前四位年份为数字。 |
| W35 | `wanxiang/shijian.lua:2479:13` | `NIL_DEREF` | 保留 | 2467、2478–2479 未验证组字区非空，进入日期分支时写入 tags 的基表可能为空。 |
| W36 | `wanxiang/shijian.lua:2479:28` | `NIL_DEREF` | 保留 | 2467、2478–2479 同一分支右侧也读取未经判空的末段。 |
| W37 | `wanxiang/shijian.lua:2481:13` | `NIL_DEREF` | 保留 | 2467、2480–2481 非日期分支移除标签时未保护写入基表。 |
| W38 | `wanxiang/shijian.lua:2481:28` | `NIL_DEREF` | 保留 | 2467、2480–2481 非日期分支右侧读取同一可空末段。 |
| W39 | `wanxiang/shijian.lua:2604:5` | `NIL_DEREF` | 保留 | 2467、2586–2604 检查了配置与命令，未检查组字区，写入可能为空的末段。 |
| W40 | `wanxiang/shijian.lua:2604:20` | `NIL_DEREF` | 保留 | 2467、2586–2604 右侧读取可空末段。命令非空不保证上下文有末段。 |
| W41 | `wanxiang/shijian.lua:2824:35` | `NIL_OP` | 排除 | 2812、2814 确保日期串包含三段以短横线分隔的数字，2821 提取的月份、日期均非空。 |
| W42 | `wanxiang/shijian.lua:2824:53` | `NIL_OP` | 排除 | 2812、2814 确保日期串包含三段以短横线分隔的数字，2821 提取的月份、日期均非空。 |
| W43 | `wanxiang/shijian.lua:2896:33` | `NIL_CALL` | 保留 | 在可表示早期公历的时钟下，1000-01-02 查询包含上一周期的三位年。795 截取十字节留下空格，915 字典序比较放行，2895 匹配失败，2896 调用 nil。现代年份对照未触发。 |
| W44 | `wanxiang/shijian.lua:3021:5` | `NIL_DEREF` | 保留 | 2467、3021 未匹配命令的清理分支没有保护标签写入。 |
| W45 | `wanxiang/shijian.lua:3021:20` | `NIL_DEREF` | 保留 | 2467、3021 清理分支右侧仍读取同一未判空的末段。 |
| W46 | `wanxiang/super_calculator.lua:472:17` | `NIL_OP` | 排除 | 451–470 对新表取长度并排除 0 和大于 2，逐项检查数值，两个可达分支都为外层加法的 a 赋值。 |
| W47 | `wanxiang/super_calculator.lua:472:27` | `NIL_OP` | 排除 | 451–470 长度只可能为 1 或 2，两个分支均给幂运算的 a 赋已检查的 data[1]。 |
| W48 | `wanxiang/super_calculator.lua:472:35` | `NIL_OP` | 排除 | 451–470 长度只可能为 1 或 2，幂运算的 b 分别为 0 或已检查的 data[2]。 |
| W49 | `wanxiang/super_calculator.lua:473:17` | `NIL_OP` | 排除 | 451–470 两个可达分支都为减法的 a 赋已检查的 data[1]，472 后没有重赋。 |
| W50 | `wanxiang/super_calculator.lua:473:27` | `NIL_OP` | 排除 | 451–470 两个可达分支都为幂运算的 a 赋已检查的 data[1]。 |
| W51 | `wanxiang/super_calculator.lua:473:35` | `NIL_OP` | 排除 | 451–470 两个可达分支分别为幂运算的 b 赋 0 或已检查的 data[2]。 |
| W52 | `wanxiang/super_calculator.lua:482:12` | `NIL_OP` | 排除 | 451–470 依表长度穷举两个可达分支，a 均为已检查的 data[1]，至比较前未再赋值。 |
| W53 | `wanxiang/super_calculator.lua:488:12` | `NIL_OP` | 排除 | 451–470 依表长度穷举两个可达分支，b 为 0 或已检查的 data[2]，至比较前未再赋值。 |
| W54 | `wanxiang/super_calculator.lua:1555:27` | `NIL_OP` | 排除 | 1418–1425、1498、1508–1554 在 Delta&lt;0 下所有可能分支给 x1 赋值。E=0 时 F=0 会令 Delta=0，D=0 且 F&gt;0 会令 Delta=12F³&gt;0，故两处未覆盖组合均不可达。 |
| W55 | `wanxiang/super_calculator.lua:1555:46` | `NIL_OP` | 排除 | 1418–1425、1498、1508–1554 同一判别式约束排除条件链直落路径，x2 均由数字格式化或复数拼接得到。 |
| W56 | `wanxiang/super_calculator.lua:1555:65` | `NIL_OP` | 排除 | 1418–1425、1498、1508–1554 同一判别式约束排除条件链直落路径，x3 在 1511、1520、1529、1540、1551 分别赋值。 |
| W57 | `wanxiang/super_calculator.lua:1555:71` | `NIL_OP` | 排除 | 1418–1425、1498、1508–1554 同一判别式约束排除条件链直落路径，x4 在 1512、1521、1530、1541、1552 分别赋值。 |
| W58 | `wanxiang/super_calculator.lua:2358:16` | `NIL_OP` | 排除 | 2292–2320、2347–2357 排序表只插入正因子的十进制表示，可选上标追加在末尾，两个开头数字匹配都成功。 |
| W59 | `wanxiang/super_calculator.lua:2805:20` | `NIL_CALL` | 保留 | 2713–2717、2771、2844–2846、2837–2838、2814、2803–2804 例如 dwhs(1e308,"km","mm") 换算上溢为正无穷，科学计数法输出 inf 不含 e 和指数，首捕获为 nil。外层 3036 或 3109 的 pcall 可捕获错误。 |
| W60 | `wanxiang/super_calculator.lua:2807:20` | `NIL_CALL` | 保留 | 2803–2805 与 W59 同一上溢也令第二捕获为 nil。按独立使用点计风险，实际失败时 2805 已先中断，不能当作另一条独立崩溃路径。 |
| W61 | `wanxiang/super_calculator.lua:2898:16` | `NIL_OP` | 保留 | 2855–2895、2906–2910、2917–2921 例如 base("1.2.3",10,2) 的小数部分仍有小数点，字符表查找失败，先对 nil 减一才检查 -1。外层 3036 或 3109 的 pcall 可捕获错误。 |
| W62 | `wanxiang/super_comment_preedit.lua:118:44` | `NIL_OP` | 排除 | 63–64 两字段来自同次 match 的两个捕获，117 行左字段非空则右字段也有值。97–100 行 comment 有空串回退。 |
| W63 | `wanxiang/super_comment_preedit.lua:288:20` | `NIL_DEREF` | 排除 | 508–515 在 has_tone 且非 is_t9 时初始化映射。538–540、614–616 仅相同条件进入同步替换，524 行在 fini 才清理。 |
| W64 | `wanxiang/super_processor.lua:705:48` | `NIL_DEREF` | 排除 | 703–705 has_menu 真时 composition 必非空，两次读取间未调用会修改它的接口，back 返回段。 |
| W65 | `wanxiang/super_replacer.lua:282:24` | `NIL_DEREF` | 排除 | 276–293、300–313 由 ConfigMap:get 取得 ConfigItem，280 行已验证 kList，列表可读。 |
| W66 | `wanxiang/super_replacer.lua:283:31` | `NIL_CALL` | 排除 | 280–284 同一 kList 列表作接收者，元素值另外判空。 |
| W67 | `wanxiang/super_replacer.lua:957:36` | `NIL_DEREF` | 排除 | 939–956 从 ConfigMap:get 取得的选项已验证 kList，列表可读。 |
| W68 | `wanxiang/super_replacer.lua:958:41` | `NIL_CALL` | 排除 | 955–960 同一列表作接收者，元素另有短路守卫。 |
| W69 | `wanxiang/super_replacer.lua:984:36` | `NIL_DEREF` | 排除 | 939–941、979–983 从 ConfigMap:get 取得的标签已验证 kList，列表可读。 |
| W70 | `wanxiang/super_replacer.lua:985:41` | `NIL_CALL` | 排除 | 982–987 同一列表作接收者，元素另有短路守卫。 |
| W71 | `wanxiang/wanxiang.lua:148:15` | `PERF_HOTPATH_IO` | 保留 | 192–214、223 经路径查找打开文件。super_symbols 93–109、718 允许加载异常后再次在按键路径查找，不能只按 charset_filter 的缓存豁免。 |
| W72 | `wanxiang/wanxiang.lua:233:21` | `PERF_HOTPATH_IO` | 保留 | 220–236 super_symbols 57、93–109、718 在加载异常后会清空缓存，后续按键可重试打开，无法证明只执行一次。 |

# 真实 Rime 仓库语料基线统计（Phase 0 Corpus Baseline）

> **采样日期**：2026-12-01  
> **样本仓库**：`iDvel/rime-ice`（雾凇拼音）、`amzxyz/rime_wanxiang`（万象拼音）的 `lua/` 目录  
> **解析前端**：`tree-sitter-lua`（通过 `rimeguard.frontend.parser`）

本基线用于以真实数据驱动 Phase 1–3 的 IR 语法覆盖优先级、Lifecycle Harness 入口建模、Points-to / Call Graph 特性支持与规则库完善。

---

## 1. 语料规模与解析健康度

| 仓库 | Lua 文件数 | 总代码行数 | 最大文件 | 解析成功率 | 语法错误数 |
| :--- | :---: | :---: | :--- | :---: | :---: |
| `rime-ice` | 29 | 2,734 | `lua/pin_cand_filter.lua` (381 行) | 29/29 (100%) | 0 |
| `rime_wanxiang` | 28 | 22,053 | `lua/wanxiang/super_calculator.lua` (3,279 行) | 28/28 (100%) | 0 |
| **合计** | **57** | **24,787** | — | **57/57 (100%)** | **0** |

---

## 2. AST 语句与运算符频率分布

### 2.1 语句节点统计

| 语句类型 | `rime-ice` | `rime_wanxiang` | 合计 | Phase 1 处理策略 |
| :--- | :---: | :---: | :---: | :--- |
| `assignment_statement` | 550 | 5,689 | 6,239 | **P0 完整降级**（含多重赋值 276 处） |
| `function_call` | 706 | 5,044 | 5,750 | **P0 完整降级**（含冒号方法调用无重复求值脱糖） |
| `variable_declaration` | 280 | 3,106 | 3,386 | **P0 完整降级**（含模块顶层 `local` 状态） |
| `if_statement` (+ `elseif`/`else`) | 165 | 2,306 | 2,471 | **P0 完整降级**（含守卫分支精化） |
| `return_statement` | 151 | 1,873 | 2,024 | **P0 完整降级**（含多返回值） |
| `function_declaration` | 104 | 863 | 967 | **P0 完整降级**（含冒号方法定义 28 处） |
| `for_statement` (numeric / generic) | 71 (17/54) | 418 (210/208) | 489 (227/262) | **P0 完整降级**（尤其 `for cand in input:iter()`） |
| `break_statement` | 5 | 64 | 69 | **P0 完整降级** |
| `while_statement` | 0 | 59 | 59 | **P0 完整降级** |
| `goto_statement` / `label_statement` | 2 / 2 | 31 / 9 | 33 / 11 | 初期 `UnsupportedStmt` 降级，后续可轻量支持 `goto continue` |
| `do_statement` | 0 | 3 | 3 | 展开为顺序块或降级 |
| `repeat_statement` | 0 | 2 | 2 | 初期 `UnsupportedStmt` 或轻量后置条件循环 |

### 2.2 高频运算符统计

| 运算符 | `rime-ice` | `rime_wanxiang` | 合计 | 设计启示 |
| :--- | :---: | :---: | :---: | :--- |
| `or` | 106 | 1,299 | **1,405** | 最高频二元运算符，**必须**拆分为 CFG 短路求值分支 |
| `and` | 83 | 1,012 | **1,095** | 第二高频二元运算符，**必须**拆分为 CFG 短路求值分支 |
| `..` (字符串拼接) | 142 | 956 | 1,098 | 污点传播核心算子（任一操作数带污点则结果带污点） |
| `==` / `~=` | 78 / 19 | 1,007 / 497 | 1,085 / 516 | Nil 分支精化与 Z3 路径约束的核心比较算子 |
| `not` (一元) | 28 | 766 | 794 | 守卫条件 `if not x then return end` 的核心算子 |
| `#` (长度) | 49 | 618 | 667 | 表/字符串长度操作，对 `nil` 取 `#` 会触发运行时崩溃 |

---

## 3. Rime 插件结构与高级特性统计

### 3.1 模块导出形态分布（共 57 文件）

| 导出形态 | `rime-ice` | `rime_wanxiang` | 合计 | 占比 |
| :--- | :---: | :---: | :---: | :---: |
| `return M`（表变量模块） | 18 | 18 | 36 | 63.2% |
| `return func_name`（直接返回函数） | 8 | 4 | 12 | 21.1% |
| `return { ... }`（字面量表） | 1 | 5 | 6 | 10.5% |
| 无 `return` / 其他 | 2 | 1 | 3 | 5.2% |

> **对 Lifecycle Harness 的要求**：必须同时识别 **表模块**（`M.init`/`M.func`/`M.fini`）、**字面量表** 与 **裸函数返回**（将返回函数直接视为热路径 `func` 入口），否则会漏分析约 31.6% 的真实插件。

### 3.2 闭包、状态与模块依赖

| 特性 | `rime-ice` | `rime_wanxiang` | 合计 | 对分析器的意义 |
| :--- | :---: | :---: | :---: | :--- |
| 文件顶层 `local`（含此特征文件数） | 33 (20/29) | 315 (28/28) | 348 (48/57) | 84% 文件使用模块级 upvalue 存状态/缓存，需建模为模块级共享变量 |
| `env.*` 字段访问 | 277 | 1,400 | 1,677 | Lifecycle Harness 共享抽象 `env` 对象的核心收益面 |
| 匿名函数 `function_definition` | 22 | 124 | 146 | 需作为一等函数对象进入 IR 与 Points-to |
| `connect(...)`（其中传匿名函数） | 2 (2) | 18 (15) | 20 (17) | 85% 事件回调为匿名闭包，需接入 `synthetic_main` 循环 |
| `require(...)`（静态 / 动态） | 4 / 0 | 25 / 0 | **29 / 0** | **100% 为静态字面量路径**，跨文件静态解析可实现满覆盖 |
| `pcall` / `xpcall` | 9 | 49 | 58 | 建议轻量建模为直接调用目标函数，防止调用图断链 |
| `setmetatable` | 5 | 5 | 10 | 按需支持 `{ __index = Proto }` 常见模式即可 |

---

## 4. 三大分析目标相关的真实 API 命中情况

### 4.1 Nil 易空 API Top 命中

| API | `rime-ice` | `rime_wanxiang` | 合计 | 备注 |
| :--- | :---: | :---: | :---: | :--- |
| `tonumber` | 22 | 168 | 190 | 标准库 |
| `*:match` | 17 | 121 | **138** | 字符串冒号方法形式（远高于 `string.match` 的 9 次） |
| `*:get_string` | 27 | 85 | 112 | `librime-lua` Config API |
| `*:find` | 24 | 52 | **76** | 字符串冒号方法形式（远高于 `string.find` 的 10 次） |
| `*:back` | 0 | 30 | 30 | `librime-lua` Segmentation API |
| `*:get_list` | 6 | 21 | 27 | `librime-lua` Config API |
| `*:get_bool` | 4 | 21 | 25 | `librime-lua` Config API |
| `*:get_selected_candidate` | 2 | 15 | 17 | `librime-lua` Context API |
| `*:get_int` | 5 | 9 | 14 | `librime-lua` Config API |
| `*:get_map` | 0 | 10 | 10 | `librime-lua` Config API |
| `io.open` | 2 | 7 | 9 | 标准库文件句柄 |

### 4.2 I/O、热路径与动态执行命中

* **流式热路径**：`yield` 共 158 次（44 + 114），`*:iter` 共 59 次（20 + 39）。
* **文件 I/O**：`io.open` 9 次、`*:read` 7 次、`*:write` 5 次、`*:close` 11 次；未出现 `os.execute` / `io.popen` / 网络模块（符合纯离线方案特征）。
* **动态执行**：`load` 3 次（1 + 2）、`loadstring` 1 次（万象计算器脚本），可用于验证动态执行保守告警与 `OFFLINE_VERIFIED` 审计门禁。

---

## 5. 前端实现注意事项

* **UTF-8 字节偏移**：Rime Lua 脚本含大量中文注释与字符，`tree-sitter` 的 `node.start_byte` / `node.end_byte` 为 UTF-8 字节索引，**严禁直接切片解码后的 Python `str`**，必须统一使用 `node.text.decode("utf-8")` 或在 `source_bytes` 上切片。

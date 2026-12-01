# RimeGuard 技术规格说明书（定稿版）

> **定位**：面向嵌入式 Lua 插件生态（以 Rime / `librime-lua` 为真实落地场景）的静态隐私、Nil 稳定性与热路径性能程序分析工具。  
> **提交目标**：2026-12-22（高可读 GitHub 仓库 + 10 分钟含问答现场汇报）。

---

## 1. 核心分析目标

1. **隐私外泄与离线验证（Privacy Taint Analysis）**
   * 追踪用户按键编码、提交文本、候选词及本地敏感文件内容，检查其是否经由跨过程/表字段别名路径流入网络接口、外部命令（`os.execute`/`io.popen`）或非白名单文件写入。
   * 为纯离线 Rime 方案输出确定性的 `OFFLINE_VERIFIED` 审计结论与 CI Exit Code 门禁。
2. **运行时 Nil 崩溃预防（Nil Abstract Interpretation）**
   * 对 Rime/Lua 易空 API 返回值（`io.open`、`string.match`、`get_selected_candidate`、`config:get_string` 等）做流敏感 + 分支敏感抽象解释。
   * 精确支持 Lua 高频惯用法：`if x ~= nil`、`if not x then return end`、`assert(x)`、`x and x.f`、`x or default`。
3. **按键热路径性能分析（Hot-Path Reachability & Streaming Check）**
   * 识别热路径回调（`translator.func` / `filter.func` / `processor.func`）沿调用图可达的阻塞 I/O 与外部命令。
   * **控制依赖守卫豁免**：若 I/O 操作控制依赖于读取持久状态（`env.*`/upvalue）且分支内更新状态的缓存判断，降级为 `Info`（合法惰性加载）。
   * **Filter 流式破坏检测**：检测 `filter.func` 中先全量遍历 `input:iter()` 缓存进表再 `yield` 的首屏卡顿反模式。

---

## 2. 关键架构亮点

### 2.1 Rime 生命周期合成入口（Lifecycle Harness）
自动为每个插件模块生成合成驱动函数 `synthetic_main()`：
```lua
M = module_top_level()
env = new_table(ENV_SITE)
if M.init then M.init(env) end
while (*) do
    if M.func then M.func(TaintedInput, Seg, env) end
    -- 触发 connect 注册的 commit_notifier / update_notifier 回调
end
if M.fini then M.fini(env) end
```
通过共享同一个抽象对象 `env`，打通 `init(env)` 初始化与 `func(..., env)` 读取之间的指向关系、Nil 状态与缓存状态。

### 2.2 轻量三地址码（TAC）与 CFG
覆盖 Lua 核心子集：赋值、运算/拼接、表分配 `new_table(site_id)`、字段读写 `x.f`/`x[*]`、函数调用（`obj:m(a)` 无重复求值脱糖）、条件跳转与多返回值。对不支持的冷门语法（如 `goto`、协程）做保守降级，保证扫描真实仓库零崩溃。

### 2.3 表字段指向分析（Points-to）与过程间 Call Graph
* 基于分配点的 Andersen 风格指向分析：变量指向集 `pt(v)`、字段指向集 `pt(o, f)`、动态键折叠 `pt(o, *)`。
* 支持 `require("mod")` 静态跨文件模块解析与常见 `setmetatable(t, { __index = Proto })`。

### 2.4 按需 Z3 SMT 路径精化（过近似策略）
* 仅对简单标量、布尔开关、Nil 比较与配置项条件建立 Z3 约束，其余复杂 Lua 表达式作为无约束自由符号变量。
* **`UNSAT`**：严格证明路径不可行，安全消除误报（`PRUNED_UNSAT`）。
* **`SAT`**：输出满足已建模约束的**候选反例（Candidate Witness）**。

---

## 3. 倒排实施计划（2026-11-29 至 2026-12-22）

| 阶段 | 日期 | 核心交付 | 优先级 |
| :--- | :--- | :--- | :--- |
| **Phase 0** | 11/29 – 11/30 | Lua 速通、仓库骨架、`tree-sitter-lua` 解析验证与 `rime-ice` 语法统计 | P0 |
| **Phase 1** | 12/01 – 12/05 | TAC IR、CFG 构建（含 `or`/`and` 脱糖）、生命周期 Harness、DOT 导出 | P0 |
| **Phase 2** | 12/06 – 12/09 | 表字段指向分析、跨文件 `require`、过程间 Call Graph | P0 |
| **Phase 3** | 12/10 – 12/13 | Nil 抽象解释、过程间污点、热路径分析 + 25~30 个合成测试用例 | P0 闭环 |
| **Phase 4** | 12/14 – 12/16 | Z3 路径精化、`rich` 彩色终端 + JSON/Markdown 报告 | P1 亮点 |
| **Phase 5** | 12/17 – 12/19 | 真实仓库评测（`rime-ice`/`rime_wanxiang`/联网插件）+ 消融实验 + 精修 Repo 文档 | P0/P1 |
| **Phase 6** | 12/20 – 12/21 | 7 分钟 PPT + 离线 Demo 彩排与录屏备胎 + Q&A 演练 + 缓冲 | 收官 |

---

## 4. Soundness / Completeness 权衡边界

1. 动态执行（`load` / `loadstring` / `dofile(var)`）不做运行时求值，直接触发保守高危告警。
2. 动态键访问 `t[k]` 统一折叠至通配字段 `t[*]`，以精度换取收敛与安全性。
3. 数据流分析在有限格上保证终止；Z3 路径精化采用有界循环展开（$k=2$）且仅用于误报削减，不破坏基础分析的覆盖性。

# RimeGuard 审计报告样例 — `benchmarks/networked_plugins`

从仓库根目录运行以下命令，生成对应的英文报告。下文用中文解释主要字段。扫描耗时和求解器给出的示例值可能随环境变化。

```bash
uv run rimeguard scan benchmarks/networked_plugins --smt --show-info --format markdown --out report.md
```

建议先看隐私状态，再按规则 ID 和行号回到源码。例如，`PRIV_NETWORK_IMPORT` 表示导入网络模块，`PRIV_NETWORK_EXFIL` 表示分析器还追踪到了敏感数据流。两者都需要复核，不能据此判断发生了实际传输。

## 扫描摘要

| 指标 | 结果 |
| :--- | :--- |
| **隐私离线门禁** | `OFFLINE_VIOLATION` |
| **模块数 / 函数数** | 18 / 63 |
| **PRIV / NIL / PERF 告警数** | 11 / 4 / 13 |
| **Z3 SMT 路径精化** | 已开启（裁剪不可达 UNSAT：5，SAT 候选反例：28） |
| **扫描耗时** | 57.2 ms |

## 架构与跨文件依赖概览

```mermaid
flowchart LR
    M0["cross_file_exfil"]
    M1["net_helper"]
    M0 --> M1
```

## 诊断明细（共 28 条）

| 严重级别 | 规则 ID | 位置 | SMT 状态 | 说明 |
| :--- | :--- | :--- | :---: | :--- |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `cloud_pinyin_translator.lua:20` | `VERIFIED_SAT_MODEL` | 污点数据 `[INPUT]` 流入网络汇聚点 `socket.http.request` |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `net_helper.lua:11` | `VERIFIED_SAT_MODEL` | 污点数据 `[INPUT]` 跨文件流入网络汇聚点 `socket.http.request`（候选反例：`payload=true`） |
| **CRITICAL** | `PRIV_DYNAMIC_EXEC` | `obfuscated_loader.lua:10` | `VERIFIED_SAT_MODEL` | 动态代码执行 `loadstring` 接收到污点输入 `[INPUT]`（保守告警；候选反例：`input=false`） |
| **CRITICAL** | `PRIV_EXEC` | `shell_dict_lookup.lua:10` | `VERIFIED_SAT_MODEL` | 外部命令执行 `io.popen` 接收到污点数据 `[INPUT]`（候选反例：`input=false`） |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `telemetry_commit_logger.lua:20` | `VERIFIED_SAT_MODEL` | 污点数据 `[COMMIT]` 流入网络汇聚点 `socket.http.request` |
| **HIGH** | `PERF_FILTER_BUFFERING` | `eager_filter_lag.lua:14` | `VERIFIED_SAT_MODEL` | 过滤器在调用 `yield` 前遍历完整主候选流并全量缓冲候选词 |
| **HIGH** | `PERF_HOTPATH_IO` | `input_log.lua:3` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open` |
| **HIGH** | `PERF_HOTPATH_IO` | `mode_guard.lua:10` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open` |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:10` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.popen` |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:12` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `file:read`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:18` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:19` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `file:read`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `status_log.lua:3` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open` |
| **HIGH** | `PERF_HOTPATH_IO` | `telemetry_commit_logger.lua:21` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open` |
| **HIGH** | `PERF_HOTPATH_IO` | `unchecked_reader.lua:3` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open` |
| **HIGH** | `PERF_HOTPATH_IO` | `unchecked_reader.lua:4` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `file:read` |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `cloud_pinyin_translator.lua:6` | `VERIFIED_SAT_MODEL` | 插件导入网络模块 `socket.http`（命中网络导入规则） |
| **HIGH** | `PRIV_FILE_WRITE` | `input_log.lua:5` | `VERIFIED_SAT_MODEL` | 污点数据 `[INPUT]` 经由 `:write()` 写入非白名单文件 `history.txt` |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `net_helper.lua:2` | `VERIFIED_SAT_MODEL` | 插件导入网络模块 `socket.http`（命中网络导入规则） |
| **HIGH** | `PRIV_DYNAMIC_EXEC` | `obfuscated_loader.lua:5` | `VERIFIED_SAT_MODEL` | 插件导入动态执行模块 `ffi` |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `telemetry_commit_logger.lua:8` | `VERIFIED_SAT_MODEL` | 插件导入网络模块 `socket.http`（命中网络导入规则） |
| **HIGH** | `PRIV_FILE_WRITE` | `telemetry_commit_logger.lua:23` | `VERIFIED_SAT_MODEL` | 污点数据 `[COMMIT]` 经由 `:write()` 写入非白名单文件 `/tmp/keylog.txt` |
| **MEDIUM** | `NIL_DEREF` | `eager_filter_lag.lua:11` | `VERIFIED_SAT_MODEL` | 表 `selected` 在未判空的情况下读取 `.text` 字段，存在潜在 Nil 解引用风险（来源：`*:get_selected_candidate()`） |
| **MEDIUM** | `NIL_DEREF` | `selection_guard.lua:9` | `VERIFIED_SAT_MODEL` | 表 `current` 在未判空的情况下读取 `.text` 字段，存在潜在 Nil 解引用风险（来源：`*:get_selected_candidate()`） |
| **MEDIUM** | `NIL_CALL` | `shell_dict_lookup.lua:19` | `VERIFIED_SAT_MODEL` | 方法 `:read` 的接收者 `f` 未判空，存在潜在 Nil 解引用风险（来源：`io.open()`） |
| **MEDIUM** | `NIL_CALL` | `unchecked_reader.lua:4` | `VERIFIED_SAT_MODEL` | 方法 `:read` 的接收者 `file` 未判空，存在潜在 Nil 解引用风险（来源：`io.open()`） |
| **LOW** | `PERF_FILTER_BOUNDED_BUFFER` | `bounded_prefix_filter.lua:4` | `VERIFIED_SAT_MODEL` | 过滤器在调用 `yield` 前缓冲候选流（受提前 `break` 限制为有界缓冲） |
| **INFO** | `PERF_LAZY_LOAD_EXEMPT` | `lazy_dict_cache.lua:22` | `VERIFIED_SAT_MODEL` | 热路径上的阻塞操作 `io.open` 受持久惰性加载缓存 `env.dict_loaded` 守卫保护（已豁免） |

## 已裁剪的不可达路径误报（`PRUNED_UNSAT`：5 条）

- ~~`PRIV_EXEC` 位于 `guarded_dead_branch.lua:24`~~ — Z3 证明路径不可达（`UNSAT`：外部命令执行 `os.execute` 接收污点数据 `[INPUT]`）
- ~~`NIL_OP` 位于 `guarded_dead_branch.lua:15`~~ — Z3 证明路径不可达（`UNSAT`：对一元长度运算符 `#` 的操作数 `x` 未判空解引用，来源：`nil` 字面量）
- ~~`PERF_HOTPATH_IO` 位于 `guarded_dead_branch.lua:24`~~ — Z3 证明路径不可达（`UNSAT`：热路径可达阻塞操作 `os.execute`）
- ~~`PERF_HOTPATH_IO` 位于 `guarded_dead_branch.lua:31`~~ — Z3 证明路径不可达（`UNSAT`：热路径可达阻塞操作 `io.open`）
- ~~`PERF_HOTPATH_IO` 位于 `mode_guard.lua:6`~~ — 早退已排除 disabled 模式。

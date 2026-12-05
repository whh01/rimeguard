# RimeGuard 审计报告样例 — `benchmarks/networked_plugins`

> 本样例展示 `uv run rimeguard scan benchmarks/networked_plugins --smt --show-info --format markdown` 输出的完整审计报告结构（中文释义版；CLI 原始导出中的规则 ID、门禁状态与 SMT 标签均保持原样）。

## 扫描摘要

| 指标 | 结果 |
| :--- | :--- |
| **隐私离线门禁** | `OFFLINE_VIOLATION` |
| **模块数 / 函数数** | 10 / 35 |
| **PRIV / NIL / PERF 告警数** | 10 / 2 / 7 |
| **Z3 SMT 路径精化** | 已开启（裁剪不可达 UNSAT：4，SAT 候选反例：19） |
| **扫描耗时** | 83.8 ms |

## 架构与跨文件依赖概览

```mermaid
flowchart LR
    M0["cross_file_exfil"]
    M1["net_helper"]
    M0 --> M1
```

## 诊断明细（共 19 条）

| 严重级别 | 规则 ID | 位置 | SMT 状态 | 说明 |
| :--- | :--- | :--- | :---: | :--- |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `cloud_pinyin_translator.lua:20` | `VERIFIED_SAT_MODEL` | 污点数据 `[INPUT]` 流入网络汇聚点 `socket.http.request`（候选反例：`input=false`） |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `net_helper.lua:11` | `VERIFIED_SAT_MODEL` | 污点数据 `[INPUT]` 跨文件流入网络汇聚点 `socket.http.request`（候选反例：`payload=true`） |
| **CRITICAL** | `PRIV_DYNAMIC_EXEC` | `obfuscated_loader.lua:10` | `VERIFIED_SAT_MODEL` | 动态代码执行 `loadstring` 接收到污点输入 `[INPUT]`（保守高危告警；候选反例：`input=false`） |
| **CRITICAL** | `PRIV_EXEC` | `shell_dict_lookup.lua:10` | `VERIFIED_SAT_MODEL` | 外部命令执行 `io.popen` 接收到污点数据 `[INPUT]`（候选反例：`input=false`） |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `telemetry_commit_logger.lua:20` | `VERIFIED_SAT_MODEL` | 污点数据 `[COMMIT]` 流入网络汇聚点 `socket.http.request` |
| **HIGH** | `PERF_FILTER_BUFFERING` | `eager_filter_lag.lua:14` | `VERIFIED_SAT_MODEL` | 过滤器在调用 `yield` 前遍历完整主候选流并全量缓冲候选词 |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:10` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.popen`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:12` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `file:read`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:18` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:19` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `file:read`（候选反例：`input=false`） |
| **HIGH** | `PERF_HOTPATH_IO` | `telemetry_commit_logger.lua:21` | `VERIFIED_SAT_MODEL` | 按键热路径可达未受保护的阻塞操作 `io.open` |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `cloud_pinyin_translator.lua:6` | `VERIFIED_SAT_MODEL` | 插件导入网络模块 `socket.http`（违反离线保证） |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `net_helper.lua:2` | `VERIFIED_SAT_MODEL` | 插件导入网络模块 `socket.http`（违反离线保证） |
| **HIGH** | `PRIV_DYNAMIC_EXEC` | `obfuscated_loader.lua:5` | `VERIFIED_SAT_MODEL` | 插件导入原生 FFI 模块 `ffi`（绕过静态分析沙箱） |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `telemetry_commit_logger.lua:8` | `VERIFIED_SAT_MODEL` | 插件导入网络模块 `socket.http`（违反离线保证） |
| **HIGH** | `PRIV_FILE_WRITE` | `telemetry_commit_logger.lua:23` | `VERIFIED_SAT_MODEL` | 污点数据 `[COMMIT]` 经由 `:write()` 写入非白名单文件 `/tmp/keylog.txt` |
| **MEDIUM** | `NIL_DEREF` | `eager_filter_lag.lua:11` | `VERIFIED_SAT_MODEL` | 表 `selected` 在未判空的情况下读取 `.text` 字段，存在潜在 Nil 解引用风险（来源：`*:get_selected_candidate()`） |
| **MEDIUM** | `NIL_CALL` | `shell_dict_lookup.lua:19` | `VERIFIED_SAT_MODEL` | 方法 `:read` 的接收者 `f` 未判空，存在潜在 Nil 解引用风险（来源：`io.open()`；候选反例：`input=false`） |
| **INFO** | `PERF_LAZY_LOAD_EXEMPT` | `lazy_dict_cache.lua:22` | `VERIFIED_SAT_MODEL` | 热路径上的阻塞操作 `io.open` 受持久惰性加载缓存 `env.dict_loaded` 守卫保护（已豁免） |

## 已裁剪的不可达路径误报（`PRUNED_UNSAT`：4 条）

- ~~`PRIV_EXEC` 位于 `guarded_dead_branch.lua:24`~~ — Z3 证明路径不可达（`UNSAT`：外部命令执行 `os.execute` 接收污点数据 `[INPUT]`）
- ~~`NIL_OP` 位于 `guarded_dead_branch.lua:15`~~ — Z3 证明路径不可达（`UNSAT`：对一元长度运算符 `#` 的操作数 `x` 未判空解引用，来源：`nil` 字面量）
- ~~`PERF_HOTPATH_IO` 位于 `guarded_dead_branch.lua:24`~~ — Z3 证明路径不可达（`UNSAT`：热路径可达阻塞操作 `os.execute`）
- ~~`PERF_HOTPATH_IO` 位于 `guarded_dead_branch.lua:31`~~ — Z3 证明路径不可达（`UNSAT`：热路径可达阻塞操作 `io.open`）

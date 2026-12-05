# RimeGuard Audit Report — `benchmarks/networked_plugins`

## Summary

| Metric | Value |
| :--- | :--- |
| **Privacy Gate** | `OFFLINE_VIOLATION` |
| **Modules / Functions** | 10 / 35 |
| **PRIV / NIL / PERF** | 10 / 2 / 7 |
| **Z3 SMT Refinement** | Enabled (Pruned UNSAT: 4, SAT Witnesses: 19) |
| **Elapsed Time** | 83.8 ms |

## Architecture & Dependency Overview

```mermaid
flowchart LR
    M0["cross_file_exfil"]
    M1["net_helper"]
    M0 --> M1
```

## Diagnostics (19)

| Severity | Rule | Location | SMT | Message |
| :--- | :--- | :--- | :---: | :--- |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `cloud_pinyin_translator.lua:20` | `VERIFIED_SAT_MODEL` | Tainted data [INPUT] flows into network sink `socket.http.request` (Candidate witness: `input=false`) |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `net_helper.lua:11` | `VERIFIED_SAT_MODEL` | Tainted data [INPUT] flows into network sink `socket.http.request` (Candidate witness: `payload=true`) |
| **CRITICAL** | `PRIV_DYNAMIC_EXEC` | `obfuscated_loader.lua:10` | `VERIFIED_SAT_MODEL` | Dynamic code execution `loadstring` with tainted input [INPUT] (conservative alert) (Candidate witness: `input=false`) |
| **CRITICAL** | `PRIV_EXEC` | `shell_dict_lookup.lua:10` | `VERIFIED_SAT_MODEL` | External command execution `io.popen` with tainted data [INPUT] (Candidate witness: `input=false`) |
| **CRITICAL** | `PRIV_NETWORK_EXFIL` | `telemetry_commit_logger.lua:20` | `VERIFIED_SAT_MODEL` | Tainted data [COMMIT] flows into network sink `socket.http.request` |
| **HIGH** | `PERF_FILTER_BUFFERING` | `eager_filter_lag.lua:14` | `VERIFIED_SAT_MODEL` | Filter buffers candidates while consuming the full input stream before calling `yield` |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:10` | `VERIFIED_SAT_MODEL` | Unchecked blocking operation `io.popen` reachable from keystroke hot path (Candidate witness: `input=false`) |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:12` | `VERIFIED_SAT_MODEL` | Unchecked blocking operation `file:read` reachable from keystroke hot path (Candidate witness: `input=false`) |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:18` | `VERIFIED_SAT_MODEL` | Unchecked blocking operation `io.open` reachable from keystroke hot path (Candidate witness: `input=false`) |
| **HIGH** | `PERF_HOTPATH_IO` | `shell_dict_lookup.lua:19` | `VERIFIED_SAT_MODEL` | Unchecked blocking operation `file:read` reachable from keystroke hot path (Candidate witness: `input=false`) |
| **HIGH** | `PERF_HOTPATH_IO` | `telemetry_commit_logger.lua:21` | `VERIFIED_SAT_MODEL` | Unchecked blocking operation `io.open` reachable from keystroke hot path |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `cloud_pinyin_translator.lua:6` | `VERIFIED_SAT_MODEL` | Plugin imports network module `socket.http` (violates offline guarantee) |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `net_helper.lua:2` | `VERIFIED_SAT_MODEL` | Plugin imports network module `socket.http` (violates offline guarantee) |
| **HIGH** | `PRIV_DYNAMIC_EXEC` | `obfuscated_loader.lua:5` | `VERIFIED_SAT_MODEL` | Plugin imports native FFI module `ffi` (bypasses static sandbox) |
| **HIGH** | `PRIV_NETWORK_IMPORT` | `telemetry_commit_logger.lua:8` | `VERIFIED_SAT_MODEL` | Plugin imports network module `socket.http` (violates offline guarantee) |
| **HIGH** | `PRIV_FILE_WRITE` | `telemetry_commit_logger.lua:23` | `VERIFIED_SAT_MODEL` | Tainted data [COMMIT] written to non-whitelisted file `/tmp/keylog.txt` via `:write()` |
| **MEDIUM** | `NIL_DEREF` | `eager_filter_lag.lua:11` | `VERIFIED_SAT_MODEL` | Potential nil dereference on table `selected` when reading `.text` without nil guard (origin: *:get_selected_candidate()) |
| **MEDIUM** | `NIL_CALL` | `shell_dict_lookup.lua:19` | `VERIFIED_SAT_MODEL` | Potential nil dereference on receiver `f` of method `:read` without nil guard (origin: io.open()) (Candidate witness: `input=false`) |
| **INFO** | `PERF_LAZY_LOAD_EXEMPT` | `lazy_dict_cache.lua:22` | `VERIFIED_SAT_MODEL` | Blocking op `io.open` on hot path is guarded by lazy-load cache `env.dict_loaded` (exempted) |

## Pruned Infeasible Paths (`PRUNED_UNSAT`: 4)

- ~~`PRIV_EXEC` at `guarded_dead_branch.lua:24`~~ — proven UNSAT by Z3 (External command execution `os.execute` with tainted data [INPUT])
- ~~`NIL_OP` at `guarded_dead_branch.lua:15`~~ — proven UNSAT by Z3 (Potential nil dereference on unary `#` operand `x` without nil guard (origin: nil literal))
- ~~`PERF_HOTPATH_IO` at `guarded_dead_branch.lua:24`~~ — proven UNSAT by Z3 (Unchecked blocking operation `os.execute` reachable from keystroke hot path)
- ~~`PERF_HOTPATH_IO` at `guarded_dead_branch.lua:31`~~ — proven UNSAT by Z3 (Unchecked blocking operation `io.open` reachable from keystroke hot path)

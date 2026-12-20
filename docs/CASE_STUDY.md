# 如何复核一次按键路径上的文件读取

审计一款插件时，先区分三个问题。输入会流向哪里？打开文件失败后，代码还会继续读取吗？如果按键触发同步读取，用户会感受到延迟吗？

下面用两个可公开复现的合成插件演示复核方法。所有路径和行号都来自[仓库样例](../benchmarks/networked_plugins)。从仓库根目录运行以下命令，无需启动 Rime。

## 1. 从入口追踪调用

```bash
uv run rimeguard scan benchmarks/networked_plugins/unchecked_reader.lua --smt --verbose
uv run rimeguard cg benchmarks/networked_plugins/unchecked_reader.lua --out reader.dot
```

查看 [unchecked_reader.lua](../benchmarks/networked_plugins/unchecked_reader.lua)。模块导出的函数调用辅助函数 `read_scheme()`。沿调用链可以确认三处诊断的依据。

| 位置 | 规则 | 复核 |
| --- | --- | --- |
| 第 3 行 | `PERF_HOTPATH_IO` | 按键入口可以到达同步文件打开操作。 |
| 第 4 行 | `PERF_HOTPATH_IO` | 打开成功后同步读取整个文件。 |
| 第 4 行 | `NIL_CALL` | 打开失败时句柄可能为 nil。第 5 行的检查只能保护关闭操作。 |

文件名为常量，样例没有把输入写到外部。隐私状态是 `OFFLINE_VERIFIED`。添加 `--fail-on-violation` 后，两个 HIGH 性能告警仍会触发退出码 1。静态可达性不能量化延迟，实际影响需要在目标设备分别测量冷启动和缓存命中时的按键耗时。

## 2. 用对照样例验证修复思路

```bash
uv run rimeguard scan benchmarks/networked_plugins/guarded_reader.lua --smt --fail-on-violation
```

[guarded_reader.lua](../benchmarks/networked_plugins/guarded_reader.lua) 把读取移到初始化阶段，打开失败时立即返回，按键时使用保存的值或默认值。这个对照样例没有告警，退出码为 0。若插件需要即时刷新配置，还需设计失效策略，避免长期使用旧数据。

## 3. 记录复核依据

提交问题时附上规则 ID、触发位置、最短调用链和能改变结论的保护条件。对有争议的告警，增加只改变一个条件的反例，并分别运行开启和关闭 SMT 的扫描。SAT 只表示已编码的条件可以同时满足。外部调用是否成功、缓存是否命中仍需另行验证。分享前按[安全指南](../SECURITY.md)移除敏感信息。

# 自定义扫描规则

使用 `rimeguard scan lua/ --rules policy.yaml` 在[内置规则](../rules/rime_default.yaml)上叠加配置。下面的例子保留默认隐私检查，增加一个可能返回 nil 的接口和一个输入来源。

```yaml
version: 1
nil_nullable_apis: [lookup_candidate]
taint:
  sources:
    INPUT: ["method:get_buffer"]
  sinks:
    exec:
      severity: CRITICAL
      always_alert: true
```

- 空文件、空根映射、重复键、未知键、类型错误或不支持的版本会终止扫描并返回 2。配置错误写入标准错误流，不产生新的扫描报告。
- 检测列表按并集合并，不能用空列表清除。来源选择器支持 `param:`、`field:`、`method:`、`call:` 和 `callback:`。生命周期模型固定使用 init、fini 和 connect。
- 例外列表 `taint.sanitizers.functions` 与 `taint.sinks.file_write.whitelist_paths` 整体替换，允许空列表。路径按子串匹配。文件方法使用 `file:write` 或 `io.open:write` 形式，仅匹配分析到的文件句柄。
- `severity` 支持 CRITICAL、HIGH、MEDIUM、LOW、INFO。网络和动态执行可以另设 `tainted_severity`。只覆盖 severity 时两者同步改变。exec 和 dynamic_exec 的 `always_alert: false` 仅报告带污点参数的调用，导入仍单独检查。
- 自定义规则可能降低门禁强度。仅使用可信配置，检查 JSON 中的 `summary.custom_rules`，不要将不同配置下的结果直接比较。隐私状态只阻断 HIGH 或 CRITICAL 级隐私告警，CI 退出码还考虑其他类别。

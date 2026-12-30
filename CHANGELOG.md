# 更新日志（Changelog）

本文档记录 **RimeGuard** 的所有重要变更。

## [Unreleased]

- Nil 分析跟踪数字串的最小长度、动态模式的捕获位置及同步闭包入口的字段守卫。对标准库扩展按成员判断。进一步检查循环边界、数字串来源、配置项类型与生命周期字段。
- 对两份固定快照[逐项复核 79 个预测](docs/PREDICTION_REVIEW.md)，保留 21 个风险点，消除 58 个误报。默认和开启 SMT 时，202 个标注点上均无漏报或误报。包含一项依赖早期公历时钟的风险，详见[评测边界](docs/EVALUATION.md)。
- 隐私分析跟踪嵌套网络请求表、表型 `__index`、序列拼接与解包、多返回值捕获及字节转换。修正 `pcall` / `xpcall` 中转换结果和成功标志错位的问题。
- Nil 分析识别保存和取反的空值判断，补齐位运算检查。多重赋值保留同一条语句中被重新绑定的原表和索引，局部变量的 Lua 5.4 属性不占用返回值位置。
- SMT 考虑全局变量读写可能触发的元方法，保留过去可能错误裁剪的告警。
- 外部字段路径超出预算、遇到无法建模的 `<close>` 时标记扫描不完整。详见[分析边界](docs/SPEC.md)。

## [0.2.0] - 2026-12-21

- 修复动态 `find` 的第二个返回值和跨文件包装的 `io.open` 句柄漏报。改进关联初始化、短路守卫、组字区非空检查及字符串转换。保留通用循环出口，复核旧基线时请留意循环后的新增告警。
- 统一保护图、扫描报告和基线的输出路径，逐文件原子替换。基线 v2 保存扫描上下文，读取旧基线及策略变化时提示复核。
- [评测](docs/EVALUATION.md)扩展到六个真实仓库，记录 123 个抽查点及已知误报与漏报。
- 新增 SARIF 2.1.0 导出，包含相对位置、稳定指纹、告警级别和不完整扫描原因。
- 支持 `rimeguard.toml`、`pyproject.toml`、显式配置和路径排除。导入已排除的本地依赖会触发不完整扫描。
- 支持保存和比较告警基线。`--fail-on-new` 仅阻断新增 HIGH 或 CRITICAL 告警，保留现有隐私状态和全量门禁。详见[项目指南](docs/PROJECTS.md)。

### 测试与持续集成

- 增加 CLI、报告导出和 Lua 字符串转义回归测试，使用 Hypothesis 生成 Lua 表达式、控制流、污点传播和残缺输入样例。
- 在 Linux Python 3.11 上分别检查语句覆盖率和分支覆盖率，最低要求为 94% 和 88%。
- 建立两组离线[性能基线](docs/PERFORMANCE.md)，按耗时和峰值内存检查严重退化。
- 外部 GitHub Actions 固定到完整提交 SHA。CI 校验 uv、构建依赖及 wheel 运行依赖，关闭检出后的凭据保留。Dependabot 改为每周检查。

### 报告与发布流程

- JSON、Markdown 和终端报告缩短绝对扫描目标，保留根目录内的相对诊断位置。写出成功提示仅显示文件名。
- JSON 新增工具版本、格式版本和合并规则的 SHA-256 摘要。随包提供 [v1 Schema](src/rimeguard/report/scan-v1.schema.json)。
- 新增 Git 历史敏感信息检查，忽略常见本地报告文件，将安全报告渠道切至 GitHub Private Vulnerability Reporting 并补充 Issue 模板导航配置。
- 发布前执行完整跨平台 CI 和离线演示，校验下载产物，拒绝覆盖已有发布。手动运行仅验收。

## [0.1.2] - 2026-12-20

- CLI 新增 `--version` / `-V` 选项，严格校验 `--format`（无效格式返回退出码 `2`），并清理帮助文案中的内部阶段标注。
- JSON、Markdown 与终端报告统一按扫描根目录输出相对 POSIX 路径，在避免泄露本机绝对路径的同时保留多子目录区分。
- 对齐[报告样例](docs/SAMPLE_REPORT.md)的严重级别排序与反例字段，同步 `AGENTS.md`，在双语 README 中改用实时 CI 徽章并补充直接从 Git 安装的命令，在[使用演示](docs/DEMO.md)中补充 Linux 与 Windows 路径示例。
- CI 矩阵扩展至 Linux / macOS / Windows 与 Python 3.11–3.13，新增 `v*` 标签自动构建与 Release 发布工作流，精简 `sdist` 打包范围，并补齐 `CODE_OF_CONDUCT.md`、PR 模板与 Dependabot 配置。

## [0.1.1] - 2026-12-20

- 修复空规则和局部配置可能导致的错误通过。无效配置返回 2，检测列表改为追加，例外列表替换。迁移前请核对[规则说明](docs/RULES.md)。
- 支持深层表达式与静态跳转。调用图未收敛时返回 2，保留已有 DOT。可显式声明缺失的可选模块。
- SMT 复用路径前缀和增量求解，Nil 分析识别标准时间库的数字字段。
- 扩充基准、真实快照抽查和三轮评测。新增双语入门、贡献与安全报告指南，CI 验证 Linux 和 macOS 上 Python 3.11、3.12 的 wheel 安装。

## [0.1.0] - 2026-12-06

首次发布。支持扫描单个 Lua 文件或插件目录，检查隐私数据流、可能的 nil 访问和按键路径上的阻塞操作。

- 使用 `rimeguard scan` 查看终端报告，或导出 JSON 和 Markdown。可选的 `--smt` 会检查告警路径上的条件。
- 使用 `--fail-on-violation` 在 CI 中区分检查通过、阻断级告警和扫描不完整。
- 使用 `inspect` 检查语法，使用 `cfg` 和 `cg` 导出控制流图和调用图。
- 提供默认 YAML 规则、插件样例、离线演示和评测脚本。

[Unreleased]: https://github.com/whh01/rimeguard/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/whh01/rimeguard/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/whh01/rimeguard/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/whh01/rimeguard/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/whh01/rimeguard/releases/tag/v0.1.0

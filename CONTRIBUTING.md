# 参与 RimeGuard 开发

欢迎用中文或英文反馈。提交误报或漏报时，请提供最小 Lua 样例、预期结果、实际规则 ID 与位置、扫描参数、Python 和 RimeGuard 版本。分享前替换真实输入、词库、绝对路径和令牌。涉及漏洞时请先阅读[安全报告指南](SECURITY.md)。

## 本地开发

使用 Python 3.11 和 uv，在仓库根目录运行以下命令。

```bash
uv sync --locked --extra dev
uv run pytest
uv run ruff check src tests scripts
```

可以使用 `bash scripts/demo.sh` 在本地复现一次完整扫描。发布包相关改动还应使用 `uv build`，并在仓库外用干净虚拟环境安装新 wheel，检查默认规则能否加载。

## 提交变更

1. 在独立分支上复现问题。优先添加最小回归测试，并提供一个应触发和一个不应触发的样例。
2. 保留源码位置。无法可靠分析的控制流应显式标记降级。修改 SMT 时确保未知结果保留告警。
3. 更新受影响的帮助文本和文档。修改基准时按[标注说明](docs/BENCHMARKS.md)核对文件、行、列与规则，避免将真实语料副本、个人路径或本地报告提交到仓库。
4. 向 `main` 发起 PR，说明改动动机、前后行为、验证命令和已知局限。请标明可能改变隐私状态或 CI 退出码的行为。

## English quick guide

Submit a minimal, sanitized Lua reproduction with the command, versions, rule ID, location and expected behavior. For security issues follow [SECURITY.md](SECURITY.md). Run the checks above, add positive and negative tests, and open a PR against `main`. Describe the behavior change, test results and any impact on privacy status or CI exit codes. Keep private corpora and local reports out of the patch.

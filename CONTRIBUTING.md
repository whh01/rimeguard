# 参与 RimeGuard 开发

欢迎用中文或英文反馈。提交误报或漏报时，请提供最小 Lua 样例、预期结果、实际规则 ID 与位置、扫描参数、Python 和 RimeGuard 版本。分享前替换真实输入、词库、绝对路径和令牌。涉及漏洞时请先阅读[安全报告指南](SECURITY.md)。

## 本地开发

使用 Python 3.11 和 uv，在仓库根目录运行以下命令。

```bash
uv sync --locked --extra dev --group build --no-build-isolation-package rimeguard
uv run --locked python scripts/scan_history.py
uv run --locked ruff check src tests scripts
uv run --locked coverage run -m pytest
uv run --locked python scripts/check_coverage.py
uv run --locked python scripts/benchmark.py --check --repeat 3
```

### 测试与性能

日常可用 `uv run --locked pytest`。CI 在 Ubuntu Python 3.11 上对整个 `src/rimeguard` 分别检查语句覆盖率 ≥ 94%、分支覆盖率 ≥ 88%。检查脚本读取上次测量结果并生成 `reports/coverage.json`。定位未覆盖路径可用 `uv run --locked coverage report -m`。

[属性测试](tests/test_properties.py)固定生成方式，每组最多 30 个示例。新增属性时请限制输入规模，保留能复现已修复问题的最小样例。耗时和内存的测量与更新见[性能基线](docs/PERFORMANCE.md)。

### 提交与构建安全

历史检查需要完整 Git 克隆。它扫描本地引用可达的历史对象，检查常见令牌、私钥、个人目录和敏感文件名。退出码 1 表示命中，2 表示检查未完成。日志只给出对象 ID、类型和规则名。未提交的文件不在范围内，请在提交前检查暂存区，将报告放在被忽略的 `reports/` 中。

发布流程复用完整 CI。手动运行只验证构建产物。只有新建并推送与包版本相符的 `v*` 标签才会尝试创建 Release。已有版本禁止覆盖，修订请使用新版本号。公开仓库前请在 GitHub 设置中启用 Private Vulnerability Reporting（参见[安全报告指南](SECURITY.md)）。

外部 Actions 使用完整提交 SHA，注释保留版本号。更新时请从上游版本标签核实提交，同步检查 uv 版本与校验和。Dependabot 每周检查 Actions 和 uv 依赖。

使用 `bash scripts/demo.sh` 在本地复现一次完整扫描。构建使用锁定的 build 依赖组。请在仓库外的干净虚拟环境中按 [CI](.github/workflows/ci.yml) 校验运行时依赖和 wheel。

```bash
mkdir -p build
uv export --locked --only-group build -o build/constraints.txt
uv build --require-hashes --build-constraints build/constraints.txt
```

## 提交变更

1. 在独立分支上复现问题。优先添加最小回归测试，并提供一个应触发和一个不应触发的样例。
2. 保留源码位置。无法可靠分析的控制流应显式标记降级。修改 SMT 时确保未知结果保留告警。
3. 更新受影响的帮助文本和文档。修改基准时按[标注说明](docs/BENCHMARKS.md)核对文件、行、列与规则，避免将真实语料副本、个人路径或本地报告提交到仓库。
4. 向 `main` 发起 PR，说明改动动机、前后行为、验证命令和已知局限。请标明可能改变隐私状态或 CI 退出码的行为。

## English quick guide

Submit a minimal, sanitized Lua reproduction with the command, versions, rule ID, location and expected behavior. For security issues follow [SECURITY.md](SECURITY.md). Run the checks above, add positive and negative tests, and open a PR against `main`. Describe the behavior change, test results and any impact on privacy status or CI exit codes. Keep private corpora and local reports out of the patch.

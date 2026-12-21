# 安全报告 · Security Policy

## 报告安全漏洞

请通过 GitHub 的私密漏洞报告入口提交 RimeGuard 自身的安全问题（路径保护绕过、配置或规则解析漏洞、非预期信息泄露等）：

- 打开仓库的 **Security → Report a vulnerability**，或直接访问 [新建私密漏洞报告](https://github.com/whh01/rimeguard/security/advisories/new)。

请勿在公开 Issue、PR、评论或 CI 日志中披露漏洞细节、凭据、真实输入、词库或完整扫描报告。即使扫描目标已缩短，源码片段、路径字面量、调用追踪和候选反例仍可能包含敏感信息。

## 报告内容建议

提交时请尽量附带：

- 受影响的 RimeGuard 版本（或提交号）与运行环境（操作系统、Python 版本）；
- 影响范围与触发条件；
- 脱敏后的最小复现步骤与预期行为。

本项目目前由单一维护者维护，收到报告后将尽快确认并评估修复方案。普通误报、漏报或功能建议请按[贡献指南](CONTRIBUTING.md)提交；仅涉及被扫描第三方插件的问题请私下联系对应插件维护者。

---

## English

### Reporting a Vulnerability

Please report security issues in RimeGuard itself (such as output-safety bypasses, configuration/rule parsing vulnerabilities, or unintended information disclosure) privately via GitHub Private Vulnerability Reporting:

- Go to the repository's **Security → Report a vulnerability** tab, or open a [new private security advisory](https://github.com/whh01/rimeguard/security/advisories/new).

Do not post vulnerability details, credentials, real user input, dictionaries, or full scan reports in public issues, pull requests, comments, or CI logs. Code snippets, path literals, call traces, and witnesses can still contain sensitive data even when scan targets are shortened.

### What to Include

- Affected RimeGuard version (or commit), OS, and Python version;
- Impact and trigger conditions;
- Minimal sanitized reproduction steps and expected behavior.

This project is currently maintained by a single maintainer. For routine false positives, false negatives, or feature requests, follow [CONTRIBUTING.md](CONTRIBUTING.md). For issues specific to a scanned third-party plugin, contact that plugin's maintainer privately.

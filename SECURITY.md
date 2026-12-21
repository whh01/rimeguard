# 安全报告 · Security reporting

## 私有期

仓库协作者可在 [Issues](https://github.com/whh01/rimeguard/issues/new?template=blank) 创建标题为「请求私下联系维护者」的空白请求，正文只写「请与我约定一对一联系渠道」。仓库的所有授权读者都可能看到 Issue 和通知。行为准则投诉也可以使用这一流程，无需注明事由。

等维护者与报告人确认一对一渠道后，再私下发送受影响的版本、运行环境、影响范围和脱敏后的最小复现。请勿在 Issue、PR、评论或 CI 日志中发布联系方式、漏洞细节、真实输入、词库、凭据或完整报告。即使扫描目标已缩短，源码片段、路径字面量、调用追踪和候选反例仍可能含敏感信息。

## 公开前检查

维护者应在开放访问前确认私密报告方案，核实 GitHub **Security → Report a vulnerability** 入口对报告人可用，或提供经验证的私密替代渠道。更新本页与行为准则后再邀请外部报告。普通公开 Issue 不适合提交漏洞或投诉详情。

普通误报、漏报或功能建议见[贡献指南](CONTRIBUTING.md)。仅涉及被扫描插件的问题请私下联系插件维护者。

## English

While the repository is private, collaborators can open a [blank issue](https://github.com/whh01/rimeguard/issues/new?template=blank) titled “Request private contact” with just “Please arrange a one-to-one channel with me.” All authorized readers may see the issue and notifications. The same procedure applies to conduct concerns. Omit the reason and any contact details.

Once both parties confirm a private channel, share the affected version, environment, impact and a sanitized reproduction there. Keep details, credentials, input, dictionaries and full reports out of issues, PRs, comments and CI logs. Snippets, literals, traces and witnesses can contain sensitive data.

Before opening access, maintainers should verify GitHub's **Security → Report a vulnerability** entry point or another private channel, then update this page and the conduct policy. Follow [CONTRIBUTING.md](CONTRIBUTING.md) for routine findings. Contact the plugin maintainer privately for plugin-specific problems.

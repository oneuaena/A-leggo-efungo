# A-leggo Efango 与 Grok Bot 能力对照

检查日期：2026-12-07。对照重点是劳动争议法律事务中的用户可见工作流；本表不把 Grok Bot 的通用云端运行平台和 A-leggo 的本机部署混为一谈。

## 对照表

| Grok Bot 能力 | A-leggo Efango 对应实现 | 结果与边界 |
| --- | --- | --- |
| 在聊天中交办工作 | 明确的“帮我分析 / 整理 / 起草”等请求会交给 Efango 编排；单个 `@专员` 是有授权范围的任务，多人 `@` 会启动完整协作流程 | 已接入真实 AgentTask 工作流，不再只是单模型回答 |
| 多专员并行及交接 | 事实整理后，证据分析与法规研究并行；两者完成后进入对抗审查、独立审查和 Efango 交付门禁 | 有依赖的阶段顺序执行；当前一个本机应用最多并行处理三个任务 |
| 可查看进展、停止和继续 | 聊天页显示阶段与专员状态；停止会取消进行中的模型任务；可恢复暂停任务，或通过待办补件继续 | 继续动作保留案卷记录；等待用户补件时须先提交材料 |
| 持续对话和历史 | 案件、消息、文件、专员输出保存在本机数据库；聊天上下文包含近期消息以及按当前问题检索的较早对话和全量材料相关段落 | 提供案卷级连续上下文；没有跨账户的云端个人记忆或多设备云同步 |
| 可复用工作方式 | 用户可创建、编辑、停用 `/技能` 提示词；每案有三类固定巡检，也可创建多条自定义只读检查，编辑标题、提示词与频率，立即运行并查看状态和最近结果 | 技能和例程提示都不会授予工具；自定义例程只读取限量的案卷事实与匹配证据片段，须保持应用运行 |
| 模板和协作 Bot | 可从法律场景模板创建本案 Bot；派生 Bot 默认无工具权限 | 可用范围、专员记录和运行进展在案卷内查看；目前没有公开 Marketplace |
| 计算机和文件 | 浏览器文件中转只上传用户明确选择/拖放的材料；支持首条消息同时附文件，后续文件可续跑待补任务；交付件由用户下载 | 不扫描用户电脑，也不自动控制桌面、浏览器、终端或其他应用。没有 Bot 专属云电脑 |
| 高风险操作前审批 | 终稿须经过事实/法规/对抗/独立审查门禁；不合格时要求补件；法律文书明确需要执业律师复核 | 当前没有外部发信、发布、付款或 SaaS 写入连接器，因此没有外部写操作审批流 |
| 主动跟进与触发器 | 本机定时巡检和案件待办提醒；服务重启后可恢复数据和到期检查 | 电脑或应用关闭期间不会持续执行；没有 Slack、Teams、GitHub 等外部事件触发器 |
| 团队聊天、会议和连接器 | 劳动法垂直专员通过案卷讨论室和用户聊天协作 | 没有 Slack/Teams 原生群聊、会议加入、OAuth 外部连接器或跨组织权限管理 |

## 本机中转边界

文件中转按用户选择的文件工作。服务端单文件限制为 20 MiB，一批最多 10 份、合计 40 MiB；DOCX/XLSX 解压总量限制为 64 MiB。上传的内容进入本机案卷后，模型只收到与问题相关、带文件名和原文位置的有限片段。模型服务仍会收到当前模型请求中的聊天内容、案卷摘要和相关材料文本；请按 `.env` 中配置的服务商隐私条款评估真实个人信息。

没有添加任意 shell 或未经许可的浏览器控制。若未来增加本机桌面桥，应采用用户显式选择目录、逐项最小授权、参数化命令、可预览差异、外发/覆盖/删除前确认、审计与可中止进程；不得让模型直接读取浏览器密码、Cookie 或 API token。

## 参考来源

- xAI, [Introducing Grok Bot](https://grok.com/news/introducing-grok-bot)
- xAI, [Grok Bot product overview](https://grok.com/product/bot)
- xAI, [Grok Bot 101](https://grok.com/guides/bot/grok-bot-101)
- xAI, [Grok Bot for admins](https://grok.com/guides/bot/grok-bot-for-admins)
- xAI, [Grok Bot for legal operations](https://grok.com/guides/bot/grok-bot-for-legal-ops)
- MCP, [Filesystem server](https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem)
- BrowserMCP, [Browser bridge](https://github.com/browsermcp/mcp)
- IETF, [OAuth 2.0 for Native Apps (RFC 8252)](https://datatracker.ietf.org/doc/html/rfc8252)
- IETF, [Proof Key for Code Exchange (RFC 7636)](https://datatracker.ietf.org/doc/html/rfc7636)

这些来源用于产品能力比较和安全架构参考，没有直接复制外部项目代码。A-leggo 的目标是把 Grok Bot 的交办、专家协作、流程复用和主动跟进体验落在劳动争议案卷工作流中。相似度只适用于这个垂直场景的核心聊天和任务体验；不能把它说成与 Grok Bot 全产品整体达到 95% 等同，因为本项目没有专属云电脑、外部应用连接器、跨设备云记忆、会议加入、团队权限或 24/7 云执行。

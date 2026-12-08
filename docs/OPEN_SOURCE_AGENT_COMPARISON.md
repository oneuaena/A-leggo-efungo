# 开源 Agent 项目核验与差距

核验日期：2026-12-08。参考能力来自仓库公开资料及表中链接的源码路径；未对所有项目完整安装或进行安全评测。许可证以对应仓库 LICENSE 与项目明确的例外条款为准。A-leggo 将这些项目作为架构参考，当前实现独立编写，未将其代码作为依赖或复制实现文件。

## 项目与许可证

| 项目 | 仓库许可证与边界 | README 公开描述的能力 |
| --- | --- | --- |
| [OpenMausBot](https://github.com/milind-soni/OpenMausBot) | 根目录 Apache-2.0；`enterprise/` 使用单独许可证，企业功能生产使用、再分发和托管有额外限制。Apache 许可证也不授予商标权。 | 本机 Claude/Codex CLI、Grok Build；每 Bot 电脑；云端 Linux 桌面、本地 VM 或获准控制本机；Composio 应用、MCP、群聊、Bot 部门、定时和 webhook 触发。 |
| [nightly-labs/openbot](https://github.com/nightly-labs/openbot) | 根目录为 PolyForm Noncommercial 1.0.0。许可覆盖条款规定的非商业用途；商业用途需向权利人取得许可。它不是可自由商用的 Apache/MIT 许可。 | 本机优先桌面、多个本机/CLI Agent、各自工作区、排队与暂停恢复、Agent 间消息/文件、嵌入浏览器、可选电脑控制、桌面/iPhone/Web 入口。 |
| [Rakazo](https://github.com/elie222/rakazo) | Apache-2.0；仓库中的第三方组件仍须按各自许可证处理。 | 自托管、多端客户端、每 Bot 记忆/例程/电脑、Docker/本机/云沙盒、群聊、子 Agent、语音、应用集成和 MCP。以上为 README 描述。 |
| [Codync](https://github.com/leepokai/Codync) | Apache-2.0；部分随附组件采用上游许可证，例如 CUA driver 为 MIT。 | 在用户电脑运行的 Agent host、接入现有编码 Agent、桌面/手机/终端访问、线程、Bot 间协作、审批和加密中继。README 标明 Windows 远程屏幕尚未支持。 |
| [CopilotKit/OpenBot](https://github.com/CopilotKit/OpenBot) | MIT 适用于 OpenBot 应用模板；CopilotKit Intelligence 单独许可，生产和 Kubernetes 使用有额外许可条件。README 将部分客户端入口标为 early access。 | 自托管工作区、模型与 AG-UI Agent、MCP、权限/审批/审计、本机 Docker 与 Kubernetes 部署、Web/移动/聊天接入。 |
| [OnlyTerp/opengrok](https://github.com/OnlyTerp/opengrok) | MIT。 | 依赖已安装的官方 Grok Bot 的配置 sidecar；它不模拟或托管 Grok Bot，不提供电脑控制或独立 Agent。 |

参考许可证原文：

- [OpenMausBot 根许可证](https://github.com/milind-soni/OpenMausBot/blob/main/LICENSE)、[企业目录许可证](https://github.com/milind-soni/OpenMausBot/blob/main/enterprise/LICENSE)、[许可说明](https://github.com/milind-soni/OpenMausBot/blob/main/LICENSING.md)
- [nightly-labs/openbot LICENSE](https://github.com/nightly-labs/openbot/blob/main/LICENSE)、[PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0)
- [Rakazo LICENSE](https://github.com/elie222/rakazo/blob/main/LICENSE)
- [Codync LICENSE](https://github.com/leepokai/Codync/blob/main/LICENSE)
- [CopilotKit/OpenBot LICENSE](https://github.com/CopilotKit/OpenBot/blob/main/LICENSE)、[README 的 Intelligence 许可说明](https://github.com/CopilotKit/OpenBot#licensing)
- [OnlyTerp/opengrok LICENSE](https://github.com/OnlyTerp/opengrok/blob/main/LICENSE)

## A-leggo Efango 当前能力与参考能力对照

下表记录本项目真实代码路径、功能边界和可重复的验证入口。参考项目描述以对应仓库公开资料为准；它们并非 A-leggo 的运行依赖。

| 能力 | A-leggo 实现 | 当前完成状态与主要差距 | 验证入口 |
| --- | --- | --- | --- |
| Bot 创建与层级 | `backend/app/routers/bot_features.py`、`backend/app/tools/registry.py` | 已支持法律案卷内创建受限子 Bot 和首个任务原子排队；限制两层与每案 5 个增补 Bot。无 CLI Agent 接入、公开 Bot 市集或跨案 Bot 账户。 | 后端动态 Bot/权限回归测试。 |
| 团队模板导入 | `backend/app/services/team_packs.py`、`backend/app/routers/team_packs.py`、`backend/data/team_packs/` | 参照 OpenMausBot 的 `team apply` 思路，按本项目安全模型独立实现：Markdown + YAML frontmatter 定义 Bot、群聊、技能、巡检；预览后导入；模板不携带凭据、对话、记忆、审批、电脑访问或模型设置；跨领域拒绝；巡检导入后暂停。**未复制任何参考项目代码**；不支持公开模板市集、BotMRR 式在线仓库或组织级模板库。 | `backend/tests/test_team_packs.py`。 |
| 多业务领域 | `backend/app/practice_areas.py` | 可按领域和立场建档，维护主体、程序、要件及草稿。劳动争议有已核验法规库，其他领域显示 no_knowledge_base。 | `backend/tests/test_team_packs.py`。 |
| Bot 群聊 | 案卷级群组服务与 Bot 任务队列；群聊面板 | 支持全员一轮和有限显式接力，服务端校验群代数、重复成员、任务状态与预算；不做跨组织群聊或无限多轮。 | 后端群聊接力与防循环测试。 |
| 记忆与审核 | Bot 记忆候选写入案卷数据库，人工批准后仅注入同案同 Bot 后续上下文 | 保留来源任务/审核状态，按不可信参考材料处理；不作为证据或法律依据。无跨案个人记忆、云同步、语音/视频记忆。 | 后端记忆审批与隔离测试。 |
| OCR 与案卷材料 | `backend/app/routers/cases.py`、案卷文件处理服务 | 用户选择文件后进行本机 OCR 和案卷检索；保留上传限制和人工对照提示。不读取未授权的本机目录。 | 后端 OCR、文件导入限制测试。 |
| Bot 隔离电脑 | `backend/app/services/bot_computer_runtime.py`、`backend/app/routers/bot_computers.py`；`frontend/components/BotComputerWorkspace.tsx` | 每个案卷 + Bot 有独立工作区和进程边界。rootless Docker 持久容器优先；本机 bubblewrap 提供逐命令隔离回退。命令按 argv 白名单执行。rootless Docker 提供图形桌面和浏览器，截图与输入经案卷 + Bot API 中转。桌面浏览器经每 Bot 专属代理访问公网地址，私网和环回目的地址被拦截。bubblewrap 提供无网文本沙盒，挂载系统目录和当前工作区。 | `backend/tests/test_bot_computer_runtime.py`、`test_bot_computer_api.py`，包含隔离配置、读写、SSE 输出和生命周期。 |
| MCP 与 OAuth | `backend/app/services/connectors_runtime.py`、`backend/app/routers/connectors_runtime.py`、`backend/app/services/bot_computer_runtime.py`；`frontend/components/ConnectorManager.tsx` | Streamable HTTP 工具发现、案卷 + Bot 分配、调用、超时/错误隔离、人工审批、审计和 OAuth PKCE 授权、加密 token 存储/刷新/撤销已实现；stdio 每次请求内部执行 `initialize`/`initialized`，对外只支持 `tools/list` 与 `tools/call`，不支持 OAuth 或跨请求状态。bwrap 关闭网络，范围限于 `/usr`、本次临时 workspace 和单个 sealed memfd 只读配置；临时 workspace 按案卷/Bot/connector 隔离，请求结束后销毁，不挂载 Bot 持久电脑目录。stdio 参数与 OAuth 凭证加密存储。每进程 AS 768 MiB、NPROC 8（私有 user namespace 内）、NOFILE 128、FSIZE 64 MiB、CORE 0；每进程 `RLIMIT_CPU` soft 最多 30 秒、hard 为 soft + 1 秒，另有最多 60 秒墙钟超时。无聚合 CPU/内存配额或 cgroup 聚合内存保证。最多 2 个并发请求；锁只在共享同一锁目录及文件系统的实例间生效，等待 250 ms 后拒绝。无 Composio/1,400+ SaaS 目录，真实 HTTP/OAuth 连接器需用户环境密钥。 | `backend/tests/test_connectors_runtime.py` 用本地 Mock MCP/OAuth/stdio 子进程覆盖 allowlist、OAuth 拒绝、审批、超时、坏响应、sealed memfd FD 边界、资源限制、跨进程并发、加密配置和清理；没有主动测试网络和宿主文件拒绝。 |
| 手机配对 | `backend/app/services/device_pairing.py`、`backend/app/routers/device_pairing.py`；`frontend/components/DevicePairingPanel.tsx`、`MobileRemoteView.tsx` | 短时一次性配对码/二维码、设备绑定、案卷与权限 scope、token 刷新、心跳、远程消息/审批、设备吊销均已实现。需要 HTTPS 反向代理；设备不是用户账号。 | `backend/tests/test_device_pairing.py`、`test_remote_access.py`，含鉴权、来源、刷新和撤销。 |
| Routines | `backend/app/services/bot_features.py`、`backend/app/models_routine_runs.py`、`frontend/components/BotRoutineManager.tsx` | 固定/自定义只读检查、手动/定时运行、结果和错误历史、超时及进程恢复可用。后端运行时可为离线用户分发脱敏通知，支持 Webhook、Bark、ntfy 和 SMTP。 | `backend/tests/test_routine_run_history.py`。 |
| 交互式文书 Pages | `backend/app/services/artifact_versions.py`、`backend/app/routers/artifact_versions.py`、`frontend/components/ArtifactWorkspace.tsx` | 支持指定文书版本、差异、来源/作者/hash 和审计；修改后律师复核状态会失效。不是任意 HTML Pages 发布系统。 | `backend/tests/test_artifact_versions.py`。 |
| 执行可视化/审批 | `backend/app/routers/stream.py`、电脑作业和 MCP 审批模型；活动时间线与面板组件 | 任务状态、工具调用结果、电脑输出与连接器审批可见；写操作有人工门控。无外发消息、付款、发布等第三方业务动作。 | 电脑 API SSE 与 MCP 审批集成测试。 |
| 单用户/云工作区 | SQLite、本机上传和工作区；手机配对仅作为带 scope 的设备凭据 | 本机单用户应用；没有账户、团队/租户权限和托管云运行。每 Bot 的本地图形容器自带浏览器。尚缺托管图形虚拟机、原生手机 App 与会议/语音。 | 不适用；对应能力未实现，不以模拟 UI 冒充。 |

## 参考架构如何影响本项目

- **群聊路由和防循环：** OpenMausBot 的 `group-routing.ts`、`room-round-turns.ts` 和 `room-post-budget.ts` 将成员路由、轮次和消息预算分开；Rakazo 的 `group-post.ts` 与 `group-handoff.ts` 将普通发言与显式交接区分。本项目按案卷任务/审计模型独立实现有限接力规则，并为每案与每群设置预算。
- **团队模板：** OpenMausBot 的 team 文件与 Rakazo 的 Bot 配置体现了「用一份可移植文件安装一支团队」的做法。本项目采用 Markdown + YAML frontmatter，但导入路径建立在本项目自己的安全模型上：模板只描述结构，导入不授予权限，巡检默认暂停，跨领域拒绝。未复制其解析器或运行时代码。
- **隔离电脑：** OpenMausBot 的本机桥和 Rakazo 的本地控制端体现了短期授权、路径/参数校验、请求大小与执行时限边界。本项目采用 Docker/bubblewrap 两种本地隔离驱动，命令不经过 shell，并以案卷 + Bot 为身份边界；没有照搬其桌面桥或浏览器控制代码。
- **记忆：** 参考项目把候选内容、作用域和版本化状态分开。本项目存储在案卷数据库，保留人工审核，且把已批准笔记作为不可信材料注入，不能改变法律证据规则。
- **OAuth/MCP：** 参考项目连接器为授权、工具声明、调用和审批分层。本项目自行实现 Streamable HTTP 客户端、PKCE、服务端加密令牌、逐 Bot 工具分配和写操作审批。未引入参考项目的 Composio 或其他第三方集成目录。
- **手机远程：** Codync 等项目提供桌面 host 到手机的远程会话模式。本项目通过一次性配对与短效 scope token 将用户自己的部署暴露在 HTTPS 代理后；不是加密中继服务，用户需自行部署公网入口。
- **许可证边界：** 本表列明的开源仓库作为架构与功能参考；A-leggo 没有把它们的代码作为依赖或复制其实现文件。若未来引入代码，需重新核对所选提交、完整 LICENSE、子目录例外、第三方依赖与署名义务。PolyForm Noncommercial 和 OpenMausBot Enterprise 等额外限制不应被忽略。许可证核验不授予项目商标使用权。

## 核验与差距

在 `backend/` 运行全量后端测试：`.venv/bin/pytest -q`。在 `frontend/` 运行 `npx tsc --noEmit` 和 `npm run build`。隔离电脑 API 测试需 bubblewrap；Docker 驱动测试需可用的 rootless Docker daemon，缺少对应宿主机条件时会明确 skip。MCP/OAuth 自动集成测试启动本地 Mock 服务；它证明本地协议实现路径可跑，不证明真实第三方 OAuth provider 配置已完成。各专门测试文件见上表。

已覆盖法律垂直 Agent 的对话交办、受限 Bot 层级、案卷内群聊、人工审核记忆、OCR、定时检查、文书版本和本机隔离工具。仍缺托管图形桌面、完整长期运行 stdio 会话、语音/会议、集成目录、跨设备云记忆、多用户组织/租户、托管事件触发与远程中继。因此当前不能诚实地声称整体产品达到 Grok Bot 95% 相似度；上表将部分模块标为已完成，只表示表中限定的本地工作流可用，不表示全产品功能等价。

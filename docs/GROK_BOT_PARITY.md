# A-leggo Efango 与 Grok Bot 能力对照

核验日期：2026-12-08。按用户明确提到的 Grok Bot 式工作区和参考开源项目，比较本项目真实落地路径、测试入口和限制。完成度按具体模块描述；不将不同产品、云端电脑、集成目录、账号体系等简单平均成百分比。当前证据不足以支持“整体达到 95%”。

## 逐模块对标

| 模块 | A-leggo 实现路径 | 实际完成度与边界 | 代码级验证 |
| --- | --- | --- | --- |
| 法律任务交办与多 Bot 协作 | `backend/app/agents/`、`backend/app/routers/bot_features.py`、案卷任务队列与 SSE；前端 `GrokBotView`、`Workspace` | 已支持从聊天进入专员工作流、阶段依赖、并行分析、停止/恢复、进度流。它是劳动争议法律 Agent，不是任意任务的通用 Agent 平台。 | `backend/tests/` 中工作流与回归用例；全量命令见下方。 |
| Bot 自主创建与层级 | `backend/app/tools/registry.py`、`backend/app/routers/bot_features.py` | 获准 Bot 可创建受限子 Bot 并自动排队；父级权限向下限制，最多两层、每案最多 5 个增补 Bot。不存在公开 Bot Marketplace。 | 原有动态 Bot 创建/工具权限后端测试。 |
| Bot 群聊 | `backend/app/services/bot_features.py`、`backend/app/routers/bot_features.py`、工作台群聊面板 | 案卷内命名群、全员一轮和显式接力均可用；接力最多 3 名成员，需前一任务完成后才派下一位，并有防循环、去重和预算限制。 | 原有群聊接力、成员边界和任务队列后端测试。 |
| 案卷记忆 | Bot 记忆候选经人工审核后才写入该案卷/该 Bot 的后续上下文；审核前不注入，注入时按不可信参考材料包装。 | 已实现案卷内连续性记忆与审核状态；不跨案，不作为证据、客观事实或法律依据，也没有跨设备云记忆。 | 原有记忆审批、隔离和来源状态后端测试。 |
| 案卷文件、检索与 OCR | `backend/app/routers/cases.py`、`backend/app/services/`、前端材料面板 | 手动选择/导入文件、中文离线 OCR、材料检索、原件下载可用；保留容量上限、置信度与原件核对提醒。浏览器上传只读取用户明确选中的文件，不扫描用户电脑。 | OCR、上传限制、材料处理相关后端测试。 |
| 每 Bot 隔离电脑 | `backend/app/services/bot_computer_runtime.py`、`backend/app/routers/bot_computers.py`、`frontend/components/BotComputerWorkspace.tsx` | 以“案卷 + Bot”分配独立工作区。优先 rootless Docker 持久容器；否则以 bubblewrap 逐命令隔离，保留工作区。提供启动、暂停/恢复、销毁、受限 argv 命令、文件操作、状态与输出流。命令不经 shell；不开放工作区网络或任意宿主路径。bubblewrap 只读暴露 `/usr` 和当前案卷 + Bot 的持久工作区；stdio 另通过 sealed memfd 只读挂载该次请求配置。无桌面 GUI 或图形浏览器。需本机支持 rootless Docker 或 bubblewrap。 | `backend/tests/test_bot_computer_runtime.py`（驱动/路径隔离/生命周期/超时/输出）和 `backend/tests/test_bot_computer_api.py`（真实 FastAPI API、文件、SSE、生命周期）。 |
| MCP 与 OAuth 连接器 | `backend/app/services/connectors_runtime.py`、`backend/app/routers/connectors_runtime.py`、`backend/app/services/bot_computer_runtime.py`、`frontend/components/ConnectorManager.tsx` | Streamable HTTP 工具发现、逐 Bot 分配、人工审批、HTTP OAuth PKCE 和加密令牌生命周期可用。stdio 每次请求内部执行 `initialize`/`initialized`，对外仅处理 `tools/list` 与 `tools/call`；按案卷 + Bot + connector 建立临时 workspace，请求结束后销毁，不访问 Bot 持久电脑工作区，也不保留跨请求进程状态。bwrap 关闭网络，范围限于 `/usr`、该次请求 workspace 和 sealed memfd 单文件只读 bind；可执行文件须最终解析到 `/usr` 并匹配 `MCP_STDIO_ALLOWED_COMMANDS`，环境名须同时在 `MCP_STDIO_ENV_ALLOWLIST` 中。每进程 AS 768 MiB、NPROC 8（私有 user namespace 内）、NOFILE 128、FSIZE 64 MiB、CORE 0；每进程 `RLIMIT_CPU` soft 最多 30 秒、hard 为 soft + 1 秒；另有最多 60 秒墙钟超时。没有聚合 CPU/内存配额或 cgroup 聚合内存限制。最多 2 个并发请求；scope 锁和并发槽仅约束共享同一锁目录/文件系统的实例，等待 250 ms 后拒绝。OAuth 令牌和 stdio 参数加密存储；stdio 不支持 OAuth；缺 bwrap/memfd/seal/namespace/resource-limit 能力时失败关闭。没有 Composio/1,400+ 应用目录，也没有真实 SaaS 供应商认证。 | `backend/tests/test_connectors_runtime.py` 的本地 Mock 覆盖 stdio 发现/调用、allowlist、资源限制、跨进程锁、OAuth 拒绝、超时、坏响应、审批、sealed memfd FD 边界、加密配置/环境秘密不落库和清理；HTTP mock 覆盖 OAuth、刷新/撤销与审批。 |
| 手机远程配对 | `backend/app/services/device_pairing.py`、`backend/app/routers/device_pairing.py`、`backend/app/main.py` 远程访问中间件；`frontend/components/DevicePairingPanel.tsx`、`MobileRemoteView.tsx` | 已有短时一次性二维码/配对码、设备绑定、按案卷与 scope 的 access/refresh token、心跳、撤销、远程案卷消息/审批和 SSE 终止事件。通过 HTTPS 反向代理开放；这是本机所有者配对设备，不是多用户登录或多租户权限系统。 | `backend/tests/test_device_pairing.py`、`test_remote_access.py`；配对、鉴权、刷新/吊销、来源/Host 校验路径。 |
| 计划任务与运行记录 | `backend/app/services/bot_features.py`、`backend/app/models_routine_runs.py`、`frontend/components/BotRoutineManager.tsx` | 固定/自定义案卷只读巡检、手动触发、到期运行、结果/失败历史、过期运行恢复可用。仅在应用进程运行时触发，无外部 webhook/事件源，也不提供托管云调度。 | `backend/tests/test_routine_run_history.py` 覆盖手动、定时、失败和恢复记录。 |
| 交互式文书/产物面板 | `backend/app/services/artifact_versions.py`、`backend/app/routers/artifact_versions.py`、`frontend/components/ArtifactWorkspace.tsx` | 方案、申请书等指定案卷文书有版本、差异、来源/作者/hash 和审计；编辑会使律师复核状态失效。证据目录以当前案卷流程为准。它不是任意代码网页的托管 Pages/发布系统。 | `backend/tests/test_artifact_versions.py` 覆盖生成版本、编辑差异、哈希和审核状态重置。 |
| 执行过程与人工审批 | `backend/app/routers/stream.py`、任务/电脑事件、MCP 审批记录；`frontend/components/TaskActivityTimeline.tsx` | 能查看任务活动、电脑命令状态/输出和待审写调用；电脑工具可由用户显式启用，MCP 写操作需批准。法律文书仍要求律师复核。没有外发消息、付款、发布等连接器动作。 | SSE 路由回归；电脑 API 测试；MCP 写操作审批测试。 |
| 单机数据与用户体系 | 本地 SQLite、上传目录与电脑工作区；HTTPS 远程访问设置见 README | 本机单用户；手机配对增加远程访问能力，但不会创建用户账户、组织或租户，也没有用户角色/组织所有权隔离。不可作为未经改造的多人托管服务。 | 远程来源、Host、Token 和案卷 scope 测试；没有多租户测试，因当前没有多租户功能。 |
| 通用电脑、浏览器、语音、集成目录 | 无图形桌面或浏览器控制；无语音通话、视频会议、Composio 集成目录或本机 CLI Agent 适配器。 | 缺失。Bot 的隔离电脑是命令/文件工作区，不是带显示器的 VM，也不能用它访问用户桌面。 | 不适用；没有以空壳 UI 代替实现。 |

## 验证方式

在 `backend/` 执行后端全量测试：

```bash
.venv/bin/pytest -q
```

前端检查和生产构建：

```bash
cd frontend
npx tsc --noEmit
npm run build
```

2026-12-08 本轮最终验证：后端全量 **116 passed**；前端 `npx tsc --noEmit` 通过，`npm run build` 通过，构建生成 `/` 与 `/remote` 页面。关键新增集成用例按模块可单独运行：

```bash
cd backend
.venv/bin/pytest -q tests/test_bot_computer_runtime.py tests/test_bot_computer_api.py
.venv/bin/pytest -q tests/test_connectors_runtime.py
.venv/bin/pytest -q tests/test_device_pairing.py tests/test_remote_access.py
.venv/bin/pytest -q tests/test_artifact_versions.py tests/test_routine_run_history.py tests/test_case_runtime_cleanup.py
```

Docker 集成测试在 rootless Docker daemon 可用时实际创建容器；不可用时会明确 skip。bubblewrap API 集成测试需要宿主机安装 `bwrap`。测试用本地 Mock MCP/OAuth server 验证协议闭环，不声称真实第三方 SaaS 已配置或已通过其认证审核。

## 运行前置条件与产品边界

- Bot 电脑需要宿主机可运行 rootless Docker，或安装并允许使用 `bubblewrap`；此工作区隔离不提供图形桌面和浏览器自动化。
- MCP 连接器需要可信服务地址或本机 stdio allowlist。启用 OAuth 的 Streamable HTTP 连接器需填写提供方 Client ID/Secret 环境变量、服务端 URL、HTTPS 回调 URL，并持久保管 `MCP_CONNECTOR_ENCRYPTION_KEY`；HTTP OAuth 凭证和 stdio 参数在该密钥下加密。stdio 不支持 OAuth。
- 手机远程访问需要真实 HTTPS 域名、正确配置的反向代理/允许来源和持久化 `DEVICE_PAIRING_SECRET`；配对设备继承案卷 scope，不获得账号身份。
- 需要接入真实 LLM API 时，仍需配置 `LLM_API_KEY`、模型服务地址和模型名称；对话中的个人信息会按配置发送给该模型服务商。
- 当前不含多用户/组织/租户、托管云电脑、图形浏览器、语音、会议接入或第三方集成目录。因此，不能据此宣称与 Grok Bot 或参考项目整体达到 95% 功能相似度。垂直法律工作流已经覆盖一部分核心交互形态，但整体产品相似度尚不能以 95% 核验。

## Grok Bot 官方产品来源

- xAI, [Introducing Grok Bot](https://grok.com/news/introducing-grok-bot)
- xAI, [Grok Bot product overview](https://grok.com/product/bot)
- xAI, [Grok Bot 101](https://grok.com/guides/bot/grok-bot-101)
- xAI, [Grok Bot for admins](https://grok.com/guides/bot/grok-bot-for-admins)
- xAI, [Grok Bot for legal operations](https://grok.com/guides/bot/grok-bot-for-legal-ops)

各组件仍是 AI 法律辅助。模型输出不构成法律意见、证据或律师签审；正式提交前由执业律师复核。

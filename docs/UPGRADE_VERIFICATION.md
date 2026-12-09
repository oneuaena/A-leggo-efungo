# 全案升级验收

开发基线为 `a3be161`。四阶段按顺序实施，每个阶段跑完后端全量回归与前端类型检查。

## 一、修改与新增文件

<details><summary>阶段 1 · 配额、模型网关和文档（10 项）</summary>

- `.env.example`
- `README.md`
- `backend/app/config.py`
- `backend/app/llm_client.py`
- `backend/app/services/bot_computer_runtime.py`
- `backend/tests/test_bot_computer_api.py`
- `backend/tests/test_fail_closed.py`
- `backend/tests/test_risk_fixes.py`
- `docs/GROK_BOT_PARITY.md`
- `docs/OPEN_SOURCE_AGENT_COMPARISON.md`

</details>

<details><summary>阶段 2 · 案卷领域、主体和文书（32 项）</summary>

- `README.md`
- `backend/app/agents/base.py`
- `backend/app/agents/loop.py`
- `backend/app/db.py`
- `backend/app/law_kb.py`
- `backend/app/models.py`
- `backend/app/models_artifacts.py`
- `backend/app/practice_areas.py`
- `backend/app/routers/artifact_versions.py`
- `backend/app/routers/cases.py`
- `backend/app/routers/search.py`
- `backend/app/schemas.py`
- `backend/app/services/analytics.py`
- `backend/app/services/artifact_versions.py`
- `backend/app/services/bot_features.py`
- `backend/app/services/case_service.py`
- `backend/app/services/delivery.py`
- `backend/app/services/mock_hearing.py`
- `backend/app/services/team_packs.py`
- `backend/app/services/validation.py`
- `backend/app/tools/registry.py`
- `backend/tests/test_case_platform.py`
- `backend/tests/test_hardening.py`
- `frontend/components/ArtifactWorkspace.tsx`
- `frontend/components/CasePracticePanel.tsx`
- `frontend/components/DossierView.tsx`
- `frontend/components/MockHearingPanel.tsx`
- `frontend/components/TeamPackManager.tsx`
- `frontend/components/Workspace.tsx`
- `frontend/lib/api.ts`
- `frontend/lib/artifact-api.ts`
- `frontend/lib/types.ts`

</details>

<details><summary>阶段 3 · 诉讼程序、证据和民事样本（47 项）</summary>

- `.env.example`
- `README.md`
- `backend/app/agents/adversarial.py`
- `backend/app/agents/efango.py`
- `backend/app/agents/evidence.py`
- `backend/app/agents/loop.py`
- `backend/app/agents/research.py`
- `backend/app/agents/review.py`
- `backend/app/db.py`
- `backend/app/event_engine.py`
- `backend/app/main.py`
- `backend/app/models.py`
- `backend/app/practice_areas.py`
- `backend/app/routers/agent_memory.py`
- `backend/app/routers/cases.py`
- `backend/app/routers/deliverables.py`
- `backend/app/routers/evidence.py`
- `backend/app/routers/litigation.py`
- `backend/app/schemas.py`
- `backend/app/services/acceptance.py`
- `backend/app/services/agent_memory.py`
- `backend/app/services/artifact_versions.py`
- `backend/app/services/bot_features.py`
- `backend/app/services/case_service.py`
- `backend/app/services/delivery.py`
- `backend/app/services/evidence_export.py`
- `backend/app/services/files.py`
- `backend/app/services/ledger.py`
- `backend/app/services/litigation.py`
- `backend/app/services/offline_asr.py`
- `backend/app/services/strategy.py`
- `backend/app/services/validation.py`
- `backend/requirements-asr.txt`
- `backend/requirements.txt`
- `backend/tests/test_case_platform.py`
- `backend/tests/test_civil_litigation.py`
- `demo_data/case_civil_0001/README.md`
- `demo_data/case_civil_0001/defendant/答辩与质证线索.md`
- `demo_data/case_civil_0001/plaintiff/借款陈述.md`
- `demo_data/case_civil_0001/plaintiff/流水.csv`
- `frontend/components/BotRoutineManager.tsx`
- `frontend/components/CaseDraftPanel.tsx`
- `frontend/components/CasePracticePanel.tsx`
- `frontend/components/DossierView.tsx`
- `frontend/components/LitigationPanel.tsx`
- `frontend/lib/api.ts`
- `frontend/lib/types.ts`

</details>

<details><summary>阶段 4 · 桌面隔离、MCP、通知和诊断（37 项）</summary>

- `.env.example`
- `.gitignore`
- `README.md`
- `backend/app/db.py`
- `backend/app/main.py`
- `backend/app/message_bus.py`
- `backend/app/models_computers.py`
- `backend/app/models_connectors.py`
- `backend/app/models_notifications.py`
- `backend/app/routers/bot_computers.py`
- `backend/app/routers/cases.py`
- `backend/app/routers/connectors_runtime.py`
- `backend/app/routers/device_pairing.py`
- `backend/app/routers/notifications.py`
- `backend/app/services/bot_computer_runtime.py`
- `backend/app/services/connectors_runtime.py`
- `backend/app/services/device_pairing.py`
- `backend/app/services/notifications.py`
- `backend/app/services/offline_asr.py`
- `backend/docker/bot-computer/Dockerfile`
- `backend/docker/bot-computer/chromium-egress.json`
- `backend/docker/bot-computer/egress_proxy.py`
- `backend/docker/bot-computer/firefox-egress.json`
- `backend/examples/__init__.py`
- `backend/examples/mcp_calendar.py`
- `backend/examples/mcp_http.py`
- `backend/examples/mcp_public_records.py`
- `backend/tests/test_bot_computer_desktop.py`
- `backend/tests/test_platform_runtime_upgrade.py`
- `docs/GROK_BOT_PARITY.md`
- `docs/OPEN_SOURCE_AGENT_COMPARISON.md`
- `docs/UPGRADE_VERIFICATION.md`
- `frontend/components/BotDesktopView.tsx`
- `frontend/components/ConnectorManager.tsx`
- `frontend/components/DevicePairingPanel.tsx`
- `frontend/lib/workstation-api.ts`
- `scripts/verify_bot_desktop_e2e.sh`

</details>

## 二、数据库增量迁移与向后兼容

- `Case` 增加领域、立场、程序阶段、测算输入、管辖资料和争议标签。启动迁移识别已有劳动争议子类型并回填领域与申请人立场。原案卷状态及原文书继续由原接口读取。
- `CaseParty`、`LegalElement`、`LegalDeadline` 保存主体、要件和期间。证据增加文书角色及三性审查。新字段为增量写入，默认值兼容旧案卷。
- 文书版本仍通过 `ArtifactVersion` 追加，旧 `plan`、`application` 与证据目录兼容。新版本会更新文书哈希并使已有复核声明失效。
- `StrategyRule` 和 `AgentMemory` 记录跨案规则匹配字段及写作偏好作用域。桌面控制、stdio 只读视图与 MCP 写审批标记亦为增量字段。通知目标加密存储，分发记录仅保存去重标识、状态与渠道。
- SQLite 回归用旧表结构和已有文书验证启动迁移及历史文书读取。非 SQLite 路径未在本环境使用生产数据库验收。

## 三、自动化测试结果

| 阶段 | 后端通过 | 跳过 | 失败 | 前端 |
| --- | ---: | ---: | ---: | --- |
| 1 | 197 | 0 | 0 | TypeScript 通过 |
| 2 | 199 | 0 | 0 | TypeScript 通过 |
| 3 | 202 | 0 | 0 | TypeScript 通过 |
| 4 | 206 | 0 | 0 | TypeScript 和生产构建通过 |

最终使用 `cd backend && .venv/bin/python -m pytest -q` 及 `cd frontend && npx tsc --noEmit && npm run build`。前端构建生成 `/` 与 `/remote`。

- 阶段 1 新增 6 项。覆盖已超配额工作区的 HTTP 413，以及常规与流式模型请求的网关字段模式。
- 阶段 2 新增 2 项。覆盖旧 SQLite 劳动争议迁移、领域隔离、主体证据引用、确定性金额与文书版本。
- 阶段 3 新增 3 项。覆盖民事程序、管辖资料、要件、证据三性、银行流水汇总、PDF、对抗轮次及 ASR 缺权重时保留原件。
- 阶段 4 新增 4 项。覆盖私网与混合解析拦截、人工接管、真实本机日历 MCP 写审批协议、通知加密与去重以及配对配置诊断。

## 四、实机边界

| 组件 | 验收结果 |
| --- | --- |
| 民事案卷、PDF 和流水 | 本机 API 实测。民间借贷样本验证程序资料、要件与三性、版本、十进制总额和 PDF 页码。对抗模型回复由回归测试控制，真实法律推理由实际配置的模型执行。 |
| 离线中文 ASR | 本机装载 `Systran/faster-whisper-tiny`，通过 API 上传约 5.5 秒公开中文音频并读取含时间戳、置信提示和不可信材料标记的转写。转写文字需核对原音。样本来自 [FunASR](https://github.com/modelscope/FunASR/blob/main/README_zh.md)。 |
| Docker 出口 | rootless Docker 小镜像实测了独立 bridge、真实代理侧车、七类私网目的地址的 HTTP 403，以及直连公网路由拒绝。经当前 Docker 配置的上游代理和 Cloud CA 完成真实公网 HTTPS CONNECT。 |
| 完整 CUA 图形桌面 | 固定基础镜像在 Docker VFS 解包时报 `no space left on device`。图形截图与输入仍只完成 API/控制锁回归，完整 CUA socket、图形操作及浏览器验收由仓库中的脚本覆盖。 |
| 法律 MCP | 日历 MCP 通过真实本机 HTTP 协议完成发现、授予写权限、人工审批与 `.ics` 生成。通过真实 MCP 连接器检索了 eCFR 和 GLEIF。Bubblewrap 实测读取本案视图，写入被拒绝。 |
| 法规核验 | 劳动争议继续使用已有核验法规库。其他领域返回 `no_knowledge_base`，法律依据留作 `[待核验]`。美国 eCFR 和 GLEIF 查询结果作为外部参考材料。 |
| 通知、配对和 OAuth | 通知加密、摘要、去重与失败隔离经过受控测试。真实 Webhook、Bark、ntfy、SMTP 投递、第三方 OAuth 与公网上的手机 HTTPS 配对需要配置实际服务后实测。 |

## 个人权益与行政事项补充

新增行政复议专属流程与申请书、行政诉讼与复议的机关和行为登记、行政截止日登记、个人权益办理方案，以及其他个人法律事务入口。合同谈判、公司合规和知识产权非诉事项提供独立文书栏目。通用案卷支持调用真实模型整理材料，并验证模型引用的证据编号和原文，生成的文字仍需人工核验。草稿可下载 Word，支持记录复核意见。

前一轮后端回归为 208 passed，前端 TypeScript 与生产构建通过。新增行政复议和其他个人法律事务的 API 回归，覆盖材料原文核对、阻止伪造引用、文书保存和导出。


## 法规索引与服务联调补充

- 九个领域按各自范围检索共 3622 条已核验条文。行政复议原文包含各款、各项，检索区分名称相近的复议法与实施条例。刑法底本合并修正案十二的七处修改。[法规库覆盖](LEGAL_KB_COVERAGE.md)
- 通知支持测试发送、投递列表、重试去重和凭据脱敏。SMTP STARTTLS 与 HTTPS Webhook 使用本机协议服务验收。OAuth PKCE、OpenAI 兼容 HTTP/SSE 和手机配对 TLS 同样使用本机测试服务。生产环境的第三方账户、模型服务和公网手机还需使用实际配置验证。
- Cloud 的 rootless Docker 下载了桌面镜像层，VFS 解包时报告空间不足。GitHub 托管运行器的 rootless Docker 启动时无法初始化 NAT。PR 运行固定桌面镜像构建，完整截图、键鼠、代理与清理验收需在已配置 rootless Docker 的可信 Linux 运行器执行 `scripts/verify_bot_desktop_e2e.sh`。配置 `aleggo-rootless` 标签后也可从默认分支手动运行同一套验收。

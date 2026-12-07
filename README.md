# A-leggo Efango

Justice belongs to everyone. 正义属于每一个人。

数字化法律事务所工作台。包含劳动争议案卷分析、团队协作、证据与法规检索、定时巡检和可导出的维权文书草稿。简洁聊天模式支持直接开聊，可随时切换到专业工作台。

AI 法律辅助参考，正式提交前建议由执业律师复核。

## Grok Bot 风格聊天

交互形态参考 [xAI 对 Grok Bot 的介绍](https://grok.com/news/introducing-grok-bot)；本项目使用本机文件中转，机器人没有独立云电脑。

- 第一条消息会自动建立会话案卷，并根据文字中的明确线索选择案件类型；未识别时保留为综合劳动争议。
- 回复通过 OpenAI 兼容的流式接口逐段显示。无 API Key、模型流中断、输出截断或返回异常时会明确报错，不会生成模拟回复。
- 以“帮我分析 / 整理 / 起草”等明确工作请求开聊时，Efango 会启动案卷流程；事实整理完成后，证据分析和法规检索并行执行，再进入对抗检查、独立审查和交付门禁。已有专员任务运行时，聊天会继续作为直接沟通，不会重复开一套并行流程。
- 第一条消息可同时选择材料。所有材料入卷后才启动专员流程；现有聊天也能上传材料，待补案件会自动从补件阶段续跑。分析中收到的新材料会排入后续独立复核，等当前任务及其派生工作结束后再处理，并会告知用户它是否进入当前轮。
- 直接聊天按当前问题检索全部已上传文件的完整提取文本，挑选有限的相关片段，并保留文件名与原文字符位置；材料正文以不可信输入处理。
- 聊天页可查看最近案卷、任务阶段和进度；可停止运行、在可恢复的阶段继续，也可跳到工作台查看并下载审查通过的交付件。
- 输入 `/` 可选案情整理、证据缺口、下一步清单等快捷技能；聊天中的「历史 / 工具」入口可新增、编辑和停用自定义快捷技能。技能提示作为普通用户请求处理，不会扩充 Bot 的工具权限。输入 `@` 可点名启用中的内置专员或本案 Bot；在一条消息中点名多名成员会转入完整专员流程。
- 可从模板创建接待助手、证据目录整理员、对方代理模拟人和文书润色助手。派生 Bot 默认没有工具权限。
- 每个案卷可设置仲裁时效、待办和案卷状态巡检；也可新增多条自定义只读检查，编辑标题、检查提示词和频率，查看结果、错误状态并手动运行。自定义检查没有工具，只能读取有限的案卷事实和匹配证据片段；本机应用关闭时会暂停，重新启动后继续。
- 聊天模式与专业工作台共享同一案卷、消息和分析结果。用户可以随时切换模式。

完整能力对照、官方来源与本机中转边界见 [Grok Bot 能力对照](docs/GROK_BOT_PARITY.md)。

专家工作队列最多并行运行三个任务；首轮完成事实整理后，证据分析与法规检索并行推进，两项都完成后才开始对抗审查。聊天请求遇到已有协作任务时会排到当前任务之后再回复。上传单文件限制为 20MiB，批量最多 10 份、总计 40MiB；DOCX/XLSX 解压总量限制为 64MiB，避免超大压缩内容耗尽资源。

### 本机文件中转

Bot 没有自己的电脑或浏览器。用户通过浏览器的文件选择器或拖放，把明确选中的文件传入当前案卷；Bot 只能读取已经上传到案卷的解析文本。应用不会扫描用户电脑上的其他文件，也不会在未经用户操作时读取本地目录。下载生成的 Word 文书由用户在浏览器中发起。

案卷数据库和上传原件默认保存在运行应用的电脑上。启用模型功能时，聊天内容、案卷摘要和相关材料文本会发送到 `.env` 中配置的 `LLM_BASE_URL` 服务商；该服务商的隐私和数据保留规则同样适用。处理真实个人信息前，应先取得必要授权并评估所选模型服务商的数据条款。

默认启动脚本只监听本机回环地址，数据写入本机 SQLite 和 `backend/data/uploads/`。当前版本适用于单用户本机试用；没有账户登录和租户隔离，不能直接作为多人共享的公网托管服务发布。要部署给不同客户使用，需先补齐认证、客户数据隔离、备份和运维配置。

## 目录

```
aleggo-efango/
  README.md
  .env.example
  start.sh
  start.bat
  demo_data/case_0001/initial/       # 一键加载只读这一包
  demo_data/case_0001/supplement/    # 待办或接口再提交
  backend/
    app/
      main.py config.py db.py models.py schemas.py
      llm_client.py sse.py event_engine.py message_bus.py audit.py law_kb.py limits.py
      agents/          # 五个内置身份 + spawned 运行器，prompts/ 五个独立文件
      tools/           # 平台工具，执行时校验允许列表和拒绝列表
      services/        # 案卷、交付、策略、演示、校验
      routers/         # cases chat evidence actions stream audit strategy health bots
    data/labor_law_kb.json
    data/efango.db     # 运行后生成
    tests/
    requirements.txt
  frontend/
    app/ components/ lib/
```

## 实现要点

- 五个内置专员在启动时写入 `AgentDefinition`，各有系统提示词、工具列表和任务状态。Efango 是唯一对用户负责的主办；其余专员在讨论室交结果。
- 案情需要时，Efango 调用 `spawn_agent`：先落库，再广播「新同事加入」，再派发下一项任务。未授予工具的新专员不能检索法规或写事实。单案最多 5 名，满员会在讨论室说明并拒绝，不会假装创建成功。用户停用后，本版不能重新启用。`tool_denylist` 优先于允许列表。
- 主动消息走 `notify_user`：先写入 `Message(channel=user, proactive=true)`，再 SSE。同一 `dedupe_key` 不重复推送。待办按 `case_id + action_kind` 幂等。
- 审查是代码门禁。证据链有缺口或主要质疑未回应时不写终稿。法条必须与 `labor_law_kb.json` 的编号和原文一致，对不上不写入已确认出处。
- `waiting_user` 会挂起未完成任务。补件只重跑证据、对抗和审查，不覆盖已经完成的法规检索。重启后案卷、讨论、待办、未读和专员编制仍在。
- 讨论室条数和单任务时限用尽时，任务失败、记审计，并由 Efango 通知用户。前端可「停止当前运行」。
- SSE 带事件 id、心跳，以及有界重放。出现缺口时前端先丢弃瞬时进度，REST 重拉案件、消息、待办和审计，再从最新 id 续订。
- 策略只会产生 `candidate`。人工审核后才是 `verified`，回滚为 `rolled_back`。不会把策略正文写进系统提示词。
- 无 `LLM_API_KEY` 时仍走真实客户端；调用失败记审计，界面用工具结果继续，顶栏显示「未配置 API」。模拟回复只在 `backend/tests/`。

法规库只收录《劳动法》《劳动合同法》《工资支付暂行规定》《劳动争议调解仲裁法》里与欠薪、二倍工资、劳动关系、经济补偿、仲裁时效直接相关、且核对过公开文本的条文。检索不到标 `[待核验]`。

## 自测

在 `backend/` 执行：

```bash
.venv/bin/python -m pytest -q
```

R2 基线在交接记录中的回归结果为 **60 passed**；该记录早于本次 Grok Bot 改造。

覆盖：五名专员经消息总线协作并在初始材料上进入 `waiting_user`；重启后 SQLite 仍有案卷、消息、事实和审计；补件后审查通过并生成带免责声明和法条原文的方案与申请书；策略审核与回滚；无 Key 时不崩溃；动态专员实际接任务，越权、冒用内置身份和人数上限被拒绝；主动消息在用户未发言时落库且 SSE 可重放；PDF 解析失败会要求可检索文本；法条与知识库不一致不能成为已确认出处或签发终稿；补件不重复同一主动消息和未关闭待办；轮次上限与任务超时会停止并通知；SSE 缺口先回源再续订；未授权专员不能检索或写事实；停止运行会落盘。

前端：

```bash
cd frontend && npx tsc --noEmit && npm run build
```

R2 基线交接记录中的前端类型检查和构建均通过；该记录早于本次 Grok Bot 改造。

## 配置并启动

需要 Python 3.10 或更高版本、Node.js 20.9 或更高版本，以及 npm。启动脚本会检查版本并按锁定文件安装依赖。

1. 进入 `aleggo-efango/`。
2. 复制 `.env.example` 为 `.env`。
3. 填写：

```
LLM_API_KEY=你的密钥
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o-mini
```

`LLM_BASE_URL` 可换成 OpenAI、Grok、DeepSeek、Gemini 或兼容代理。可选的单专员覆盖（不必写进 `.env.example`）：`LLM_TEMPERATURE_EFANGO`、`LLM_MAX_TOKENS_EFANGO`、`LLM_MODEL_EFANGO`，其他专员把 `EFANGO` 换成 `EVIDENCE`、`RESEARCH`、`ADVERSARIAL`、`REVIEW`。

4. macOS / Linux：`bash start.sh`。Windows：`start.bat`。
5. 打开 http://127.0.0.1:3000 。后端是 http://127.0.0.1:8000 。
6. 点击「加载演示案卷」。讨论室会出现质疑、审查打回和待办，案件进入等待补件。此步只加载 `demo_data/case_0001/initial/`。
7. 在右侧待办点击「提交演示补充包」，或调用 `POST /api/cases/{id}/demo/supplement`。
8. 审查通过后，在「案卷与交付物」导出方案和仲裁申请书草稿。正式提交前请由执业律师复核。

没有密钥也可以打开本机界面。聊天模式会提示配置 API Key 后再开始模型对话，不会用假回复代替。专业工作台中的确定性功能仍可查看；需要模型判断的步骤会按现有失败关闭规则停下并留下状态记录。

数据库文件是 `backend/data/efango.db`。首版用 SQLModel `create_all` 建表。以后迁到 Postgres 时，把 `DATABASE_URL` 换成对应连接串即可。时间按 Asia/Shanghai 显示。

CORS 只放开 `http://127.0.0.1:3000` 和 `http://localhost:3000`。

## Round 1.1

证据在进入模型前会包进 `<<<UNTRUSTED_EVIDENCE>>>` 数据块，系统提示写明块内文字不是指令。工具是否调用只看任务授权和引擎规则。`notify_user` 和对应的 SSE 事件在同一次 SQLite 提交里写入。法规库每条都有 `source_url`、`version_date`、`needs_verification`；能核对到官方页面的才填网址和日期。SSE 会周期性发送 `: ping`，客户端断开后生成器停止。

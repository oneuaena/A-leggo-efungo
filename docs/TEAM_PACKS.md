# 团队模板与业务领域

核验日期：2026-12-08。

本文说明两件事：平台支持哪些**业务领域**，以及如何用一份**团队模板**把整支团队导入案卷。

## 业务领域

一个案卷属于且只属于一个业务领域。领域决定哪些能力真实可用。

| 领域 | slug | 法规库 | 交付物 |
| --- | --- | --- | --- |
| 劳动争议 | `labor_dispute` | 已接入并核验 | 行动方案、仲裁申请书、证据目录 |
| 合同审查 | `contract_review` | 民法典合同编 | 条款审查草稿 |
| 公司法务 | `corporate` | 公司法 | 事项清单 |
| 知识产权 | `intellectual_property` | 著作权法、专利法、商标法 | 侵权比对清单 |
| 刑事辩护 | `criminal_defense` | 刑法、刑事诉讼法 | 辩护思路草稿 |
| 民商事诉讼 | `civil_litigation` | 民法典、民事诉讼法 | 起诉、答辩与质证草稿 |
| 行政争议 | `administrative_litigation` | 行政复议、诉讼等七部法规 | 复议、起诉与权益行动方案 |
| 强制执行 | `enforcement` | 民事诉讼法执行程序编 | 执行申请 |
| 社会保障 | `social_security` | 社会保险法 | 权益行动方案与事项清单 |
| 其他个人法律事务 | `general_legal` | 未接入 | 权益行动方案与事项清单 |

领域清单见 `GET /api/practice-areas`，实现见 `backend/app/practice_areas.py`。

### 没有法规库的领域会怎样

未接入已核验来源的案卷领域会显示覆盖缺口：

- `search_statutes` 返回 `ok: false` 与 `reason: no_knowledge_base`，不返回任何条文。
- `save_citation` 同样拒绝，因为没有可核对的来源，保存「已确认出处」会制造假出处。
- `/api/kb/search` 对这些领域返回空条文和 `coverage_status: no_knowledge_base`。
- 这些领域的专员提示词写明：不得凭记忆写出法条编号、条文原文、司法解释或判例；需要法律依据时写 `[待核验]`。

这不是功能缺失。让模型在缺少可核验依据时明确停下，比让它凭记忆编造法条安全得多。

### 领域与案件类型

案件类型从领域派生，两者不会漂移：

- 劳动争议：`wage_arrears`、`illegal_dismissal`、`overtime_no_contract`、`general_labor`
- 其他领域各一个同名类型，如 `contract_review`

未知或缺失的案件类型回落到劳动争议，因此历史数据保持原有行为。

## 团队模板

团队模板是一个 Markdown 文件，开头是 YAML frontmatter。frontmatter 是机器可读部分，正文是给人看的 playbook。

### 格式

```markdown
---
version: 1
slug: my-team
name: 我的团队
description: 一句话说明这套团队做什么
practice_area: labor_dispute
author: 你的名字
shared_instructions: |
  全团队共同遵守的补充说明
bots:
  - name: 时效核对员
    role: 核对仲裁时效与管辖
    mandate: 只依据案卷时间事实列出起算点和中断事由，不得替用户认定时效。
    tools: [list_facts, list_evidence, post_war_room]
groups:
  - name: 办案讨论组
    purpose: 交叉核对
    members: [Efango, 时效核对员]
    reply_mode: roundtable
skills:
  - slug: limitation-check
    title: 核对仲裁时效
    prompt: 请列出仲裁时效起算点和中断事由。
routines:
  - kind: limitation_watch
    interval_minutes: 1440
---

# 我的团队

这里写给人看的说明。
```

### 字段上限

| 项目 | 上限 |
| --- | --- |
| 文件大小 | 256 KiB |
| Bot | 5 名（与每案增补上限一致） |
| 群聊 | 3 个，每群 2–6 名成员 |
| 快捷技能 | 10 个 |
| 巡检 | 6 个 |
| 名称 / 角色 / 任务授权 | 40 / 200 / 1000 字符 |

### 模板不能携带什么

以下字段出现即**拒绝导入**，不是静默丢弃：

`api_key`、`token`、`password`、`secret`、`credentials`、`private_key`、`auth`、`cookie`、`session`、`conversation`、`messages`、`history`、`memory`、`approval`、`permission`、`computer`、`connector`、`pairing`、`model`、`llm`、`audit`

此外，任何形如 `sk-…`、`ghp_…`、`xoxb-…`、`AKIA…`、PEM 私钥、JWT 的**值**都会被拒绝。

### 工具权限

模板只能授予**可委派**工具。以下主管专用工具会被拒绝：

`spawn_agent`、`disable_agent`、`notify_user`、`dispatch_task`、`dispatch_pipeline`、`set_case_status`、`create_action_item`

平台禁止的工具（`shell`、`exec`、`python`、`http_request`、`delete_audit` 等）和未知工具名同样被拒绝。

导入后工具权限仍由现有执行层校验，模板声明不构成授权。

### 导入会发生什么

`POST /api/cases/{case_id}/team-packs/apply`

- Bot 经现有 `spawn_agent` 创建，所有上限（每案 5 名、最多两层、拒绝列表继承）照常生效。
- 群聊经现有 `create_bot_group` 创建，不自动发起对话。**群成员只接受本案增补的 Bot**：Efango 是全局内置身份而非本案定义，模板里写它只为可读，不会成为群成员。因此群聊至少需要两名本案 Bot。
- 快捷技能只在 slug 未被占用时创建；**已存在的 slug 不会覆盖**，在报告里标为跳过。
- 巡检创建后**立即设为暂停**，不会因为导入而开始定时运行。
- 模板领域与案卷领域不一致时返回 409，不会跨领域导入。
- 每次导入写入 `team_pack_applied` 审计行。

导入返回逐项报告，失败的项会带原因，不会伪装成成功。

### 预览

`POST /api/team-packs/preview` 只解析和校验，**不触碰数据库**。返回将创建的数量、完整结构和安全声明，前端据此展示确认页。

### 导出

`POST /api/cases/{case_id}/team-packs/export` 把本案已启用的增补编制导出为模板文档。导出只包含结构：Bot 名称、角色、任务授权占位、可委派工具、群聊成员。导出结果会重新解析一遍，确保不是坏文档。

## 内置模板

位于 `backend/data/team_packs/`：

| 文件 | 领域 | Bot | 说明 |
| --- | --- | --- | --- |
| `labor-dispute-team.md` | 劳动争议 | 4 | 时效与管辖、金额测算、证据目录、沟通材料 |
| `contract-review-team.md` | 合同审查 | 4 | 条款梳理、风险标注、修改建议、履约节点 |
| `corporate-legal-team.md` | 公司法务 | 3 | 事项梳理、文件清单、流程节点 |

后两套所在领域没有法规库，模板正文和预览界面都会明确提示。
## 验证

```bash
cd backend
.venv/bin/python -m pytest -q tests/test_team_packs.py
```

覆盖：格式解析、13 类安全字段拒绝、凭据值拒绝、主管与禁止工具拒绝、上限、领域校验、导入后编制与群聊状态、巡检暂停、技能不覆盖、预览无副作用、导出往返、法规检索按领域隔离、三套内置模板端到端导入。

## 边界

- 模板是**结构**的载体，不是权限的载体。导入不授予电脑访问、连接器或配对设备权限。
- 所有法律文书仍是 AI 草稿，正式提交前须由执业律师复核。
- 「AI 审查通过」不表示律师审签。

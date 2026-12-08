# 开源 Agent 项目核验与差距

核验日期：2026-12-08。功能描述来自各项目公开 README；这份对照不代表对所有项目进行了安装或安全评测。许可证以仓库当前 LICENSE 文件及项目明确的例外条款为准。A-leggo Efango 的实现为独立代码，没有从下列仓库复制代码。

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

## A-leggo Efango 当前能力

| 能力 | 当前状态 | 与上述项目 README 描述的差距 |
| --- | --- | --- |
| Bot 创建与自主分工 | 已实现法律案卷专属 Bot、子 Bot 和首个任务原子创建与自动排队；可由获准 Bot 创建下级 Bot，最多两层、每案最多 5 个增补 Bot，工具权限受父级限制。 | 没有本机 CLI Agent 适配或按 Bot 选择独立模型/电脑。 |
| Bot 群聊 | 用户或获准 Bot 可建命名群。默认全员各回复一次；另有接力模式，当前 Bot 明确移交给未参与成员，单个触发消息最多由 3 名 Bot 回复。后续任务依赖前一回复完成，系统校验群组代数、成员状态、目标去重、队列和消息预算。普通 Bot 发言不递归唤醒成员。 | 这是本项目独立实现的有限接力；不支持 Codync README 提及的三轮通用 Bot 对话或无界多轮，也没有跨群消息网络。 |
| OCR 与案卷文件 | 已实现本机离线中文图片/扫描 PDF OCR、置信度提示和原件核对；用户明确选择或拖入文件，Bot 可在案卷内检索材料。 | 没有逐行 OCR 校正界面；Bot 不能扫描本机目录、操控桌面或直接访问宿主机文件。 |
| 记忆 | Bot 可提出本案专属连续性笔记；只有用户批准后，才会向同一个案卷内同一个 Bot 的后续任务注入。记录来源任务、版本、内容 hash 和审核状态；候选文本按不可信参考材料处理。 | 没有自动写入或跨案个人记忆、长期云同步、记忆搜索/压缩/撤销历史。 |
| 定时任务 | 有固定与自定义只读巡检、手动立即运行和提醒；重启后可从本机数据库恢复。 | 后端必须运行；关机期间不执行，没有邮件、webhook 或 SaaS 事件触发器。 |
| 桌面、手机和沙盒 | 有响应式 Web 界面，本机文件通过浏览器选择/拖放送入本机案卷。 | 仅接受本机回环访问；没有手机远程接入、原生客户端、每 Bot VM/容器、浏览器/终端/电脑控制或加密中继。 |
| 外部连接器 | 法律工具限定于本案材料、劳动法规库和内部任务。 | 没有 OAuth SaaS、Composio 集成目录或通用 MCP 客户端。 |
| 安全与审计 | 工具 allowlist/denylist、法律审查门禁、任务/工具审计、循环地址和来源限制。 | 当前是本机单用户版本；没有账号/租户隔离和外部操作连接器的逐项审批。 |

## 源码实现检查

本轮查看了公开实现路径，并用它们来校正系统边界和任务生命周期；下面是设计对照，不是从这些仓库复制代码。

- **群聊路由与防循环。** [OpenMausBot 群聊路由](https://github.com/milind-soni/OpenMausBot/blob/main/src/lib/group-routing.ts)把 `everyone`、`mentions`、`auto`、`lead` 路由分开；[回合上限](https://github.com/milind-soni/OpenMausBot/blob/main/server/room-round-turns.ts)限制每名成员每条消息的回答轮数；[消息预算](https://github.com/milind-soni/OpenMausBot/blob/main/server/room-post-budget.ts)限制速率并拦截没有用户参与的 Bot 环聊。[Rakazo 群消息](https://github.com/elie222/rakazo/blob/main/packages/adapters/src/bots/group-post.ts)不会因为 Bot 普通发言就唤醒全组；[显式 handoff](https://github.com/elie222/rakazo/blob/main/packages/adapters/src/bots/group-handoff.ts)会明确指定接收 Bot 并建任务。A-leggo 保留全员一轮作为默认，新增接力模式：一次只排一个成员，必须显式移交，最多 3 名不同成员，后续任务等待前一个任务完成。
- **Bot 电脑与本机文件桥。** OpenMausBot 的本机桥先验证短时授权，再按工具和路径校验；它把高权限电脑操作与 Bot 普通消息分开。Rakazo 本机控制端会校验 bearer 和 Origin，并对并发、请求大小及执行时限设上限。A-leggo 现在只做用户手动选择的文件中转与 OCR；这些实现为将来增加隔离桥提供了安全设计参考，当前仍没有电脑控制。
- **记忆与来源可信度。** 检查到的 OpenMausBot 记忆写入采用受限文件路径、版本/hash 和原子替换，并把模型提出的记忆候选与人工核验分开。Rakazo 也按 Bot/任务作用域保存记忆并记录版本。A-leggo 采用案卷数据库保存 Bot 提议，审核通过前不会注入后续上下文；注入时作为不可信工作笔记包装，不能覆盖事实与法律依据。
- **计划任务与工作流恢复。** Codync 将任务状态、例程和待发送结果持久化，并在重启后恢复未完成工作；本机 MCP 密钥留在宿主机。A-leggo 的定时例程保存在本机数据库，可在服务重启后恢复，但电脑关机时不会运行，也没有 webhook 或外部事件源。
- **连接器权限。** OpenMausBot 与 Rakazo 的连接器层会分别校验 Bot 所属账户、工具/读写权限、用户批准和调用额度，并避免把令牌写入对话。A-leggo 还没有 SaaS/MCP 连接器，因此没有把法律工具的范围校验误当成外部 OAuth 权限。

接力群聊的约束是根据上述任务路由和防环路实现模式，按本项目现有 `AgentTask`、案卷隔离、群 generation 和审计机制单独实现的。所有移交都经过服务端校验并写审计；目标成员不能重复，旧群或重检期间的任务不能越界继续。

## 差距优先级

1. 若要更接近通用桌面 Agent，增加本机隔离 workspace/sandbox 和可撤销的文件桥授权；当前只支持用户选择上传/下载文件，没有 OS 控制。
2. 若接入第三方工具，建立 OAuth/MCP 连接器层，把 token 留在本机受限存储，并为每个 Bot 单独设置账户、工具和读写权限。
3. 如果要从手机远程控制用户电脑，先实现加密配对、短期能力令牌、撤销和操作审计；当前网络边界只允许回环访问。
4. 扩展记忆搜索、归并、更新和撤销历史时，继续保留每案隔离、来源与用户审核状态，不能把记忆升级为证据或已核实法律结论。
5. 扩展到多人或托管部署前，先实现认证、案卷所有权、租户隔离、备份和密钥管理；当前版本是本机单用户应用。
6. 将例程接入可靠的外部事件/云端调度前，解决服务关闭时不执行、重试去重、时区和失败恢复；目前本机服务运行期间可执行定时检查。

目前可以准确说是“法律案卷垂直 Agent 工作台，具备本机文件中转、离线 OCR、多 Bot 案卷协作与定时巡检”。现阶段不能称作通用 Grok Bot 的完整替代品，也不能宣称整体功能达到 95% 等同。

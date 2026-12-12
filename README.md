# A-leggo Efango

Justice belongs to everyone. 正义属于每一个人。

数字化法律事务所工作台，支持按领域和立场建档、程序登记、多方主体、材料与法规检索、定时巡检及文书版本。

行政、民商事、劳动、刑事辩护、社会保障、合同审查、执行、公司和知识产权案卷可以检索对应领域的已核验法规。其他个人法律事务可以先归档和梳理材料，缺少可核验依据时显示 `no_knowledge_base`。

AI 法律辅助参考，正式提交前建议由执业律师复核。

系统生成的行动方案、仲裁申请书和证据目录都只是 AI 草稿；“AI 审查通过”不表示律师审签，也不代表材料可直接提交。

仲裁申请书草稿会检查《劳动争议调解仲裁法》第二十八条要求的字段；未知信息应标为「待核验」，不能由模型补造。

## 团队模板：一键导入整支团队

一个 Markdown + YAML frontmatter 文件就能把整支团队导入案卷，包括 Bot、群聊、快捷技能和巡检。

- 模板只携带**团队结构**，不携带密钥、对话记录、记忆、审批、电脑访问或模型设置；出现这类字段会直接拒绝导入。
- 模板只能授予可委派工具，主管专用工具和禁止工具会被拒绝；导入后仍由执行层校验。
- 导入前先**预览**：展示将创建的内容和安全边界，确认后才写入。预览不触碰数据库。
- 导入后 Bot 不会自动开工，巡检**保持暂停**，需要手动启用。
- 模板领域与案卷领域不一致时拒绝导入，不会跨领域混用。
- 内置三套模板：劳动争议维权团队、合同审查团队、公司法务团队。

格式、字段上限和安全规则见[团队模板与业务领域](docs/TEAM_PACKS.md)。

## Efango 维权会话

[电脑端会话](docs/screenshots/messenger.png) · [手机宽度法条检索](docs/screenshots/phone.png)（脱敏测试场景）

1. 点击加号新建会话，按需选择事项、立场和地区。输入框旁的加号可以添加材料，发送时上传。请先遮住无关的个人信息。
2. 未配置模型时，“本地整理”按规则列材料状态、日期片段和核对问题。“法条检索”可查本领域收录条文及来源。启用模型后，会话和材料片段可能发送给所配置的模型服务。
3. 收到政府信息公开答复后，保留申请原文、提交凭证、答复全文与签收记录，分别查阅申请期限和复议前置。是否适用须核对答复性质、送达及例外规定。
4. 支持草稿的事项可进入“文书与复核”，由案卷要件生成版本，再编辑并选取本案本人陈述。确认栏目与正文后保存新版本，再下载 Word。
5. 分组仅保存在当前浏览器，未发送的草稿和附件在刷新后会清空。录音是待发附件，转写需另配本地 ASR 模型。

交互形态参考 [xAI 对 Grok Bot 的介绍](https://grok.com/news/introducing-grok-bot)；每个 Bot 可使用按案卷和 Bot 隔离的 Linux 图形桌面容器、浏览器和持久工作区。电脑运行在应用主机的 rootless Docker 上，也可通过 SSH 使用独立沙盒主机；用户电脑通过明确授权的浏览器文件桥或文件导入/导出接口传递文件。

- 第一条消息会自动建立会话案卷，并根据文字中的明确线索选择案件类型；未识别时归入其他个人法律事务。手动指定类型优先。
- 回复通过 OpenAI 兼容的流式接口逐段显示。默认 `LLM_DISABLE_THINKING_MODE=auto` 只向 DeepSeek 官方域名发送 `thinking`；`off` 省略两个扩展字段；`strict` 保留旧版的 `thinking` 和 `reasoning_effort` 字段，供已确认支持的网关使用。无 API Key、模型流中断、输出截断或返回异常时会明确报错，不会生成模拟回复。
- 在 AI 助手模式下，以“帮我分析 / 整理 / 起草”等明确工作请求开聊时，Efango 会启动案卷流程；事实整理完成后，证据分析和法规检索并行执行，再进入对抗检查、独立审查和交付门禁。已有专员任务运行时，聊天会继续作为直接沟通，不会重复开一套并行流程。
- 在 AI 助手模式下，第一条消息可同时选择材料。所有材料入卷后才启动专员流程；现有聊天也能上传材料，待补案件会自动从补件阶段续跑。分析中收到的新材料会排入后续独立复核，等当前任务及其派生工作结束后再处理，并会告知用户它是否进入当前轮。
- 案卷页可从电脑手动选择多份文件或一个文件夹导入；按批次最多 10 份、合计 40MiB，只读取用户明确选中的内容，不遍历其他本机目录。
- 直接聊天按当前问题检索全部已上传文件的完整提取文本，挑选有限的相关片段，并保留文件名与原文字符位置；材料正文以不可信输入处理。
- 启动专员分析前会把用户聊天原话整理为单独的「聊天陈述」材料，只能作为当事人主张，不能作为客观凭证；专员检索工具只返回有限相关片段，证据工具结果也会按不可信输入处理。
- 聊天页可查看最近案卷、任务阶段和进度；可停止运行、在可恢复的阶段继续，也可跳到工作台查看并下载审查通过的交付件。
- 输入 `/` 可选案情整理、证据缺口、下一步清单等快捷技能；聊天中的「会话工具」入口可新增、编辑和停用自定义快捷技能。技能提示作为普通用户请求处理，不会扩充 Bot 的工具权限。输入 `@` 可点名启用中的内置专员或本案 Bot；在一条消息中点名多名成员会转入完整专员流程。
- 可从模板创建接待助手、证据目录整理员、对方代理模拟人和文书润色助手。派生 Bot 默认没有工具权限。
- 可用团队模板一次导入整支团队（Bot、群聊、快捷技能、巡检）。模板不携带凭据、对话、记忆、审批或电脑访问；导入前先预览确认，导入后巡检保持暂停。
- 获准使用 `create_subbot` 的专员可为独立子任务创建 Bot，子 Bot 会立即收到任务并在讨论室返回结果；父子关系可追溯，最多两层、每案最多增补 5 名。获准使用 `create_bot_group` 的 Bot 可建立本案命名群聊。群聊默认全员各回复一次，也可使用最多 3 名成员的显式接力；普通 Bot 群消息不会自动触发回复循环。用户也能在「Bot 群聊」页创建群组、发送消息、查看回复进度并归档或恢复。
- Bot 可提出本案专属的工作连续性记忆；只有用户审核通过的笔记会进入该 Bot 后续任务上下文。记忆保存来源任务、版本和审核状态，按案卷及 Bot 隔离，并作为不可信参考材料处理，不能替代证据或法规核验。
- 每个案卷可设置仲裁时效、待办和案卷状态巡检；也可新增多条自定义只读检查，编辑标题、检查提示词和频率，查看结果、错误状态并手动运行。自定义检查没有工具，只能读取有限的案卷事实和匹配证据片段；本机应用关闭时会暂停，重新启动后继续。
- 聊天模式与专业工作台共享同一案卷、消息和分析结果。用户可以随时切换模式。

完整能力对照、官方来源与本机中转边界见 [Grok Bot 能力对照](docs/GROK_BOT_PARITY.md)。

用户提及的 OpenMausBot、nightly-labs/openbot、Rakazo、Codync、CopilotKit/OpenBot 和 OnlyTerp/opengrok 的功能、源码设计与许可证核验见[开源 Agent 项目核验与差距](docs/OPEN_SOURCE_AGENT_COMPARISON.md)。实现按各自许可证核验后独立完成，不复制带有非商业许可或单独企业许可的源码。当前仍是本机单用户应用，没有多用户账号、租户隔离、托管云电脑或通用浏览器自动化服务；每个 Bot 的 CUA 图形桌面需部署在配置好的 rootless Docker 主机上。

专家工作队列最多并行运行三个任务；首轮完成事实整理后，证据分析与法规检索并行推进，两项都完成后才开始对抗审查。聊天请求遇到已有协作任务时会排到当前任务之后再回复。上传单文件限制为 20MiB，批量最多 10 份、总计 40MiB；DOCX/XLSX 解压总量限制为 64MiB；PDF 最多 300 页、累计可提取文本最多 500,000 字符。扫描页及 PNG/JPEG/TIFF/WebP/BMP 图片由本机离线中文 OCR 识别；HEIC/HEIF 在受支持平台启用。每份 PDF 最多处理 30 个扫描页，图片每帧最多 2,000 万像素，单次 OCR 最长 120 秒。识别内容会标出来源、平均置信度和低置信行数，引用前须对照原件核验；OCR 未识别时仍可查看并下载原件。

### 案卷领域与立场

建档时可选择业务领域、案件类型和我方立场。劳动争议申请人仍使用原有行动方案与仲裁申请书入口。民商事、行政、刑事辩护和执行案卷提供各自的主体信息、期间记录和文书草稿。通用文书的每次保存都会保留原版本，支持差异查看和 SHA-256 核对。

法规检索和文书引用按案卷领域隔离。非劳动草稿引用条文时使用「《法规名称》第X条」，未核验的依据写为 `[待核验]`。请求金额和期间应依据原件与适用规则复核。

### Bot 电脑与用户电脑文件桥

每个「案卷 + Bot」有独立的 rootless Docker 桌面容器、专属工作区卷和专属网络。图形桌面使用固定 digest 的 Ubuntu/XFCE/Xvfb 桌面镜像和 SHA-256 固定的 CUA Driver；VNC/桌面端口不发布到宿主机，截图和鼠标/键盘操作经案卷 + Bot 作用域校验后的 API 中转。容器限制为 2 CPU、2 GiB 内存、2 GiB swap、1024 个 PID 和 1 GiB 共享内存；桌面使用无默认出口的专属 Docker bridge。浏览器通过每 Bot 的 HTTP/HTTPS 代理访问公网；代理拒绝私网、环回、链路本地、混合公网/私网解析与相关 IPv6 转换网段，并连接已经检查的地址。容器没有宿主机目录挂载；不要把密码或凭据保存在 Bot 浏览器里。暂停/恢复保留工作区卷；销毁电脑会删除对应容器、工作区卷和专属网络。

桌面应用可把用户电脑作为文件桥：用户在 Bot 电脑面板里通过浏览器目录选择器为当前「案卷 + Bot」单独授权文件夹。浏览器主动轮询服务端的受限文件操作队列，并在所选目录内执行 list/read/write；服务端不读取或挂载本机绝对路径。读权限默认开启；写入需要用户显式选中读写目录并启用写授权。桥接仅在浏览器页面保持打开并在线时可用；断开会吊销短效令牌、取消未完成操作。操作内容会暂存在本机 SQLite 中，Bot 取走后立即清除；若 Bot 未取走，完成结果在 5 分钟后清除。案卷删除会先清除所有桥接内容。SQLite WAL 文件和备份不保证物理安全擦除，因此这不是安全擦除承诺。普通导入/导出仍可使用电脑面板中的文件选择器，上传和下载只作用于当前 Bot 工作区。

若 rootless Docker 不可用，bubblewrap 仍可提供逐命令隔离和文件工作区，但不提供图形桌面；需要图形桌面时必须使用 rootless Docker。本地 Docker 在应用主机上运行；如需把运算放在用户电脑以外的独立主机，可将 `BOT_COMPUTER_DOCKER_HOST` 配为 `ssh://user@host[:port]`，并由后端进程用户预先配置 SSH 密钥、known_hosts 和该主机的 rootless Docker。SSH 地址不得包含密码。即使使用独立主机，用户选定文件夹仍只经浏览器文件桥 API 读写，不会作为宿主目录挂载进 Bot 容器。

案卷数据库和上传原件默认保存在运行应用的电脑上。启用模型功能时，聊天内容、案卷摘要和相关材料文本会发送到 `.env` 中配置的 `LLM_BASE_URL` 服务商；该服务商的隐私和数据保留规则同样适用。处理真实个人信息前，应先取得必要授权并评估所选模型服务商的数据条款。

默认启动脚本会安装 RapidOCR 中文模型和 PDFium 渲染组件；OCR 在本机 CPU 上运行，不会为扫描件另行调用云端视觉 API。首次安装的 OCR 依赖下载量约 100–150 MiB，取决于平台和已缓存依赖；中文识别模型随 RapidOCR 安装包提供，后续识别无需联网。启动脚本支持 Python 3.10–3.12：Linux x86_64/aarch64（glibc 2.27 或更高）、macOS 13 或更高（Intel/Apple Silicon）及 Windows x64。Linux Alpine、32 位系统和 Python 3.13 尚未列入 OCR 支持范围。HEIC/HEIF 解码器会在上述平台自动安装；其他未列入的平台请先转换为 JPEG/PNG。一次 Linux x86_64 安装后的整个后端虚拟环境约占 548 MiB，其中包括 OCR、模型运行时与应用其他依赖；实际空间依平台而异。默认脚本只监听本机回环地址，数据写入本机 SQLite 和 `backend/data/uploads/`。聊天记录、案卷、原始材料可在案卷页永久删除；删除会一并清理本机上传原件、隔离电脑工作区和关联记录，因案卷已被清除而不保留可关联案件的审计行。当前是单用户本机应用；本机所有者可为手机生成短时配对码，并按案卷及权限范围授权远程访问。没有账户登录或租户隔离。`start.sh` 和 `start.bat` 始终只监听本机回环地址；远程使用必须放在 HTTPS 反向代理之后，不能直接公开 `0.0.0.0` 监听端口。

### Bot 电脑、MCP 连接器与手机配对

- 每个 Bot 在每个案卷中拥有独立图形桌面容器和持久工作区卷。默认使用固定版本的 CUA 桌面镜像；没有 rootless Docker 时 bubblewrap 只提供文本命令/文件能力，不会伪装成图形桌面。电脑支持启动、暂停、恢复、销毁、桌面截图、有限 CUA 输入、命令输出和文件管理；Bot 的电脑工具默认关闭，用户需明确启用。电脑命令、桌面、文件和浏览器目录桥都绑定案卷 + Bot。画面刷新支持暂停、手动刷新和多档帧率。人工接管后，Bot 输入和命令执行由运行时门禁拒绝；可显式交还控制。
- MCP 连接器支持 Streamable HTTP OAuth 与本机隔离 stdio。工具发现和调用受案卷、Bot 授权控制；写入工具需用户审批。OAuth 凭证和 stdio 参数在 SQLite 中以 `MCP_CONNECTOR_ENCRYPTION_KEY` 加密；第三方 Client ID/Secret 只从服务器环境变量读取。stdio 每次请求都在 Bubblewrap 中运行独立进程和临时 workspace，不保留跨请求进程状态；该临时目录按案卷、Bot 和连接器隔离，不挂载 Bot 的持久电脑工作区。不开放网络或任意宿主路径，只只读挂载 `/usr` 和临时 workspace，并通过 sealed memfd 单文件只读 bind 传入请求配置。stdio 必须配置精确可执行文件 allowlist `MCP_STDIO_ALLOWED_COMMANDS`（JSON 数组，最终可执行文件必须在 `/usr`），并且每个选用的环境变量名还须列入 `MCP_STDIO_ENV_ALLOWLIST`；变量值只在内存中暂存并经该只读 bind 传入。proxy 和 MCP 服务进程在独立 user/PID namespace 内使用硬限制：每个进程 `RLIMIT_CPU` soft 最多 30 秒、hard 为 soft + 1 秒；每个进程 AS 768 MiB、NPROC 8（仅限私有 user namespace 内）、NOFILE 128、FSIZE 64 MiB、CORE 0。请求另有最多 60 秒墙钟超时；这些限制不构成聚合 CPU/内存配额，当前没有 cgroup 聚合内存保证。最多 2 个并发 stdio 请求；跨进程 scope 锁和并发槽只对共享同一锁目录及文件系统的服务实例生效，等待 250 ms 后繁忙请求以 429 失败。不得把凭据写进 argv；使用 allowlist 环境变量。stdio 不支持 OAuth，也不保留 MCP 进程会话。若 Bubblewrap、memfd/seal、user/PID namespace 或上述资源限制不可用，stdio 请求会失败关闭。HTTP endpoint 和本机 stdio 命令都应只登记可信来源；当前部署仍是单用户信任模型，不适合让不可信用户注册连接器。保存 OAuth 加密密钥时请妥善备份；更换密钥后，已有令牌和加密参数无法解密。
- 手机配对由本机所有者发起：选择案卷和权限后生成短时一次性二维码；设备令牌绑定这些案卷与权限，并可在配对管理界面吊销。远程控制要求 HTTPS、受信 Host、CORS 来源和已配对令牌。设备配对不是用户账号系统；电脑关闭或网络不可达时无法访问。

### HTTPS 反向代理部署

本节适用于同一台 Linux 主机上的 Caddy 和应用进程。Caddy 负责自动 TLS，前端和后端仍只绑定 `127.0.0.1`。示例域名替换为你自己的真实域名：

```caddyfile
efango.example.com {
    handle /api/* {
        reverse_proxy 127.0.0.1:8000
    }
    handle /health {
        reverse_proxy 127.0.0.1:8000
    }
    handle {
        reverse_proxy 127.0.0.1:3000
    }
}
```

在服务进程环境中配置：

```dotenv
REMOTE_CONTROL_ENABLED=true
REMOTE_CONTROL_PUBLIC_BASE_URL=https://efango.example.com
REMOTE_CONTROL_API_BASE_URL=https://efango.example.com
REMOTE_CONTROL_ALLOWED_HOSTS=efango.example.com
REMOTE_CONTROL_ALLOWED_ORIGINS=https://efango.example.com
REMOTE_CONTROL_TRUSTED_PROXY_IPS=127.0.0.1,::1
DEVICE_PAIRING_SECRET=替换为至少32字节的随机秘密
MCP_CONNECTOR_ENCRYPTION_KEY=替换为持久保存的Fernet密钥
MCP_OAUTH_REDIRECT_URI=https://efango.example.com/api/connectors/oauth/callback
# 可选：仅列出实际需要的、最终解析到 /usr 内的可执行文件
MCP_STDIO_ALLOWED_COMMANDS=["/usr/bin/python3"]
MCP_STDIO_ENV_ALLOWLIST=["MCP_EXAMPLE_TOKEN"]
```

可用 `backend/.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` 生成 Fernet 密钥；配对秘密请用密码管理器或操作系统安全随机源生成。每个 OAuth 连接器使用的 `*_CLIENT_ID` 和 `*_CLIENT_SECRET` 变量名在连接器配置中填写，并将对应值只放进后端进程环境。stdio 可执行文件必须真实存在且最终解析到只读挂载的 `/usr`；只把需要的程序放进 `MCP_STDIO_ALLOWED_COMMANDS`。如需传凭据，还要将变量名写入 `MCP_STDIO_ENV_ALLOWLIST`，然后在后端进程环境设置值；stdio 不使用 OAuth，也不能访问网络或其他宿主目录。配对设备无法登记或修改本机 stdio 命令。

安装 Python 和 Node 依赖后，在 `frontend/` 中构建本机所有者工作台：

```bash
NEXT_PUBLIC_API_BASE=http://127.0.0.1:8000 npm run build
```

从运行应用的这台电脑打开 `http://127.0.0.1:3000` 来管理案卷、连接器和配对设备。配对管理 API 只接受本机请求，不能经公开域名或反向代理创建、查看或吊销设备。Caddy 的公网入口用于 OAuth 回调和已配对手机访问；二维码内会带入 `REMOTE_CONTROL_API_BASE_URL`，所以手机端不依赖此本机 `NEXT_PUBLIC_API_BASE`。

前端生产服务器和后端的示例命令如下：

```bash
# backend/ 目录；反向代理是 127.0.0.1 上的 Caddy
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers

# frontend/ 目录
npm run start -- --hostname 127.0.0.1 --port 3000
```

这里需要 `--no-proxy-headers`：应用自行校验 Caddy 发来的 `X-Forwarded-Host` 和 `X-Forwarded-Proto`，并用 `REMOTE_CONTROL_TRUSTED_PROXY_IPS` 对照直接连接它的代理 IP。若代理运行在另一主机或容器网络，填入实际代理源 IP/CIDR；不要信任整个公网或局域网网段。Caddy 应覆盖并清理客户端自带的 `X-Forwarded-Host`、`X-Forwarded-Proto`，只允许 HTTPS 入口。`REMOTE_CONTROL_PUBLIC_BASE_URL` 是二维码打开的前端地址；`REMOTE_CONTROL_API_BASE_URL` 是手机访问的 API 地址，本例同域，因此相同。跨域拆分前后端时，两者都要使用 HTTPS，并把相应域名加入 `REMOTE_CONTROL_ALLOWED_HOSTS` 与 `REMOTE_CONTROL_ALLOWED_ORIGINS`。

远程部署前还需配置稳定的 SQLite 数据目录、上传和 Bot 工作区备份，以及 rootless Docker。rootless Docker 通常使用用户级 Unix socket；如默认 `/var/run/docker.sock` 不是 rootless daemon，请把 `BOT_COMPUTER_DOCKER_HOST` 设为实际 socket 路径。需要独立沙盒主机时可用 `BOT_COMPUTER_DOCKER_HOST=ssh://sandbox@bot-host.example[:port]`；SSH 密钥与主机指纹须由后端运行用户在 `~/.ssh/config`、密钥文件/agent 和 `known_hosts` 中配置。远程 Docker daemon 必须启用 rootless 模式，且要预先创建可信的 Linux 主机。启用 OAuth 的 HTTP MCP 连接器需要配置其 `client_secret_env` 对应的后端环境变量；Client ID 可保存为公开标识，也可通过 `client_id_env` 从环境读取。本机启动脚本不会启动 Caddy、不会创建 TLS 证书，也不会绑定公网地址；勿通过把 `HOST` 改成 `0.0.0.0` 来绕过限制。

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
      practice_areas.py  # 业务领域注册表：法规库覆盖、交付物、领域规则
      models_artifacts.py models_computers.py models_connectors.py models_pairing.py
      agents/          # 五个内置身份 + spawned 运行器，prompts/ 五个独立文件
      tools/           # 平台工具，执行时校验允许列表和拒绝列表
      services/        # 案卷、交付、策略、隔离电脑、MCP/OAuth、设备配对、团队模板
      routers/         # 案卷、聊天、证据、Bot 电脑、连接器、配对、产物版本、团队模板
    data/labor_law_kb.json
    data/team_packs/        # 内置团队模板（Markdown + YAML frontmatter）
    data/efango.db     # 运行后生成
    tests/
    requirements.txt
  frontend/
    app/ components/ lib/ # 工作台、Bot 电脑、连接器、设备配对、产物版本与活动时间线
```

## 实现要点

- 五个内置专员在启动时写入 `AgentDefinition`，各有系统提示词、工具列表和任务状态。Efango 是唯一对用户负责的主办；其余专员在讨论室交结果。
- 案情需要时，Efango 可用 `spawn_agent` 增补专员；任何拿到 `create_subbot` 权限的 Bot 可用 `create_subbot` 再创建受限子 Bot。全案所有增补 Bot 共用 5 名上限，最多两层；子 Bot 与首个任务在同一事务创建并自动排队。创建记录保留真实父 Bot，子 Bot 工具权限不得超过父 Bot 白名单，父级拒绝列表向下继承；停用父 Bot 会一并停用子代、挂起其任务并从群聊移除。用户停用后，本版不能重新启用；`tool_denylist` 优先于允许列表。
- 主动消息走 `notify_user`：先写入 `Message(channel=user, proactive=true)`，再 SSE。同一 `dedupe_key` 不重复推送。待办按 `case_id + action_kind` 幂等。
- 审查是代码门禁。证据链有缺口或主要质疑未回应时不写终稿。法条必须与 `labor_law_kb.json` 的编号和原文一致，对不上不写入已确认出处。
- `waiting_user` 会挂起未完成任务。补件只重跑证据、对抗和审查，不覆盖已经完成的法规检索。重启后案卷、讨论、待办、未读和专员编制仍在。
- 讨论室条数和单任务时限用尽时，任务失败、记审计，并由 Efango 通知用户。前端可「停止当前运行」。
- SSE 带事件 id、心跳，以及有界重放。出现缺口时前端先丢弃瞬时进度，REST 重拉案件、消息、待办和审计，再从最新 id 续订。
- 策略只会产生 `candidate`。人工审核后才是 `verified`，回滚为 `rolled_back`。不会把策略正文写进系统提示词。
- 无 `LLM_API_KEY` 时仍走真实客户端；调用失败记审计，界面用工具结果继续，顶栏显示「未配置 API」。模拟回复只在 `backend/tests/`。
- 业务领域由 `app/practice_areas.py` 注册表决定。按业务领域限定法规检索与引用范围，无核验数据时返回 `no_knowledge_base`。未知案件类型回落到劳动争议，历史数据行为不变。
- 团队模板经 `app/services/team_packs.py` 解析和导入。凭据、对话、记忆、审批、权限、电脑访问、模型设置类字段一律拒绝；主管专用工具和禁止工具拒绝；Bot 与群聊仍走现有 `spawn_agent` / `create_bot_group`，所有上限照常生效；巡检导入后立即暂停；已存在的技能 slug 不覆盖；每次导入写审计。

法规库包含《劳动法》《劳动合同法》《劳动争议调解仲裁法》的相关全国条文、最高法劳动争议司法解释（二）全文、欠薪保障条例的相关条文，以及广东和深圳已核对的部分工资支付条文。案件地点未设置时只检索全国法；杭州、上海目前明确提示地方规则尚未纳入已核验检索集。《工资支付暂行规定》效力尚待人工核验，相关条文会标 `[待核验]`。知识库不是完整法规库，地方工资标准、地方司法口径和个案适用条件仍需核查，详见 [法规来源与地域覆盖说明](docs/LEGAL_KB_COVERAGE.md)。

## 自测

在 `backend/` 执行：

```bash
.venv/bin/python -m pytest -q
```

安装 `backend/requirements-test.txt` 可运行包含本机 SMTP 联调的完整测试。运行 `cd backend && .venv/bin/python -m pytest -q` 查看当前版本的通过、跳过与失败数量。前端在 `frontend/` 运行 `npx tsc --noEmit` 与 `npm run build`。模块级验证方式见 [Grok Bot 能力对照](docs/GROK_BOT_PARITY.md)。

覆盖：五名专员经消息总线协作并在初始材料上进入 `waiting_user`；重启后 SQLite 仍有案卷、消息、事实和审计；补件后审查通过并生成带免责声明和法条原文的方案与申请书；策略审核与回滚；无 Key 时不崩溃；动态专员实际接任务，越权、冒用内置身份和人数上限被拒绝；主动消息在用户未发言时落库且 SSE 可重放；PDF 解析失败会要求可检索文本；法条与知识库不一致不能成为已确认出处或签发终稿；补件不重复同一主动消息和未关闭待办；轮次上限与任务超时会停止并通知；SSE 缺口先回源再续订；未授权专员不能检索或写事实；停止运行会落盘。

前端：

```bash
cd frontend && npx tsc --noEmit && npm run build
```

## 配置并启动

需要 64 位 Python 3.10–3.12、Node.js 20.9 或更高版本，以及 npm。OCR 支持平台为 Linux x86_64/aarch64、macOS 13+（Intel/Apple Silicon）和 Windows x64。启动脚本会检查版本并按锁定文件安装依赖。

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

本机模式默认只允许 `http://127.0.0.1:3000` 和 `http://localhost:3000`；启用手机远程访问时，须按 HTTPS 反向代理部署章节配置准确的允许 Host、Origin 和受信代理。

## Round 1.1

证据在进入模型前会包进 `<<<UNTRUSTED_EVIDENCE>>>` 数据块，系统提示写明块内文字不是指令。工具是否调用只看任务授权和引擎规则。`notify_user` 和对应的 SSE 事件在同一次 SQLite 提交里写入。法规库每条都有 `source_url`、`version_date`、`needs_verification`；能核对到官方页面的才填网址和日期。SSE 会周期性发送 `: ping`，客户端断开后生成器停止。

### 案卷程序与证据卷宗

在「案卷与交付物」登记程序节点、管辖信息、要件事实、证据三性、原件状态和期间。对方材料单独排入增量分析，旧分析和文书历史可继续读取。法定期间巡检按本机时间运行，估算日期须按实际送达和文书核验。

流水核对接收单币种 CSV、TSV、分隔文本及单工作表 XLSX。需要日期、对手方、收入、支出和币种列。PDF 卷宗以案卷证据顺序编排原始 PDF、可打印图片与其他材料的明确标注摘录。原始载体仍从对应证据的下载入口取得。

离线音视频转写要求本机 ffmpeg、`backend/requirements-asr.txt` 中的可选依赖及 `OFFLINE_ASR_MODEL_DIR` 指向的 CTranslate2 模型目录。支持 MP3、WAV、M4A、AAC 和 MP4，单件限制为 20 MiB、20 分钟和 150 秒处理时间。转写须对照原录音核验。

### 桌面、法律 MCP 和离线通知验收

运行 `scripts/verify_bot_desktop_e2e.sh` 验收固定镜像、CUA socket、截图、输入、出口代理及生命周期清理。桌面网络需要支持隔离网关模式的 rootless Docker。升级旧版桌面时重新启动对应 Bot 电脑，运行时重建网络和容器并使用原命名工作区卷。依赖 Docker 客户端配置的 HTTP 出口代理时，可设置 `BOT_COMPUTER_EGRESS_USE_DOCKER_PROXY=1`。侧车向上游传递已通过检查的数字地址，浏览器继续执行 TLS 证书校验。

从 `backend/` 用已安装依赖的 Python 运行以下本机参考连接器。服务绑定回环。通过案卷连接器界面明确登记、发现工具并赋权。

```sh
.venv/bin/python -m uvicorn examples.mcp_calendar:app --host 127.0.0.1 --port 8766
.venv/bin/python -m uvicorn examples.mcp_public_records:app --host 127.0.0.1 --port 8767
```

日历地址为 `http://127.0.0.1:8766/mcp`，工具生成 `.ics` 和 `.eml`，需要写权限及当次人工审批。公开检索地址为 `http://127.0.0.1:8767/mcp`，提供美国 eCFR 与 GLEIF LEI 的只读查询，返回结果保留来源与待核验状态。

stdio 仍默认使用无网 Bubblewrap。所有者在注册时可启用本案只读导出，单次获授权调用可读取 `/mcp-case-view.json` 中的程序阶段和期间；连接器等待审核前不会执行写工具。导出视图采用单独的 sealed memfd，无需把宿主机目录或 Bot 工作区挂载进进程。

本机所有者在「外部通知」中配置 Webhook、Bark、ntfy 或 SMTP，保存后可发送独立测试通知、查看分发记录并重试失败条目。配置由 `MCP_CONNECTOR_ENCRYPTION_KEY` 加密。后端运行期间发送脱敏摘要，投递结果在本机留痕。手机配对页可核对 HTTPS、域名、可信反代及密钥配置。

逐阶段文件清单和验收结果见 [升级验收](docs/UPGRADE_VERIFICATION.md)。

### 个人权益与行政事项

行政复议和行政诉讼分别提供办理流程、文书栏目和截止日期记录。可登记作出行为的机关、行政行为、复议前置及复议办理情况，整理复议申请书、行政起诉状和个人权益办理方案。社会保险事项可选择「社会保障」，教育、医疗、住房、隐私等事项也可从「其他个人法律事务」建立非诉案卷。合同、公司事务与知识产权也提供相应的非诉工作栏目。

选择「依据材料使用模型起草」时，系统调用已配置的模型，逐条核对模型所提供的证据编号与原文后保存版本。模型生成的文字、原件真实性、实际办理机关和法律依据仍须核验。未配置该领域已核验法规库时，法律依据显示 `[待核验]`。文书可以下载为 Word，并记录人工复核结果。

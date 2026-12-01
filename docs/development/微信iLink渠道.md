# 微信 iLink 渠道

状态：**已实现第一期**。后端直接调用腾讯公开的 iLink Bot HTTP 协议，不经过 OpenClaw gateway。只做员工自己的一对一会话，不做群聊、媒体和他人代绑。

协议对照的是 `openclaw-weixin` 主线文档 `docs/protocol_zh_CN.md`、`src/api/api.ts`、`src/monitor/monitor.ts`、`src/api/session-guard.ts`，以及 `package.json` 里的插件版本 `3.0.0-beta-0`（2026-11 读取）。下面凡是没有在真实 iLink 上跑过的行为，都单独标出。

## 已实现

- 工作台侧栏的「通讯通道」进入目录页 `/channels`。目录中的「管理微信」进入 `/channels/wechat`。飞书、钉钉和官方 QQ 机器人已接入，说明见 [企业 IM 渠道](企业IM渠道.md)。现有 QQ 邮箱仍在「能力中心 → 插件」管理，和 QQ 机器人不是同一个连接。

- 登录用户在 `/channels/wechat` 取码、轮询、查看和解绑。iLink 返回的 `qrcode_img_content` 是待编码的登录链接，不是图片地址；前端在本地生成二维码，并保留「在浏览器打开」作为失败降级。扫码确认后，iLink 账号绑定到该系统用户，初始空间是当时选中的工作空间。`bot_token` 使用本部署的 Fernet 密钥加密。
- 绑定状态使用串行轮询：上一次请求完成后再等待 2 秒发起下一次，避免慢请求重叠。网页取码超时为 20 秒，状态轮询超时为 15 秒，均覆盖后端访问 iLink 的最长等待时间。
- `ChannelRuntime` 在拥有问答 advisory lock 的同一进程里，按账号再拿一把锁（`782341920` + 账号散列）做 `getUpdates` 长轮询。这样审批等待能唤醒本进程的 `ApprovalBroker`。
- 入站文本进入该用户当前空间的固定对话，并调用现有问答运行。生成过程中发 typing。超过 `EA_CHANNEL_PROGRESS_AFTER_SECONDS`（默认 10 秒）时，第一条进度附带可实时查看正文的工作台对话链接，后续相同进度沿用原节流机制。链接携带公开的对话和空间标识，登录后回到原对话，服务端继续校验成员资格和对话归属。
- 微信直接回复和定时结果都将 Markdown 转为纯文本后按顺序发送全文。超出 `EA_ILINK_MESSAGE_CHUNK_CHARACTERS`（默认 1800 字符）时，优先在接近上限的换行处分段。能放进单条消息的链接会保留在同一条消息内。所有分段都发送成功才记录本次投递成功。某段失败时记录失败并停止发送剩余分段，完整正文可在网页对话中打开。其他渠道的直接回复仍使用 `EA_CHANNEL_REPLY_PREVIEW_CHARACTERS` 控制预览长度。
- 指令：`/new` 新对话，`/ws <slug>` 切换空间（必须是有效成员），`/agent` 列出或切换 Agent，`/help` 查看说明。扫码确认时还没有 `context_token`，欢迎说明在用户第一条微信消息时发出。
- 写操作审批会在 24 小时窗口内推送工具名和参数预览。`write` 可以回复 `同意 CODE` / `拒绝 CODE 原因`；只有一项时也可以只回复 `同意`、`1`、`拒绝` 或 `2`（可带原因）。多项时列出确认码。`delete` 和 `external` 只在网页确认，微信里不会代为决定。
- 普通网页问答的成功或失败结果仅保留在网页，不自动转发到微信；微信入站问答由原消息处理链路回复。Cron `schedule_` / 手动 `manual_` 只有对应定时任务显式开启 `push_to_wechat` 才推送；任务级关闭不是投递错误。窗口外不发送并在 `channel_messages` 记下原因。绑定页显示「推送可用至 …」或「推送已暂停」，并列出这些未推送记录。窗口剩余不足 `EA_CHANNEL_WINDOW_REMINDER_HOURS`（默认 2 小时）时，每个窗口提醒一次「回复任意内容可继续接收推送」。网页里的回答始终保留。
- 定时结果发送成功后，微信后续入站会切到该任务的固定 Web 对话，避免结果在原对话、回复却落到独立“微信对话”。只有实际发送成功才切换；失败、窗口外或任务关闭时保持原上下文。多条任务连续推送时，以最后一条成功推送为当前上下文，`/new` 可重新开始普通微信对话。
- `getUpdates` 的 `ret` 或 `errcode` 为 `-14` 时，该账号暂停 `EA_ILINK_SESSION_PAUSE_SECONDS`（默认 3600 秒）后再轮询。这是当前官方 `monitor.ts` + `session-guard.ts` 的行为。

## 配置

见 `backend/.env.example` 的 `EA_CHANNEL_*` 和 `EA_ILINK_*`。API 镜像用 `EA_CHANNEL_TOKEN_KEY_FILE` 指定持久密钥文件，Compose 的 `api_home` 卷保存该文件。已安装的 Compose 可通过应用镜像升级获得此能力。启用渠道且没有已有微信绑定时，API 在密钥文件缺失时原子生成。显式 `EA_CHANNEL_TOKEN_KEY` 优先，适用于保留原来手动设置的密钥。本地开发可继续在 `backend/.env` 手动配置。

数据库已有绑定但密钥缺失时，绑定接口返回 `CHANNEL_NOT_CONFIGURED`，轮询保持关闭。迁移时须恢复原密钥文件或提供原 `EA_CHANNEL_TOKEN_KEY`，已有密文才能继续使用。

`EA_ILINK_CHANNEL_VERSION` 默认 `3.0.0/enterprise-agent-0.1.0`。协议要求前三段是 openclaw-weixin 插件版本，本系统版本放在 `/` 后面。`iLink-App-ClientVersion` 只编码前三段，`3.0.0` 为十进制 `196608`。插件版本升级后要一起改这个配置。

## 数据

渠道表迁移为 `0016`、`0017`。定时任务微信开关由迁移 `0019` 增加。迁移 `0029` 把渠道类型扩展到飞书、钉钉和 QQ，并把微信开关同步进 `push_channels`。当前就绪检查 `schema_version=29`。

- `channel_accounts`：用户、当前空间、bot id、user id、baseurl、token 密文、游标、状态、暂停到何时。同一用户同时只能有一条未解绑记录。
- `channel_bind_sessions`：扫码完成前的二维码。
- `channel_peers`：每个空间一条对端记录，保存当前对话、最近 `context_token` 和最近入站时间。
- `channel_messages`：入站按 `message_id` 去重，出站记录发送、失败或跳过原因。只存 500 字摘录。没有 `message_id` 时用发送者、时间、序号、正文等字段做稳定摘要，同一页重放不会再开一次运行，不同正文仍然分开。游标在本批消息都处理完之后才保存。
- `channel_approval_codes`：微信短确认码。

## 尚未在真实 iLink 上验证

- 超过 24 小时后发送是否真的被静默丢弃、且不返回错误。这是 weilink 文档和官方说明里的平台限制，本仓库用本地入站时间提前拦住，没有对生产环境发过包。
- `message_state=1` 的流式增量之后，服务端会不会用同一个 `message_id` 再推一条完成态。实现上忽略状态 1，完成态才去重；若服务端只推一次且状态就是 1，这条消息会被跳过。
- 腾讯公开的 iLink 协议提供 `sendTyping` 和 `sendMessage`。当前项目使用已验证的完成态发送方式，生成中的正文通过工作台链接查看。 [腾讯 iLink 协议](https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md)
- 没有 `context_token` 时 `sendMessage` 是否被接受。官方客户端会警告后继续发送，但不能证明服务端接受。主动推送在缺少 token 时直接不发。
- `-14` 暂停一小时后是否必须先 `notifyStart` 才能恢复。当前官方主线仍是暂停一小时；曾有 PR 建议先 `notifyStart` 再短退避，那次修改没有体现在本次读到的 `monitor.ts` 里。本实现在开始和停止轮询时调用 `notifyStart` / `notifyStop`，暂停到期后直接重新 `getUpdates`。
- 发送成功（`ret=0`）但手机收不到的情况。协议和社区问题都提到过，本渠道只根据返回码记账。
- 实名代绑、PIN、`scaned_but_redirect` 的真实跳转主机。代码按文档处理了重定向和数字验证码，但默认走本人绑定，没有 `bot_spam_ticket`。
- 群消息、图片、文件和语音文件本身。带 `group_id` 的消息只记账跳过。语音转写文本会当成文字。

## 不做

- OpenClaw gateway、群聊、媒体上传下载、一人绑定多个微信、管理员代他人绑定。

# 云浏览器运行器

运行器由 Sequence 后端在私有网络调用。每次打开会话启动一个独立 Chromium 进程。后端授权用户可查看画面并接管登录，读操作从任务页面提取概览或指定的可见列。截图、浏览器输入和登录状态均不写入运行器访问日志。

## 配置

| 环境变量 | 说明 |
| --- | --- |
| `BROWSER_RUNNER_TOKEN` | 必填。与后端相同的私有调用令牌，发送于 `Authorization: Bearer …` |
| `BROWSER_ALLOWED_ORIGIN` | 必填。唯一允许的 HTTP(S) 站点源，包含协议、域名和可选端口 |
| `BROWSER_BIND_HOST` / `BROWSER_PORT` | 本地默认绑定 `127.0.0.1:8080`。容器内绑定 `0.0.0.0:8080` |
| `BROWSER_MAX_SESSIONS` | 最大并行会话数，默认 4，允许 1 至 20 |
| `BROWSER_IDLE_SECONDS` | 会话空闲回收时间，默认 900 秒，允许 1 至 3600。活跃画面请求也会更新空闲计时 |
| `BROWSER_ACCOUNT_SELECTOR` | 用于确认登录的可见 DOM 元素。默认 `[data-sequence-account]`，由排程页面写入已验证账号 |
| `BROWSER_LOGIN_PATH` / `BROWSER_LOGIN_PAGE` | 分别默认为 `/api/auth/login` 和 `/login`。前者允许登录 POST，后者也支持 `/#/login` 等单页应用的哈希路由 |
| `BROWSER_LOGIN_SUCCESS_PATH` | 可选。部署方确认的同源登录后落地路径。仍需在业务页验证登录标记 |
| `BROWSER_QUERY_POST_PATHS` | 可选。用逗号分隔的同源只读查询 POST 路径，须由部署方核对，不支持通配 |
| `BROWSER_CHROMIUM_EXECUTABLE` | 本机开发可指定已安装的 Chromium、Chrome 或 Edge 可执行文件 |
| `BROWSER_CHROMIUM_SANDBOX` | 默认为 `1`。隔离的本机验证环境可显式设为 `0`，部署启用沙箱 |
| `BROWSER_USE_ENABLED` | 独立运行默认 `0`。浏览器覆盖配置默认启用。为 `1` 时，多步操作通过 Browser Use 1.0.9 绑定同一 Chromium 主标签页 |

运行器由一个 Uvicorn 进程管理会话。重启运行器会关闭所有活跃会话。需要保留登录时，后端单独加密保存通过 `/state` 获取的状态。只导出站点适用的 Cookie、同源 LocalStorage 和 `ea-session-slot`。恢复时仍需站点验证登录有效性。

## 私有部署

从本目录构建镜像。镜像使用 Playwright Python 基础镜像中的 Chromium，并以 `pwuser` 运行。后端通过容器网络访问 `http://browser-runner:8080`。Compose 服务启用 `init: true`，为 Chromium 分配充足的共享内存，可配置 `shm_size: 256mb`。使用 `security_opt: [seccomp=/path/to/seccomp_profile.json]` 启用允许 Chromium 用户命名空间的配置，并确保宿主内核允许相应的用户命名空间。服务部署在可访问目标站点的私有网络，避免配置端口发布或公开反代。目标站点使用 HTTPS 时，Chromium 和登录请求保留证书校验。 [Playwright Docker 部署文档](https://playwright.dev/python/docs/docker) · [同版本 seccomp 配置](https://github.com/microsoft/playwright/blob/v1.60.0/utils/docker/seccomp_profile.json)

Chromium 的 HTTP 请求和 HTTPS CONNECT 均经过进程内的固定站点代理。页面出站请求只允许配置的源。默认只放行同源登录 POST，采用 POST 的报表需要由部署方逐个配置和确认只读查询接口。登录和查询 POST 直接返回响应。离站导航被阻断，Service Worker、浏览器下载和 WebSocket 均禁用。固定站点上的承载网页和后端接口由试点部署方管理。

## 内部 API

所有响应均包含 `Cache-Control: no-store`。错误 JSON 含 `code` 和 `detail`。收到 `login_required` 时可继续在画面上完成登录。图片使用 1280 × 800 的 Chromium 视口。

| 请求 | 请求体 | 成功响应 |
| --- | --- | --- |
| `POST /sessions` | `{id, url, storage_state?}`，会话 ID 为 UUID | `{url, title}` |
| `GET /sessions/{id}/frame` |  | `image/jpeg` |
| `POST /sessions/{id}/input` | `{kind:"click", x, y}`、`{kind:"key", key}` 或 `{kind:"text", text}`，点击坐标在 0 到 1 之间 | `{url, title}` |
| `POST /sessions/{id}/read` | `{columns: string[]}`，列名需与可见表头精确匹配 | `{url, title, account, columns, rows}` |
| `POST /sessions/{id}/overview` | 无 | `{url, title, text, table_headers, truncated}` |
| `POST /sessions/{id}/ready` | `{initial?: boolean}` | `{ready: true}`。确认原标签已登录并可恢复任务 |
| `POST /sessions/{id}/workflow` | `{initial?, step_id?, action?}`。动作需要步骤 UUID 和控件标签，筛选还需要值 | `{url, document_url, title, controls, tables, step_issue}` |
| `GET /sessions/{id}/state` |  | `{storage_state}` |
| `DELETE /sessions/{id}` |  | HTTP 204 |

登录页允许用户在当前页面完成登录。登录成功后如果站点跳转到聊天页，运行器在读取页面或导出登录状态时会用同一标签页返回初始目标。读列支持 Sequence 的排程卡片标记和原生表格，按指定顺序返回列，每次最多 20 列、100 行、单元格 500 字和总计 20,000 字。页面无唯一匹配或超过限制时返回错误。

登录探测和读取以 `login_required` 表示仍需认证，以 `permission_denied` 表示站点拒绝访问。`page_connection_failed` 表示无法连接业务站点，`page_load_timeout` 表示页面加载或操作超时。错误响应只包含稳定的类别和提示。

概览读取已登录的目标页面，要求路径、查询参数和片段匹配任务地址。私有回执携带完整地址供后端再次核验。地址最长 2048 字符，超出时返回 `overview_url_limit`。标题、正文或表头超出上限时以 `truncated` 标记，限制为标题 240 字符、正文 8000 字符、最多 10 个表格且每个最多 20 个表头，每个表头 80 字符，所有表头合计 4000 字符。

启用 Browser Use 后，原本负责展现画面与人工登录的运行器继续持有 Chromium。启动会话时为该独立档案分配随机回环调试端口，接管步骤以 Playwright 当前主标签的 CDP 目标 ID 绑定 Browser Use 观察和控制。序列模型仅提交固定动作的数据，Browser Use 进程执行仓库内同步的页面脚本。关闭会话时一并回收连接、浏览器和临时档案。镜像关闭 Browser Use 自动登录及遥测。

## 本机验证

运行 `python -m pip install -r requirements.txt` 后，可执行 `python -m playwright install chromium` 安装浏览器，或使用 `BROWSER_CHROMIUM_EXECUTABLE` 指向本机 Chrome。配置站点和令牌后，以 `python server.py` 启动服务。

安装 `pytest` 和 `httpx` 后运行 `python -m pytest`。用例启动回环测试站点和真实 Chromium 进程，验证人工输入、画面、登录后跳转、会话恢复、列精确匹配、出站约束和会话回收。

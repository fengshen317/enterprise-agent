# Docker Compose 服务器部署

在 Linux 服务器上运行 Caddy、FastAPI 和 PostgreSQL 16。Caddy 对外提供 Vue 页面和同源 `/api`。仓库的基础编排保留 RAGFlow 兼容部署。风生按[一次安装自动发布入口](#一次安装自动发布入口)启用后续发布，由流水线切换 MinIO 和 Qdrant，并保留旧服务的持久化数据供恢复。

## 首次部署

1. 在服务器仓库根目录把 `.env.example` 复制成 `.env`，填写 `EA_DEPLOY_DOMAIN`。 [服务器准备](#服务器准备) · [环境配置](#环境配置)
2. 启动服务。

   ```bash
   docker compose up -d
   ```

3. 打开 `https://你的域名/login`，按页面提示创建管理员。填写 `.env` 中预设的部署口令，或[读取自动生成的口令](#读取一次性部署口令)。创建完成后登录，从「API 配置」设置模型。

首次启动会构建缺少的应用镜像、生成并保存两组独立的服务密码、迁移数据库并初始化内置 RAGFlow，可能需要几分钟。已有账号的部署直接登录。

## 服务器准备

- 安装 Docker Engine 28 或以上版本和 Docker Compose 2.26.1 或以上版本。
- 内置 RAGFlow 建议至少 4 核 CPU、16 GB 内存、50 GB 可用磁盘空间。检查 `sysctl vm.max_map_count`，低于 262144 时调高并持久化。 [RAGFlow v1.0.0 部署要求](https://github.com/infiniflow/ragflow/blob/v1.0.0/docker/README.md)
- 将域名解析到服务器并开放公网 TCP 80 和 443，供 Caddy 自动签发 HTTPS 证书。 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https)

## 环境配置

在仓库根目录复制环境模板。

```bash
cp -n .env.example .env
chmod 600 .env
```

在 `.env` 填写 `EA_DEPLOY_DOMAIN`，仅填主机名，如 `agent.example.com`。两个服务密码会保存于 `postgres_credentials` 和 `ragflow_service_credentials` 命名卷。后续启动复用这些值。

已有部署升级时保留 `EA_DATABASE_PASSWORD` 和 `EA_RAGFLOW_SERVICE_PASSWORD` 中的原值，启动会把它们写入凭据卷。若还原了已有服务的数据卷，也需同时还原凭据卷，或在 `.env` 提供对应的原密码。

可选填 `EA_INITIAL_SETUP_TOKEN`，使用另外生成的随机值作为网页创建管理员时的一次性口令。

### 读取一次性部署口令

未预填 `EA_INITIAL_SETUP_TOKEN` 时，可在服务器项目目录读取自动生成的口令。管理员创建成功后，初始化入口自动关闭，生成的口令文件会清理。

```bash
docker compose exec api cat /home/enterprise-agent/.enterprise-agent/setup-token
```

### 忘记工作台管理员密码

在部署电脑的项目目录中运行以下命令。把 `admin` 换成创建管理员时填写的登录名。

```bash
docker compose exec api python -m app.cli.accounts reset-password --username admin
```

按终端提示输入两次新密码。重置成功后，原会话立即失效，使用新密码重新登录即可。首次创建和重置密码均要求至少 4 个字符，长度不设上限。一次性部署口令仅用于创建首个管理员。

## 端口与访问范围

默认部署在云安全组和服务器防火墙放行 **TCP 80 和 443** 即可对外提供工作台。SSH 运维使用服务器已有的 SSH 端口。RAGFlow 运维入口的宿主机端口只绑定回环地址，可通过 [SSH 隧道](#ragflow-运维入口)访问。

| 服务 | 容器访问端口 | 宿主机访问方式 |
| --- | --- | --- |
| Caddy `web` | `80` HTTP、`443` HTTPS | 公网 TCP `80`、`443`。前端和 `/api` 共用域名 |
| FastAPI `api` | `api:8000` | 由 Caddy 转发 `/api` |
| 工作台 PostgreSQL `db` | `db:5432` | Compose 内网 |
| RAGFlow Web 与数据 API | `ragflow:80` | 默认 `127.0.0.1:9388`，可用 `EA_RAGFLOW_UI_PORT` 修改宿主机端口 |
| RAGFlow Admin API | `ragflow:9381` | RAGFlow 初始化任务通过 Compose 内网调用 |
| RAGFlow MySQL `ragflow-db` | `3306` | Compose 内网 |
| Elasticsearch `ragflow-search` | `9200` | Compose 内网 |
| MinIO `ragflow-objects` | `9000` API、`9001` 控制台 | Compose 内网 |
| Kvrocks `ragflow-cache` | `6379` | Compose 内网 |
| NATS `ragflow-queue` | `4222` 客户端、`8222` 健康检查 | Compose 内网 |
| ClickHouse `ragflow-analytics` | `9000` 原生协议 | Compose 内网 |

表中列出项目使用的服务端口。启动后可用 `docker compose ps` 查看当前实例的端口映射。本地开发的 Vite 和 FastAPI 默认端口另见[本地开发指南](../docs/development/本地开发指南.md)。

## 用 Tailscale Funnel 公网访问

已登录 Tailscale 的部署电脑可用 Funnel 提供公网 HTTPS。先在 Tailscale 的设备列表查看这台电脑的完整 `.ts.net` 主机名，再在项目根目录的 `.env` 填写。

```dotenv
EA_DEPLOY_DOMAIN=你的电脑名.你的网络名.ts.net
COMPOSE_PATH_SEPARATOR=:
COMPOSE_FILE=compose.yaml:compose.funnel.yaml
```

执行 `docker compose up -d` 启动工作台。本机 Caddy 入口默认是 `http://127.0.0.1:18080`，若改了 `EA_FUNNEL_ORIGIN_PORT`，同步修改下方转发目标。

```bash
tailscale funnel --bg http://127.0.0.1:18080
tailscale funnel status
```

首次启用时按 Tailscale 提示确认。浏览器访问 Funnel 输出的 HTTPS 地址并打开 `/login`。Funnel 只转发工作台网页与同源 API，登录和首个管理员的部署口令仍按本指南操作。可用 `tailscale funnel --https=443 off` 关闭这条默认端口的公网转发。 [Tailscale Funnel 指南](https://tailscale.com/docs/use-cases/application-testing/share-local-dev-server-with-internet)

## 在工作台配置 API

- 系统管理员可在「API 配置」选择 DeepSeek 或 OpenAI 兼容接口，设置模型 ID、接口地址、API Key、超时和输出上限。兼容供应商可指定图片模型。问答、子 Agent、摘要和定时问答使用部署级配置。
- 「添加模型」「默认模型高级设置」和「联网搜索」都可以先点「测试连接」。服务端用当前表单发起一次实际调用，默认模型高级设置和联网搜索也可复用已保存的凭据。语言模型分别测试文本和已填写的图片模型，图文请求使用内置样图。每项最多等待 15 秒，实际调用会占用供应商配额。更换默认模型 Base URL 时，需重新输入对应 Key，或显式清除旧 Key 以测试无鉴权接口。
- 「API 配置 → 模型」首屏显示当前默认模型。添加模型时先选厂商，填 API Key 后点击「获取模型」，再选择厂商返回的模型 ID。支持小米 MiMo、DeepSeek、硅基流动、腾讯云 TokenHub（广州和新加坡）、Kimi 中国版、OpenAI 和 OpenRouter。OpenRouter 等平台返回的目录可能是公开目录，实际可调用范围可用「测试连接」验证。自定义 OpenAI 兼容接口和其他预设可手动填模型 ID。
- 配置保存为候选模型后，可点击「设为默认」供后续调用。模型模板保存在 PostgreSQL 的集成配置表，API Key 使用 `api_home` 中的集成配置密钥加密。直接修改「默认模型高级设置」会更新当前运行配置，已保存模板仍可选择启用。联网搜索与成员初始密码分别列在「联网搜索」和「其他设置」。
- 模型发现通过后端访问所选厂商的固定 HTTPS 目录地址，部署机需要允许出站访问。查询不发起推理，不保存查询使用的 API Key。固定地址拒绝重定向，错误消息不返回厂商原始响应。厂商目录不可达时可以在表单中手动填模型 ID。
- 同页可配置 Tavily 联网搜索及进入知识库 Embedding 设置。个人连接器凭据在「能力中心」由各成员绑定。
- 页面保存的值优先于同名环境变量，后续调用直接生效。密钥加密写入 PostgreSQL，页面只显示配置状态。留空会保留已有密钥，选择清除并保存会覆盖环境变量的旧值。旧部署保留已配置的环境变量，直到在页面保存替代值。兼容 LLM 地址变更时需重新提交或清除该接口的密钥。

### 原生知识库的向量模型

系统管理员在「后台 → 知识库模型」填写嵌入服务的基础地址、模型、修订号、维度和可选密钥，通过连接测试后保存。部署中已有的嵌入配置作为初始档案。模型和修订是既有库的索引识别信息。新默认供新建库使用，既有库继续使用创建时绑定的档案。换服务地址、模型权重或维度时使用新修订，再单独安排存量索引重建。

Compose 的 API 和知识库 Worker 共享专用 `knowledge_embedding_config` 卷，Worker 只读。请和 PostgreSQL 一并保留该卷中的密钥文件，恢复时须使用原密钥解密已存档案。直接运行 API 和 Worker 时，两者的 `EA_KNOWLEDGE_EMBEDDING_CONFIG_KEY_FILE` 应指向同一持久化文件。

## 初始化 RAGFlow 知识库

FastAPI 默认使用 Compose 内网地址 `http://ragflow:80`。内置部署的 `ragflow-init` 等 RAGFlow 就绪后创建普通服务账号、签发并验证 API Key。再次部署时复用有效 Key。初始化成功后 FastAPI 从只读卷加载 Key，RAGFlow 自助注册默认关闭。镜像锁定为 `infiniflow/ragflow:v1.0.0`，`EA_RAGFLOW_IMAGE` 可指定可信镜像仓库的同版本镜像。

1. 使用工作台系统管理员登录，从「API 配置」进入「管理知识库模型」。
2. 选择硅基流动 BGE-M3、OpenAI Embedding 或自定义 OpenAI 兼容服务，并填写供应商 API Key。自定义服务还需填写 Base URL、模型 ID、向量维度、批量上限和最大 Token 数。
3. 点击「验证并启用」。硅基流动 BGE-M3 通过 RAGFlow 的供应商连接检查调用模型，使用原生的 1024 维输出。其他选项会检查测试调用返回的向量长度。测试成功后设置新知识库的默认模型，已有知识库继续使用各自的模型和凭据。若部署设置了 `EA_RAGFLOW_EMBEDDING_MODEL`，先移除该覆盖值并应用容器配置，再在工作台切换默认模型。
4. 在工作台新建知识库，上传小文档，等待解析完成，再执行检索测试。

已有独立 RAGFlow 的部署可填写原实例的 `EA_RAGFLOW_BASE_URL` 和 `EA_RAGFLOW_API_KEY`，保留原服务账号和数据集。沿用已有内置实例时也可直接填原 Key。若希望初始化任务接管已有内置实例，使用 `EA_RAGFLOW_ADMIN_PASSWORD` 提供原 RAGFlow 超级管理员密码。

### RAGFlow 运维入口

工作台系统管理员可从侧栏「RAGFlow 后台」直接进入原生管理界面，无需再次输入 RAGFlow 密码。此能力需启用下面的独立源网关；未配置时入口明确报错。「知识库模型」仍用于配置向量模型与解析辅助文本模型。具体实现见 [RAGFlow 解析恢复与管理入口](../docs/development/RAGFlow解析恢复与管理入口.md)。

Funnel 部署在根目录 `.env` 增加（主机名替换为本机实际名称）：

```dotenv
EA_RAGFLOW_ADMIN_PUBLIC_URL=https://node.example.ts.net:8443
```

使用同一版本镜像重新运行 `ragflow-init`，交付仅 API 用户可读的 `admin-login.json`；更新 API、Web 和 `compose.funnel.yaml` 后开启第二条转发：

```bash
tailscale funnel --bg --https=8443 http://127.0.0.1:18081
```

保留原有 443 → 18080 工作台转发。新增的 18081 也只绑定回环地址，8081 上的 Caddy 会将所有页面、资源和 API 交由工作台验证管理员会话。8443 使用独立浏览器源，防止原生后台脚本接触工作台页面存储。普通空间管理员无权进入；退出或撤销工作台会话后，后台请求也会被拒绝。禁止直接把 Funnel 指向 9388，否则会绕过工作台权限。非 Funnel 部署需将同主机的独立 HTTPS 端口转发至 Web 的 8081，不可与工作台共用浏览器源。

免二次登录以部署的 RAGFlow 超级管理员身份进入 `/admin/services`。密码不返回工作台页面；原生登录令牌仅交接到后台源的原生存储键。API 因此拥有后台登录权限，凭据卷必须只读挂载并纳入受限备份。此入口适配内置 RAGFlow v1.0.0，不支持外部实例或通用 OAuth 单点登录。原生后台的用户与服务管理不等同于服务账号的知识库团队页面。修改 RAGFlow 管理员密码后，须同步部署端管理员密码文件并重新运行同版本初始化任务，否则自动登录会失败。

维护备用入口仍为服务器的 `127.0.0.1:9388`，使用独立 RAGFlow 账号登录。在自己的电脑建立 SSH 隧道，再访问 `http://127.0.0.1:9388/admin`。若改过 `EA_RAGFLOW_UI_PORT`，同步修改隧道目标端口。

```bash
ssh -N -L 9388:127.0.0.1:9388 用户名@服务器地址
```

首次使用 `admin@ragflow.io` 登录。在可信的服务器终端读取初始化密码。

```bash
docker compose exec ragflow cat /var/lib/ea-ragflow-admin/admin-password
```

在 RAGFlow 后台的 Users 页面创建日常运维账号，并按需设为 Superuser。排查知识库数据时，从同一隧道访问首页，并给运维账号授予对应 RAGFlow 租户权限。若以后修改了初始化超级管理员密码，在根目录 `.env` 同步更新 `EA_RAGFLOW_ADMIN_PASSWORD`，以便需要时恢复服务账号的 API Key。也可通过容器内网使用官方管理 CLI。[RAGFlow Admin UI](https://ragflow.io/docs/v1.0.0/administrator/management/admin_ui/before_you_begin) · [RAGFlow 管理 CLI](https://ragflow.io/docs/v1.0.0/admin_cli)

## 可选集成

- 微信 iLink 默认启用。API 镜像默认在 `api_home` 卷的 `.enterprise-agent/wechat-token.key` 保存本实例的加密密钥，已有部署可随镜像升级启用。启动后可直接在「通讯通道 → 微信」点「绑定微信」。迁移已绑定的实例时，保留该卷，或在根目录 `.env` 填写原有的 `EA_CHANNEL_TOKEN_KEY`。显式配置优先，用于兼容以前手动设置密钥的实例。
- 个人连接器使用 `EA_CONNECTOR_CREDENTIAL_KEY`。启用时在根目录 `.env` 填写独立密钥。迁移数据库时沿用原值。

  ```bash
  docker compose exec api python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
  ```

- 腾讯会议、养基宝和腾讯新闻等本机 CLI 连接器需要为 API 容器提供相应 Linux 可执行文件及依赖。可用衍生镜像或只读挂载安装，再按各连接器说明配置。API 运行账号的主目录保存在 `api_home` 卷中，供使用该目录保存授权状态的 CLI 持久化。
- 修改根目录 `.env` 后执行 `docker compose up -d --wait` 让 Compose 应用新配置。定时任务、渠道轮询和问答执行与 API 同进程运行，部署时保持一个 API 容器、一个 Uvicorn Worker。

## 启用问答报表分析

报表执行使用可选覆盖文件 `compose.report.yaml`。首次启用时在 Linux Docker Engine 配置 `runsc`（gVisor），构建分析镜像，并在项目根目录 `.env` 设置独立随机的 `EA_REPORT_SANDBOX_BROKER_TOKEN`。代理通过 Compose 专用内网服务接收任务。只有受信代理访问 Docker socket，执行 Python 的容器没有网络或应用凭证。

```bash
docker build --target runner -f backend/analysis/Dockerfile -t enterprise-agent-report-sandbox:local backend
docker compose -f compose.yaml -f compose.report.yaml up -d --build --wait
```

第一个命令构建每次执行用的 Python 镜像。第二个命令合并基础部署和报表代理配置，构建服务并等待就绪。日常启动继续带上两个 `-f` 参数，可以省略 `--build`。更新分析依赖或执行脚本后先重建分析镜像，再带 `--build` 更新服务。若报表代理调用失败，检查分析镜像、运行时、代理令牌及 Docker socket，再从原对话重试。

## 迁入已有数据库

从现有 PostgreSQL 用 `pg_dump -Fc` 导出数据库。在新服务器填写根目录 `.env` 后先启动 PostgreSQL，将备份恢复到空库，再启动应用执行后续迁移。若源库已有管理员，使用原账号登录。

```bash
docker compose up -d --wait db
docker compose exec -T db sh -ec 'pg_restore --exit-on-error --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < /path/to/enterprise-agent.dump
docker compose up -d --build --wait --wait-timeout 420
```

如需在终端初始化并认领早期未归属的本地对话，可在 `.env` 将 `EA_SYSTEM_ADMIN_USERNAME` 设为 `admin`，再执行 `docker compose exec api python -m app.cli.accounts init --username admin --claim-legacy`。

## 更新、备份与排障

更新前记录当前版本并先备份。从仓库根目录执行以下命令，将备份保存在当前账号的私有目录。

```bash
umask 077
mkdir -p ~/.enterprise-agent-backups
backup="$HOME/.enterprise-agent-backups/enterprise-agent-$(date +%Y%m%d-%H%M%S).dump"
docker compose exec -T db sh -ec 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$backup"
docker compose exec -T db pg_restore --list < "$backup"
```

将数据库备份和生成的部署密钥保存在受限位置。备份 `postgres_credentials` 和 `api_home`，后者保存 CLI 授权、工作台 API 配置密钥 `.enterprise-agent/integration-config.key` 和微信绑定密钥 `.enterprise-agent/wechat-token.key`。原生知识库还需对齐 PostgreSQL 与 MinIO 原件清单的恢复点，同时保留 Qdrant 快照和模型修订。混合期另保留 RAGFlow 的持久化数据卷与 `ragflow_service_credentials`、`ragflow_admin_state`、`ragflow_api_credentials`。数据库卷初始化后，轮换密码时须同步修改服务账号和根目录 `.env`。

更新到目标应用版本后构建镜像，安排短暂停机以确保迁移期间没有旧 API 写入。

```bash
docker compose build
docker compose stop api
docker compose up -d --wait --wait-timeout 420
docker compose logs --tail=100 api web db
```

回滚前检查旧应用与当前数据库结构的兼容性。若不兼容，先在独立环境将备份恢复到空数据库并验证，再切回对应应用版本。应用容器可以重建，日常停止使用 `docker compose stop`，保留 PostgreSQL、Caddy 和 API 的命名卷。

### `main` 自动发布和部署

GitHub Actions 构建 API、Web、云端浏览器运行器、知识库 Worker 和预览转换器镜像，推送到 GHCR。独立 Runner 使用同版本摘要演练 PostgreSQL 升级与恢复、云端 Chromium 沙箱、原生知识库的存储与预览。来自 `main` 的发布在演练通过后，才经 Tailscale OIDC 和固定命令的 OpenSSH 入口部署到生产 Windows 主机。

生产环境 `deploy-production` 只允许 `main`，部署开关 `EA_PRODUCTION_AUTODEPLOY_ENABLED` 设为 `true` 后才会执行更新。部署节点只需 TCP 22，仓库凭据使用环境 Secret 保存，主机指纹按已确认值校验。部署机应以管理员身份安装 `deploy/production` 中的固定接收脚本，部署 SSH 密钥指向 `windows-entry.cmd`。接收脚本和备份写入部署机受管理员与系统账号保护的 `C:\ProgramData\ssh\enterprise-agent-auto`。

首次启用联合发布时，在生产机解压 GitHub Actions 的 `production-release` 发布物。在管理员 CMD 中，从解包根目录运行 `deploy\production\setup-cloud-release.cmd`；早会日报可追加 `daily-report`。按提示填写站点来源，仅包含协议、主机和端口。脚本也可从同版本的项目检出目录运行，此时会下载并核对固定版本的 seccomp 文件。单独初始化时脚本不重启服务，看到 `OK: Production joint deployment receiver is ready.` 后，对 `main` 重跑对应工作流。

初始化脚本核对生产 Compose 基线，安装浏览器覆盖，升级接收器及指纹脚本，并在受保护的接收器目录中保存 seccomp 配置和 `browser.env`。密钥由现有 API 容器生成，重复执行保留已有密钥。需要自定义登录页、账号标记或只读 POST 路径时，在部署机的 `browser.env` 中维护。镜像摘要由每次工作流下发。缺少升级或配置时，预检失败，现有服务继续运行。

日报站点有不同的登录接口前缀。已核实目标站点使用 `/ahyh/login` 时，运行 `deploy\production\setup-cloud-release.cmd daily-report /ahyh/login`。对已启用的部署，显式路径只更新 `browser.env` 的登录接口；已有密钥、站点来源和登录页配置仍保留。发布包含此改动的新版本时，工作流重建运行器并加载新路径。运行器继续只放行所配置的同源登录提交。

### 一次安装自动发布入口

风生已安装生产 OpenSSH 接收器和云浏览器配置时，从通过演练的发布包打开一次管理员 CMD，运行 `deploy\production\windows-enable-auto-release.cmd`。安装成功以 `OK: One-time automatic production release entry installed.` 为准。安装沿用既有的生产发布密钥和 Windows 受保护目录，备份旧入口。MinIO、Qdrant 凭据仅在缺失时在主机生成。应用切换由随后触发的流水线执行。

生产工作流通过 `deploy-production` 环境及 Tailscale 连接，演练通过后用现有部署密钥签署发布请求。主机校验签名和固定操作类型，仅从指定仓库的最新 `main` 读取对应提交的固定配置文件和接收器，再比对发布请求中的基础配置指纹。仓库应继续限制可推送 `main` 或修改生产工作流的人员，因为这些改动决定生产运行的代码。

接收器和 Compose 在受保护目录 `releases/` 下按版本保留，使用原有 Compose 项目、数据卷和项目 `.env`。新版本通过验收后更新 `current-release-profile` 与 `current-compose-override`。后续常规应用发布、接收器升级及受管 Compose 配置变更从 `main` 发起，无需手动执行 `windows-update.cmd`。首次发布后可以再次触发相同提交，核对幂等发布结果。Windows 主机本身的 Docker、SSH 安装与故障恢复仍由主机管理员维护。

### 旧入口手动切换纯原生知识库

在已经启用云浏览器联合发布的生产 Windows 主机解开已验收发布包，从发布包根目录以管理员 CMD 运行以下命令。它校验并安装 Compose 配置和接收器，在受保护目录生成 MinIO 与 Qdrant 的专用凭据，保留原配置备份。看到 `OK: Production native knowledge configuration is ready.` 后，触发 `main` 正式发布。脚本本身不重启应用或写入业务数据库。

```bat
deploy\production\setup-knowledge-release.cmd
```

发布演练会检查解包后 `.cmd` 的 Windows CRLF 换行。如果旧包已输出 `PASS: native knowledge settings staged.`，随后出现截断命令或路径错误，核验同版本的 `windows-update.cmd` 并修复其换行后，可在管理员 CMD 单独运行该脚本，继续更新接收器。

发布接收器验证固定修订的内网 BGE 模型能生成 512 维向量，再进入维护窗口。维护期间按原流程备份和检查业务数据，启动云端浏览器、API、知识库 Worker、预览转换器与 Web。确认新服务就绪后停止旧 RAGFlow 栈。旧数据卷及 PostgreSQL 旧记录保留供恢复。旧库退出应用目录、预览、检索和引用入口，新文档从 MinIO、Qdrant 的原生工作流开始。需要逐库迁移的其他实例可继续参考[混合迁移方案](../docs/development/知识库重构方案-MinIO与Qdrant.md)。

### 发布、备份与回退

文控的向量模型管理加入了专用密钥卷。已启用自动发布入口的节点会加载同版本 Compose 配置，接收器在进入维护窗口前初始化专用卷。旧入口节点可按上文手动暂存。数据库与密钥卷需要配对备份。

每次更新前，部署机核对 `main` 当前提交、基础 Compose 指纹、五个应用镜像摘要及构建标签。公开 GHCR 镜像使用独立的 Docker 客户端配置匿名拉取，仍连接现有 Docker Desktop Linux 引擎。仅文档提交不会触发应用发布。

GitHub 串行运行发布，部署机另持有更新锁。新版失败时，数据库仍在旧迁移版本则使用上一个配置版本恢复旧镜像和入口。数据库版本变化或回退失败时，入口保持维护状态，保留旧镜像、备份及本地日志，等待恢复检查。手动重建时从 `current-release-profile` 查出当前基础配置目录，按接收器的 `native_compose` 顺序加载配置与 `current-compose-override`，并使用保护目录的 `browser.env`、`knowledge.env` 和项目 `.env`。

### 启动排障

当健康接口返回 200 而页面或目录仍加载缓慢时，分别比较小响应的首字节时间和静态资源的下载完成时间。Caddy 对公开的 `/assets/*` 按浏览器的 `Accept-Encoding` 协商 Zstandard 或 gzip。检查响应的 `Content-Encoding` 和实际下载字节数，即可验证压缩是否生效。API 和 SSE 经各自的代理规则处理。复测时记录访问路径，Funnel 公网入口与尾网直连可能表现不同。

页面迟迟打不开时，用 `docker compose config --quiet` 检查配置，用 `docker compose ps` 查看服务状态。

| 现象 | 检查 |
| --- | --- |
| 服务密码初始化失败 | 查看 `docker compose logs service-credentials-init`。还原旧数据时，同时还原凭据卷或提供原密码 |
| 域名访问失败或证书未签发 | 检查 DNS、80/443 防火墙、端口占用和 `docker compose logs web` |
| 镜像构建时 Python 依赖下载缓慢 | 在 `.env` 设置 `EA_PYPI_INDEX_URL` 为可信镜像的 simple 索引后重新构建，依赖仍按 `uv.lock` 校验版本和哈希 |
| 后端未就绪 | 检查 `docker compose ps`、`docker compose logs api db` 和迁移报错 |
| RAGFlow 未就绪 | 检查 `docker compose ps`、`docker compose logs ragflow ragflow-search ragflow-db`、内存和 `vm.max_map_count` |
| Windows 上 RAGFlow 日志出现 `set: pipefail: invalid option name` | 将 `deploy/ragflow/entrypoint.sh` 的行尾保存为 LF，再用原来的 Compose 配置执行 `up -d`。该脚本由 Linux 容器中的 Bash 直接读取，仓库的 `.gitattributes` 会在 Git 检出时保留 LF |
| 服务账号初始化失败 | 检查 `docker compose logs ragflow-init ragflow`。已有内置实例可提供原 API Key，或核对原超级管理员密码 |
| 原生知识库无法创建或检索 | 在「知识库模型」核对内网 Embedding 状态，再检查 `api`、`knowledge-worker`、`knowledge-objects` 和 `knowledge-vectors` 的日志 |
| 兼容部署的旧库无法创建或检索 | 在「知识库模型」核对默认 Embedding 验证结果，再检查 RAGFlow 日志 |
| 硅基流动验证失败 | 检查供应商 API Key、`BAAI/bge-m3` 模型权限和 RAGFlow 容器的外网连接。若页面提示域名解析成非公网地址，在部署机运行 `docker compose exec -T ragflow getent ahostsv4 api.siliconflow.cn`。若返回 `198.18.*` 等 Fake-IP，给 `api.siliconflow.cn` 添加代理 Fake-IP 排除规则，或为容器使用能返回公网地址的 DNS，然后重新验证 |
| 微信绑定提示未配置密钥 | 查看 `docker compose logs api`。迁移已绑定实例后出现此提示时，恢复原 `api_home` 卷或设置原 `EA_CHANNEL_TOKEN_KEY` |
| 登录报请求来源不受信任 | 检查浏览器实际地址是否为 `https://` 加 `EA_DEPLOY_DOMAIN` |
| 页面可打开但真实问答失败 | 检查「API 配置」中的供应商、模型 ID 和密钥，再检查容器出站网络和 API 日志 |

## 验证记录

2026-11-19 在 Linux amd64 容器环境完成前后端镜像构建和 173 项前端测试。用独立 PostgreSQL 16 卷从空库迁移至 `0024`，验证了本地 HTTPS、前端深链接、健康接口、管理员登录和 SSE 事件转发。数据库备份已恢复到空库，保留命名卷重建容器后仍可登录并读取对话。SSE 使用受控运行验证，公网证书签发和真实 DeepSeek 回答待目标服务器验收。

同日在独立 Compose 项目使用镜像仓库的 RAGFlow `v1.0.0` 完成全栈启动。验证了账号注册、关闭注册、生成 API Key、工作台 HTTPS 建库、内网上传和下载原件。重建 RAGFlow 容器后仍可读取原件。带真实 Embedding 模型的解析和检索待部署环境验收。

2026-11-23 在独立 Compose 项目从空卷验证内置 RAGFlow `v1.0.0` 自动初始化、重复运行复用 Key、显式 Key 跳过初始化、HTTPS 系统管理员配置模型，以及空间管理员访问限制。通过本地兼容 Embedding 测试服务验证模型配置失败时保留原默认值，切换后新库使用新模型，旧库沿用原模型并能解析和检索普通及受限 TXT。原生 `/admin` 可通过回环端口访问，超级管理员认证和用户列表请求通过。生产供应商的连接及向量质量由部署环境验收。

同日通过本地 HTTPS 验证工作台 API 配置，覆盖权限、CSRF、密钥加密保存、保存后问答，以及 API 重启后用同一套配置继续问答。语言模型使用 Compose 网络内的兼容协议测试服务。

从空卷启动 Compose 后，通过本地 HTTPS 验证网页首次部署。服务能自动生成权限为 0600 的口令文件，创建成功后清理文件并关闭入口。API 重启后，首个管理员仍可登录和访问部署级配置。

2026-11-24 在新的 Compose 项目从空卷执行 `docker compose up -d`，确认本地 HTTPS 就绪、登录页可访问，并且首次管理员初始化入口已开启。

同日使用只填写域名的环境文件从空卷启动，验证 PostgreSQL、MinIO 和 RAGFlow 认证。保留数据卷重建容器后，两组服务密码保持一致。使用已有数据卷和原显式密码升级也通过。

本地开发流程见 [本地开发指南](../docs/development/本地开发指南.md)。

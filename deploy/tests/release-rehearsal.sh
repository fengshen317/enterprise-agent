#!/usr/bin/env bash
set -euo pipefail

release_dir="${1:?请提供解包后的发布目录}"
: "${RUNNER_TEMP:?请在 GitHub 托管 Runner 上运行}"
: "${GITHUB_SHA:?缺少当前提交}"
: "${GITHUB_RUN_ID:?缺少工作流运行编号}"
: "${GITHUB_RUN_ATTEMPT:?缺少工作流运行次数}"

# Windows CMD 嵌套 CALL 依赖 CRLF，检查最终解包的文件，防止 Linux 打包引入回归。
python3 - "$release_dir/deploy/production" <<'PY'
from pathlib import Path
from sys import argv

for name in ("setup-cloud-release.cmd", "setup-knowledge-release.cmd", "windows-update.cmd",
             "windows-enable-auto-release.cmd", "windows-entry.cmd"):
    script = (Path(argv[1]) / name).read_bytes()
    without_crlf = script.replace(b"\r\n", b"")
    if not script.endswith(b"\r\n") or b"\r" in without_crlf or b"\n" in without_crlf:
        raise SystemExit(f"Windows 发布入口必须使用 CRLF 换行：{name}")
PY

baseline_commit=0da2207856c0a155b865c8366f740697d807f283
baseline_revision=0026
baseline_image=enterprise-agent-release-test-api:baseline
project="ea-release-test-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
rehearsal_dir="$(mktemp -d "$RUNNER_TEMP/release-rehearsal.XXXXXX")"
test_override="$(dirname -- "$0")/compose.release-test.yaml"
knowledge_probe="$(dirname -- "$0")/knowledge-release-probe.py"
knowledge_samples="$(dirname -- "$0")/../../frontend/public/knowledge-evaluation-sample.zip"
retirement_fixture="$(dirname -- "$0")/knowledge-retirement-fixture.sql"
retirement_kb_id=40000000-0000-0000-0000-000000000003
backup_file="$rehearsal_dir/pre-upgrade.dump"
upgraded_db=enterprise_agent_rehearsal
restored_db=enterprise_agent_restored
fixture_message=release-rehearsal-preserve-this-message
fixture_message_id=20000000-0000-0000-0000-000000000002
native_started=0

export EA_DEPLOY_DOMAIN=release-test.invalid
export EA_DEPLOY_ENV_FILE="$rehearsal_dir/application.env"
export EA_DATABASE_NAME="$upgraded_db"
export EA_DATABASE_USER=enterprise_agent
export EA_FUNNEL_ORIGIN_PORT=18080
export EA_BROWSER_ALLOWED_ORIGIN=http://release-test.invalid
export EA_BROWSER_RUNNER_TOKEN=release-rehearsal-isolated-runner
export EA_BROWSER_STATE_KEY
EA_BROWSER_STATE_KEY="$(python3 -c 'from secrets import token_bytes; from base64 import urlsafe_b64encode; print(urlsafe_b64encode(token_bytes(32)).decode())')"
export EA_BROWSER_SECCOMP_PROFILE="$release_dir/deploy/production/seccomp-playwright-1.60.0.json"
: > "$EA_DEPLOY_ENV_FILE"

compose() {
  docker compose --project-name "$project" --env-file "$release_dir/release.env" \
    -f "$release_dir/compose.yaml" -f "$release_dir/compose.funnel.yaml" \
    -f "$release_dir/compose.release.yaml" -f "$test_override" "$@"
}
browser_compose() {
  compose -f "$release_dir/compose.browser.yaml" "$@"
}

native_compose() {
  compose --env-file "$release_dir/deploy/knowledge/native-only.env" \
    --env-file "$release_dir/deploy/knowledge/embedding.env" \
    -f "$release_dir/compose.knowledge.yaml" -f "$release_dir/compose.knowledge-release.yaml" \
    -f "$release_dir/compose.knowledge-only.yaml" -f "$release_dir/compose.knowledge-only-funnel.yaml" \
    -f "$release_dir/compose.browser.yaml" -f "$release_dir/compose.knowledge-embedding.yaml" "$@"
}

sql() {
  local database="$1"
  shift
  compose exec -T db psql -X -At -v ON_ERROR_STOP=1 -U "$EA_DATABASE_USER" -d "$database" "$@"
}

check_web() {
  local url="http://127.0.0.1:$EA_FUNNEL_ORIGIN_PORT"
  local page
  curl --fail --silent --show-error --retry 8 --retry-connrefused --retry-delay 1 --max-time 5 \
    "$url/api/health/ready" | jq -e '.status == "ready"' >/dev/null
  page="$(curl --fail --silent --show-error --max-time 5 "$url/login")"
  [[ "$page" == *'<div id="app">'* ]]
}

check_message() {
  [[ "$(sql "$1" -c "SELECT content FROM messages WHERE id = '$fixture_message_id'")" == "$fixture_message" ]]
}

document_control_snapshot() {
  # 0041 的旧数据快照只比较既有字段；后续迁移新增列的兼容默认值在升级后单独核验。
  sql "$1" <<'SQL'
SELECT jsonb_build_object(
  'libraries', (SELECT jsonb_agg(to_jsonb(b) - '{access_scope,permissions_revision,control_group_id,online_editing_enabled,retrieval_top_k,retrieval_threshold,native_chunk_characters,native_overlap_characters,native_visual_enabled,document_control_config,vector_rebuild_status,native_visual_profile_id,answer_model_profile_id,reranker_model_profile_id}'::text[] ORDER BY b.id) FROM knowledge_bases b),
  'versions', (SELECT jsonb_agg(to_jsonb(d) - '{edit_baseline_id,enforce_edit_baseline,editor_user_ids,folder_id,native_config_snapshot}'::text[] ORDER BY d.id) FROM knowledge_documents d),
  'grants', (SELECT jsonb_agg(g ORDER BY g.document_id, g.user_id) FROM knowledge_document_grants g),
  'reviews', (SELECT jsonb_agg(to_jsonb(r) - 'candidate_sha256' ORDER BY r.document_id) FROM document_control_revisions r),
  'issues', (SELECT jsonb_agg(to_jsonb(i) - '{batch_number,batch_reason}'::text[] ORDER BY i.id) FROM document_control_issues i),
  'receipts', (SELECT jsonb_agg(to_jsonb(s) - '{waived_at,waived_by,waiver_reason}'::text[] ORDER BY s.issue_id, s.user_id) FROM document_control_receipts s),
  'events', (SELECT jsonb_agg(to_jsonb(e) - 'candidate_sha256' ORDER BY e.id) FROM document_control_events e)
);
SQL
}

check_document_control_upgrade() {
  local old_revision=0041_document_control database=enterprise_agent_control_upgrade restored=enterprise_agent_control_restored
  local fixture backup snapshot
  fixture="$(dirname -- "$0")/document-control-upgrade-fixture.sql"
  backup="$rehearsal_dir/document-control-0041.dump"
  snapshot="$rehearsal_dir/document-control-0041.json"

  compose exec -T db createdb -U "$EA_DATABASE_USER" "$database"
  EA_DATABASE_NAME="$database" compose run -T --rm --no-deps api alembic upgrade "$old_revision"
  [[ "$(sql "$database" -c 'SELECT version_num FROM alembic_version')" == "$old_revision" ]]
  sql "$database" < "$fixture"
  document_control_snapshot "$database" > "$snapshot"
  compose exec -T db pg_dump -U "$EA_DATABASE_USER" -d "$database" -Fc > "$backup"

  EA_DATABASE_NAME="$database" compose run -T --rm --no-deps api alembic upgrade head
  [[ "$(sql "$database" -c 'SELECT version_num FROM alembic_version')" == "$candidate_revision" ]]
  document_control_snapshot "$database" | cmp "$snapshot" -
  [[ "$(sql "$database" <<'SQL'
SELECT
  (SELECT count(*) = 2 AND bool_and(r.candidate_sha256 = d.sha256)
   FROM document_control_revisions r JOIN knowledge_documents d ON d.id = r.document_id)
  AND (SELECT count(*) = 2 AND bool_and(candidate_sha256 IS NULL) FROM document_control_events)
  AND (SELECT count(*) = 1 AND bool_and(access_scope = 'workspace' AND permissions_revision = 0
                                       AND NOT online_editing_enabled AND retrieval_top_k = 5
                                       AND retrieval_threshold = 0.2 AND native_chunk_characters = 512
                                       AND native_overlap_characters = 64 AND native_visual_enabled
                                       AND document_control_config = '{}'
                                       AND vector_rebuild_status = 'idle' AND native_visual_profile_id IS NULL
                                       AND answer_model_profile_id IS NULL AND reranker_model_profile_id IS NULL)
      FROM knowledge_bases)
  AND (SELECT count(*) = 2 AND bool_and(folder_id IS NULL AND native_config_snapshot IS NULL)
       FROM knowledge_documents)
  AND (SELECT count(*) = 1 AND bool_and(batch_number = 1 AND batch_reason IS NULL)
       FROM document_control_issues)
  AND (SELECT count(*) = 1 AND bool_and(waived_at IS NULL AND waived_by IS NULL AND waiver_reason IS NULL)
       FROM document_control_receipts);
SQL
  )" == t ]]

  compose exec -T db createdb -U "$EA_DATABASE_USER" "$restored"
  compose exec -T db pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
    -U "$EA_DATABASE_USER" -d "$restored" < "$backup"
  [[ "$(sql "$restored" -c 'SELECT version_num FROM alembic_version')" == "$old_revision" ]]
  document_control_snapshot "$restored" | cmp "$snapshot" -
  echo '文控 0041 数据升级和独立恢复通过。原版本、受限授权、在办审批、发放、签收及事件保留，审批指纹按原件补齐。'
}

report_failure() {
  local status=$?
  if (( status != 0 )); then
    browser_compose ps || true
    browser_compose logs --tail=80 api web db browser-runner || true
    if (( native_started )); then
      native_compose ps || true
      native_compose logs --tail=80 knowledge-objects-init knowledge-worker knowledge-preview || true
    fi
  fi
  exit "$status"
}
trap report_failure EXIT

[[ "$(cat "$release_dir/source-revision")" == "$GITHUB_SHA" ]]
[[ "$(bash deploy/production/base-fingerprint.sh --with-browser)" == "$(cat "$release_dir/deployment-base")" ]]
[[ "$(bash deploy/production/base-fingerprint.sh --knowledge-only)" == "$(cat "$release_dir/deployment-base-knowledge-only")" ]]
config="$(compose config --format json)"
jq -e 'all((.services.api, .services.web, .services["ragflow-init"]);
  .build == null and (.image | test("@sha256:[0-9a-f]{64}$")))' <<< "$config" >/dev/null
published_api="$(jq -er '.services.api.image' <<< "$config")"
published_web="$(jq -er '.services.web.image' <<< "$config")"
published_browser="$(sed -n 's/^EA_RELEASE_BROWSER_RUNNER_IMAGE=//p' "$release_dir/release.env")"
[[ "$published_browser" =~ @sha256:[0-9a-f]{64}$ ]]
export EA_BROWSER_RUNNER_IMAGE="$published_browser"

compose pull api web
docker pull "$published_browser"
for image in "$published_api" "$published_web" "$published_browser"; do
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" == "$GITHUB_SHA" ]]
done
docker run --rm --network none --entrypoint python "$published_browser" -c \
  'from pathlib import Path; from browser_use import Browser; from server import create_app; assert "chartTables" in Path("/app/page_step.js").read_text(encoding="utf-8")'
echo "云端浏览器镜像摘要、Browser Use 依赖及图表读取脚本已验收。"
candidate_revision="$(docker run --rm "$published_api" alembic heads | awk 'NF {print $1}')"
[[ "$candidate_revision" =~ ^[a-zA-Z0-9_]+$ && "$candidate_revision" != "$baseline_revision" ]]

mkdir -p "$rehearsal_dir/baseline"
git archive "$baseline_commit" backend | tar -x -C "$rehearsal_dir/baseline"
docker build -t "$baseline_image" "$rehearsal_dir/baseline/backend"
EA_RELEASE_API_IMAGE="$baseline_image" compose up -d --no-build --wait --wait-timeout 180 api
[[ "$(sql "$upgraded_db" -c 'SELECT version_num FROM alembic_version')" == "$baseline_revision" ]]

# 写入迁移前的真实表，验证升级和恢复均能保留已有对话。
sql "$upgraded_db" <<SQL
INSERT INTO conversations (id, title, next_message_sequence)
VALUES ('20000000-0000-0000-0000-000000000001', 'release-rehearsal', 2);
INSERT INTO messages (id, conversation_id, sequence, role, content, status)
VALUES ('$fixture_message_id', '20000000-0000-0000-0000-000000000001', 1, 'user', '$fixture_message', 'completed');
SQL
compose stop api
compose exec -T db pg_dump -U "$EA_DATABASE_USER" -d "$upgraded_db" -Fc > "$backup_file"
[[ -s "$backup_file" ]]
compose exec -T db pg_restore --list < "$backup_file" >/dev/null
echo "数据库 $baseline_revision 已停止应用写入并生成可读取的 PostgreSQL 备份。"

browser_compose up -d --no-build --wait --wait-timeout 180 browser-runner web
check_web
browser_compose exec -T browser-runner python - <<'PY'
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(chromium_sandbox=True, timeout=10_000)
    try:
        assert browser.new_page().evaluate("6 * 7") == 42
    finally:
        browser.close()
PY
browser_compose exec -T api python - <<'PY'
from uuid import uuid4

import httpx

from app.core.config import Settings

settings = Settings()
url = f"{settings.browser_runner_url}/sessions/{uuid4()}/frame"
assert httpx.get(url, timeout=5, trust_env=False).status_code == 401
result = httpx.get(
    url,
    headers={"Authorization": f"Bearer {settings.browser_runner_token.get_secret_value()}"},
    timeout=5,
    trust_env=False,
)
assert result.status_code == 404 and result.json()["code"] == "session_gone"
PY
echo "云端运行器按正式 Compose 启动，Chromium 沙箱和 API 私网鉴权通过。"
[[ "$(sql "$upgraded_db" -c 'SELECT version_num FROM alembic_version')" == "$candidate_revision" ]]
[[ "$(sql "$upgraded_db" -c "SELECT to_regclass('public.chat_reports') IS NOT NULL")" == t ]]
check_message "$upgraded_db"
echo "发布镜像启动和迁移 $baseline_revision → $candidate_revision 通过，原有对话完整。"

# 恢复到空数据库，再只切换旧 API，保留升级库供独立比对。
compose exec -T db createdb -U "$EA_DATABASE_USER" "$restored_db"
compose exec -T db pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
  -U "$EA_DATABASE_USER" -d "$restored_db" < "$backup_file"
[[ "$(sql "$restored_db" -c 'SELECT version_num FROM alembic_version')" == "$baseline_revision" ]]
[[ "$(sql "$restored_db" -c "SELECT to_regclass('public.chat_reports') IS NULL")" == t ]]
check_message "$restored_db"
browser_compose stop browser-runner
EA_DATABASE_NAME="$restored_db" EA_RELEASE_API_IMAGE="$baseline_image" \
  compose up -d --no-deps --no-build --wait --wait-timeout 180 api
check_web
[[ -z "$(browser_compose ps -q browser-runner)" ]]
[[ "$(sql "$upgraded_db" -c 'SELECT version_num FROM alembic_version')" == "$candidate_revision" ]]
echo "备份恢复到独立数据库通过，旧 API 就绪，升级数据库仍保留。"
check_document_control_upgrade

# 凭据仅用于隔离 CI 栈。探针使用与生产一致的本地模型生成向量。
export EA_KNOWLEDGE_MINIO_ROOT_USER=release-rehearsal-admin
export EA_KNOWLEDGE_MINIO_ROOT_PASSWORD=release-rehearsal-admin-password
export EA_KNOWLEDGE_S3_ACCESS_KEY=release-rehearsal-worker
export EA_KNOWLEDGE_S3_SECRET_KEY=release-rehearsal-worker-password
export EA_KNOWLEDGE_QDRANT_KEY=release-rehearsal-vectors
config="$(native_compose config --format json)"
jq -e 'all((.services["knowledge-worker"], .services["knowledge-preview"]);
  .build == null and (.image | test("@sha256:[0-9a-f]{64}$"))) and
  all((.services | keys[]); startswith("ragflow") | not) and
  all((.volumes | keys[]); startswith("ragflow") | not) and
  (.services.api.environment.EA_KNOWLEDGE_LEGACY_ENABLED == "false") and
  (.services.api.networks | has("browser_backplane") and has("knowledge_storage")) and
  (.services["knowledge-embedding"].ports == null) and
  all(.services.web.ports[]; .target != 8081) and
  .services["knowledge-preview"].network_mode == "none" and
  .services["knowledge-preview"].read_only == true and
  (.services["knowledge-preview"].environment == null)' <<< "$config" >/dev/null
native_compose pull knowledge-worker knowledge-preview
for service in knowledge-worker knowledge-preview; do
  image="$(jq -er --arg service "$service" '.services[$service].image' <<< "$config")"
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" == "$GITHUB_SHA" ]]
  [[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.title"}}' "$image")" == "$service" ]]
done
native_started=1
native_compose stop -t 30 web api
native_compose up -d --no-build --wait --wait-timeout 180 web browser-runner knowledge-worker knowledge-preview knowledge-embedding
web_id="$(native_compose ps -q web)"
[[ "$(docker inspect --format '{{index .Config.Labels "io.enterprise-agent.release.profile"}}' "$web_id")" == managed ]]
check_web
check_message "$upgraded_db"
sql "$upgraded_db" < "$retirement_fixture"
check_web
[[ "$(sql "$upgraded_db" -c "SELECT backend FROM knowledge_bases WHERE id = '$retirement_kb_id'")" == ragflow ]]
native_compose exec -T knowledge-worker python -c "$(cat "$knowledge_probe")" < "$knowledge_samples"
echo "纯原生发布镜像已验收 PostgreSQL、MinIO、Qdrant、BGE 嵌入和隔离 Office 转换。"

# 用同一隔离项目和真实容器演练固定发布入口，仅适配 GitHub Runner 的 Git 来源和 Docker 连接。
automatic="$rehearsal_dir/automatic-release"
mkdir -p "$automatic/state" "$automatic/project" "$automatic/bin"
cp -R "$release_dir/." "$automatic/project/"
cp "$release_dir/deploy/production/"{auto-release.sh,receiver.sh,base-fingerprint.sh} "$automatic/state/"
cp "$EA_DEPLOY_ENV_FILE" "$automatic/project/.env"
printf '# 连接设置由隔离 Runner 的环境提供\n' > "$automatic/state/browser.env"
printf '# 存储设置由隔离 Runner 的环境提供\n' > "$automatic/state/knowledge.env"
sed -i 's/io.enterprise-agent.release.profile: managed/io.enterprise-agent.release.profile: before-upgrade/' \
  "$automatic/project/compose.funnel.yaml"
cat > "$automatic/previous-web.yaml" <<'YAML'
services:
  web:
    labels:
      io.enterprise-agent.release.profile: before-upgrade
YAML
native_compose -f "$automatic/previous-web.yaml" up -d --no-deps --no-build --wait web
[[ "$(docker inspect --format '{{index .Config.Labels "io.enterprise-agent.release.profile"}}' "$(native_compose ps -q web)")" == before-upgrade ]]

export REHEARSAL_DOCKER="$(command -v docker)" REHEARSAL_GIT="$(command -v git)"
export REHEARSAL_PROJECT="$project" REHEARSAL_REMOTE="$automatic/upstream.git"
git init --bare --quiet "$REHEARSAL_REMOTE"
git push --quiet "$REHEARSAL_REMOTE" "$GITHUB_SHA:refs/heads/main"
cat > "$automatic/bin/git" <<'SH'
#!/usr/bin/env bash
args=("$@")
for index in "${!args[@]}"; do
  if [[ "${args[$index]}" == https://github.com/fengshen317/enterprise-agent.git ]]; then args[$index]="$REHEARSAL_REMOTE"; fi
done
exec "$REHEARSAL_GIT" "${args[@]}"
SH
cat > "$automatic/bin/docker-host" <<'SH'
#!/usr/bin/env bash
if [[ "$1" == --config ]]; then exec "$REHEARSAL_DOCKER" "${@:5}"; fi
[[ "$1" == --context && "$2" == desktop-linux ]] || exit 64
shift 2
case "$1:$2" in
  context:inspect) printf '%s\n' 'npipe:////./pipe/dockerDesktopLinuxEngine' ;;
  compose:-p) exec "$REHEARSAL_DOCKER" compose -p "$REHEARSAL_PROJECT" "${@:4}" ;;
  *) exec "$REHEARSAL_DOCKER" "$@" ;;
esac
SH
chmod +x "$automatic/bin/"{git,docker-host}
ssh-keygen -q -t ed25519 -N '' -f "$automatic/key"
printf 'enterprise-agent-production %s\n' "$(cat "$automatic/key.pub")" > "$automatic/state/auto-release-signers"
{
  printf '%s\n' EA-DEPLOY-3 "$GITHUB_SHA" "$(cat "$release_dir/deployment-base-knowledge-only")"
  for service in API WEB BROWSER_RUNNER KNOWLEDGE_WORKER KNOWLEDGE_PREVIEW; do
    sed -n "s/^EA_RELEASE_${service}_IMAGE=//p" "$release_dir/release.env"
  done
} > "$automatic/request"
ssh-keygen -q -Y sign -f "$automatic/key" -n enterprise-agent-production-v1 "$automatic/request"
if ! {
  printf '%s\n' EA-AUTO-DEPLOY-1
  cat "$automatic/request"
  base64 -w0 "$automatic/request.sig"
  printf '\n'
} | PATH="$automatic/bin:$PATH" EA_DEPLOY_ROOT="$automatic/project" EA_DOCKER_BIN="$automatic/bin/docker-host" \
  bash "$automatic/state/auto-release.sh"; then
  if [[ -s "$automatic/state/latest-operation" ]]; then
    tail -n 100 "$(cat "$automatic/state/latest-operation")/operation.log"
  fi
  exit 1
fi
active_profile="$(cat "$automatic/state/current-release-profile")"
cmp deploy/production/receiver.sh "$automatic/state/releases/$active_profile/deploy/production/receiver.sh"
[[ "$(docker inspect --format '{{index .Config.Labels "io.enterprise-agent.release.profile"}}' "$(native_compose ps -q web)")" == managed ]]
check_web
check_message "$upgraded_db"
echo "自动发布入口已用真实容器验收接收器和 Compose 联合变更，并保留原有数据。"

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

for name in ("setup-cloud-release.cmd", "setup-knowledge-release.cmd", "windows-update.cmd"):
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
check_web
check_message "$upgraded_db"
sql "$upgraded_db" < "$retirement_fixture"
check_web
[[ "$(sql "$upgraded_db" -c "SELECT backend FROM knowledge_bases WHERE id = '$retirement_kb_id'")" == ragflow ]]
native_compose exec -T knowledge-worker python -c "$(cat "$knowledge_probe")" < "$knowledge_samples"
echo "纯原生发布镜像已验收 PostgreSQL、MinIO、Qdrant、BGE 嵌入和隔离 Office 转换。"

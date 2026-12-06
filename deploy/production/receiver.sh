#!/usr/bin/env bash
set -Eeuo pipefail
export MSYS2_ARG_CONV_EXCL='*'
export MSYS_NO_PATHCONV=1

scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
state="${EA_RELEASE_STATE_DIR:-$scripts}"
cd -- "${EA_DEPLOY_ROOT:-/d/project/enterprise-agent}"
project="$(pwd)"
compose_profile="${EA_RELEASE_PROFILE:-$project}"
previous_profile="${EA_PREVIOUS_PROFILE:-$project}"
browser_mode=0
native_mode=0
rollback_native=0
background=(knowledge-worker knowledge-preview)
docker_engine() {
  "${EA_DOCKER_BIN:-docker.exe}" --context desktop-linux "$@"
}
compose() {
  local -a arguments=(-p enterprise-agent)
  local application_env_path="${EA_DEPLOY_ENV_FILE:-.env}"
  if [[ "$compose_profile" != "$project" ]]; then
    arguments+=(--env-file "$(native_path "$project/.env")")
    application_env_path="$(native_path "$project/.env")"
  fi
  EA_DEPLOY_ENV_FILE="$application_env_path" docker_engine compose "${arguments[@]}" \
    -f "$(profile_file compose.yaml)" -f "$(profile_file compose.funnel.yaml)" "$@"
}
browser_compose() {
  if (( browser_mode )); then
    compose --env-file .env --env-file "$(native_path "$state/browser.env")" -f "$(profile_file compose.browser.yaml)" "$@"
  else
    compose "$@"
  fi
}
native_compose() {
  EA_DEPLOY_RAGFLOW_COMPOSE=./deploy/knowledge/no-legacy.yaml compose \
    --env-file .env --env-file "$(native_path "$state/browser.env")" \
    --env-file "$(profile_file deploy/knowledge/embedding.env)" --env-file "$(native_path "$state/knowledge.env")" \
    -f "$(profile_file compose.knowledge.yaml)" -f "$(profile_file compose.knowledge-only.yaml)" \
    -f "$(profile_file compose.knowledge-only-funnel.yaml)" -f "$(profile_file compose.browser.yaml)" \
    -f "$(profile_file compose.knowledge-embedding.yaml)" "$@"
}
release_compose() {
  if (( native_mode )); then native_compose "$@"; else browser_compose "$@"; fi
}
sql() {
  compose exec -T db sh -ec 'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
}
office_cutover_check() {
  local reserve="${1:-false}" result
  [[ "$reserve" == true || "$reserve" == false ]] || return 1
  # 与 KnowledgeEditingService.session 共用事务锁，避免检查后又创建编辑会话。
  result="$(sql <<SQL
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '15s';
SELECT to_regclass('public.knowledge_edit_drafts') IS NOT NULL AS has_office,
       $reserve AS reserve_office_release \gset
\if :has_office
  \if :reserve_office_release
    SELECT pg_advisory_xact_lock(1330005571, 1) AS office_lock \gset
  \endif
  SELECT count(*) AS active_office_work, count(*) = 0 AS office_is_idle
  FROM knowledge_edit_drafts WHERE office_open OR status = 'finalizing' \gset
  \if :reserve_office_release
    \if :office_is_idle
      INSERT INTO system_metadata (key, value)
      VALUES ('knowledge_editor_release_hold', (extract(epoch from clock_timestamp())::bigint + 3600)::text)
      ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
      RETURNING value AS office_release_deadline \gset
      SELECT 'reserved:' || :'office_release_deadline';
    \else
      SELECT 'busy:' || :active_office_work;
    \endif
  \else
    SELECT 'checked:' || :active_office_work;
  \endif
\else
  SELECT 'legacy';
\endif
COMMIT;
SQL
  )" || return 1
  result="$(tr -d '\r' <<< "$result")"
  if [[ "$result" =~ ^reserved:([0-9]+)$ && "$reserve" == true ]]; then
    office_release_deadline="${BASH_REMATCH[1]}"
  elif [[ "$result" == legacy || ("$result" == checked:0 && "$reserve" == false) ]]; then
    return 0
  elif [[ "$result" =~ ^(checked|busy):([1-9][0-9]*)$ ]]; then
    printf 'STOP: %s online documents are editing or waiting for final save. Retry after they finish.\n' \
      "${BASH_REMATCH[2]}" >&3
    return 75
  else
    printf 'STOP: the online document release check returned an unexpected result.\n' >&3
    return 1
  fi
}
release_office_hold() {
  [[ -z "$office_release_deadline" ]] && return 0
  printf "DELETE FROM system_metadata WHERE key = 'knowledge_editor_release_hold' AND value = '%s';\n" \
    "$office_release_deadline" | sql >/dev/null
}
native_path() {
  if command -v cygpath >/dev/null; then
    cygpath -am "$1"
  else
    printf '%s\n' "$1"
  fi
}
profile_file() {
  if [[ "$compose_profile" == "$project" ]]; then printf '%s\n' "$1"
  else native_path "$compose_profile/$1"; fi
}
current_main() {
  git ls-remote https://github.com/fengshen317/enterprise-agent.git refs/heads/main | cut -f1
}
health() {
  local response page
  response="$(curl --fail --silent --show-error --retry 4 --retry-connrefused --retry-delay 2 --max-time 6 "http://$origin/api/health/ready")" || return
  grep -Eq '"status"[[:space:]]*:[[:space:]]*"ready"' <<< "$response" || return
  page="$(curl --fail --silent --show-error --max-time 8 "http://$origin/login")" || return
  [[ "$page" == *'<div id="app">'* ]]
}
container_image() {
  local id
  id="$(release_compose ps -q "$1" | tr -d '\r')" || return
  [[ "$id" =~ ^[a-f0-9]+$ ]] || return 1
  docker_engine inspect --format "$2" "$id" | tr -d '\r'
}
write_override() {
  local api="$1" web="$2" runner="${3:-}" worker="${4:-}" preview="${5:-}"
  printf 'services:\n  api:\n    build: !reset null\n    image: "%s"\n  web:\n    build: !reset null\n    image: "%s"\n' "$api" "$web"
  if [[ -z "$worker" ]]; then
    printf '  ragflow-init:\n    build: !reset null\n    image: "%s"\n' "$api"
  else
    printf '  knowledge-worker:\n    build: !reset null\n    image: "%s"\n  knowledge-preview:\n    build: !reset null\n    image: "%s"\n' "$worker" "$preview"
  fi
  if [[ -n "$runner" ]]; then
    printf '  browser-runner:\n    build: !reset null\n    image: "%s"\n' "$runner"
  fi
}
knowledge_health() {
  [[ "$(container_image knowledge-objects '{{.State.Health.Status}}')" == healthy ]] &&
  [[ "$(container_image knowledge-vectors '{{.State.Health.Status}}')" == healthy ]] &&
  [[ "$(container_image knowledge-embedding '{{.State.Status}}')" == running ]] &&
  [[ "$(container_image knowledge-worker '{{.State.Status}}')" == running ]] &&
  [[ "$(container_image knowledge-preview '{{.State.Status}}')" == running ]]
}
stop_legacy_knowledge() {
  local service id
  local compose_profile="$previous_profile"
  local -a services=()
  while IFS= read -r service; do
    if [[ "$service" == ragflow || "$service" == ragflow-* ]]; then services+=("$service"); fi
  done < <(compose config --services | tr -d '\r')
  ((${#services[@]})) || return 1
  # 保留所有旧卷及容器，回退可以用原配置重新启动。
  compose stop -t 30 "${services[@]}" || return
  for service in "${services[@]}"; do
    id="$(compose ps --status running -q "$service" | tr -d '\r')" || return
    [[ -z "$id" ]] || return 1
  done
}
browser_health() {
  # 用不存在的会话验证 API 到运行器的私网和令牌，全程无需访问业务网站。
  release_compose exec -T api python - <<'PY'
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet

from app.core.config import Settings

settings = Settings()
assert settings.browser_pilot_enabled
Fernet(settings.browser_state_key.get_secret_value().encode())
response = httpx.get(
    f"{settings.browser_runner_url.rstrip('/')}/sessions/{uuid4()}/frame",
    headers={"Authorization": f"Bearer {settings.browser_runner_token.get_secret_value()}"},
    timeout=5,
    trust_env=False,
)
assert response.status_code == 404 and response.json().get("code") == "session_gone"
PY
}
browser_smoke() {
  release_compose exec -T browser-runner python - <<'PY'
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(chromium_sandbox=True, timeout=10_000)
    try:
        page = browser.new_page()
        page.set_content("<title>browser release check</title>")
        assert page.title() == "browser release check"
    finally:
        browser.close()
PY
}
backup() {
  local output="$1"
  compose exec -T db sh -ec 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$output"
  [[ -s "$output" ]]
  compose exec -T db pg_restore --list < "$output" > "$output.contents"
  compose exec -T db pg_restore --file=/dev/null < "$output"
  sha256sum "$output" > "$output.sha256"
}
snapshot() {
  sql <<SQL
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SELECT 'users=' || count(*) FROM users WHERE created_at < to_timestamp($cutoff);
SELECT 'workspaces=' || count(*) FROM workspaces WHERE created_at < to_timestamp($cutoff);
SELECT 'conversations=' || count(*) FROM conversations WHERE created_at < to_timestamp($cutoff);
SELECT 'messages=' || count(*) FROM messages WHERE created_at < to_timestamp($cutoff);
SELECT 'message_sample=' || COALESCE(md5(string_agg(md5(id::text || content), ',' ORDER BY id)), 'empty')
FROM (SELECT id, content FROM messages WHERE created_at < to_timestamp($cutoff) ORDER BY id LIMIT 30) AS sample;
COMMIT;
SQL
}

IFS= read -r protocol
case "$protocol" in
  EA-VERIFY-3|EA-DEPLOY-3|EA-VERIFY-2|EA-DEPLOY-2)
    browser_mode=1
    if [[ ! -s "$state/browser.env" || ! -s "$(profile_file compose.browser.yaml)" ]] \
      || ! browser_compose config --quiet >/dev/null 2>&1; then
      printf 'STOP: install the browser Compose file and provision the protected browser.env on the deployment host.\n'
      exit 65
    fi
    ;;
  EA-DEPLOY-1)
    if [[ -e "$state/browser.env" ]]; then
      printf 'STOP: browser deployment is configured and requires EA-DEPLOY-2.\n'
      exit 65
    fi
    ;;
  EA-VERIFY-1) ;;
  *) exit 64 ;;
esac
case "$protocol" in
  EA-VERIFY-3|EA-DEPLOY-3)
    native_mode=1
    if [[ ! -s "$state/knowledge.env" ]] || ! native_compose config --quiet >/dev/null 2>&1; then
      printf 'STOP: run the native knowledge setup on the deployment host.\n'
      exit 65
    fi
    ;;
  EA-DEPLOY-2)
    if [[ -e "$state/knowledge.env" ]]; then
      printf 'STOP: native knowledge is configured and requires EA-DEPLOY-3.\n'
      exit 65
    fi
    ;;
esac
if [[ "$protocol" == EA-VERIFY-* ]]; then
  origin="$(compose port web 8080 | tr -d '\r')"
  [[ "$origin" =~ ^127\.0\.0\.1:[0-9]+$ ]]
  health
  printf 'PASS: production receiver, Docker and HTTP readiness.\n'
  if (( browser_mode )); then
    printf 'PASS: production receiver supports browser deployment protocol 2.\n'
  fi
  if (( native_mode )); then
    printf 'PASS: production receiver supports native knowledge deployment protocol 3.\n'
  fi
  exit 0
fi
IFS= read -r commit
IFS= read -r base
IFS= read -r api
IFS= read -r web
browser=
worker=
preview=
fingerprint_args=()
[[ "$commit" =~ ^[a-f0-9]{40}$ && "$base" =~ ^[a-f0-9]{64}$ ]] || exit 64
registry='ghcr.io/fengshen317/enterprise-agent-release-test'
[[ "$api" =~ ^"$registry"-api@sha256:[a-f0-9]{64}$ && "$web" =~ ^"$registry"-web@sha256:[a-f0-9]{64}$ ]] || exit 64
if (( browser_mode )); then
  IFS= read -r browser
  [[ "$browser" =~ ^"$registry"-browser-runner@sha256:[a-f0-9]{64}$ ]] || exit 64
  fingerprint_args+=(--with-browser)
fi
if (( native_mode )); then
  IFS= read -r worker
  IFS= read -r preview
  [[ "$worker" =~ ^"$registry"-api@sha256:[a-f0-9]{64}$ &&
    "$preview" =~ ^"$registry"-api@sha256:[a-f0-9]{64}$ &&
    "$worker" != "$api" && "$preview" != "$api" && "$worker" != "$preview" ]] || exit 64
  fingerprint_args=(--knowledge-only)
fi

head="$(current_main)"
[[ "$head" =~ ^[a-f0-9]{40}$ ]]
if [[ "$head" != "$commit" ]]; then
  printf 'SKIP: main has advanced, deploy its latest commit instead.\n'
  exit 0
fi
if [[ "$(cd "$compose_profile" && bash "$scripts/base-fingerprint.sh" "${fingerprint_args[@]}")" != "$base" ]]; then
  printf 'STOP: installed Compose or infrastructure files differ from this release. Review the deployment configuration first.\n'
  exit 65
fi
if [[ -e "$state/recovery-required" ]]; then
  printf 'STOP: the previous operation requires recovery on the deployment host.\n'
  exit 65
fi
if [[ "${EA_RELEASE_LOCK_HELD:-0}" != 1 ]] && ! mkdir "$state/deploy.lock"; then
  printf 'STOP: another update owns the host deployment lock.\n'
  exit 75
fi

phase=prepare
maintenance=0
ingress_stopped=0
office_release_deadline=
work=
old_browser=
old_worker=
old_preview=
native_dependencies_started=0
rollback_services=(api web)
exec 3>&1
restore_release() {
  local compose_profile="$previous_profile"
  if (( rollback_native )); then
    native_compose -f "$rollback_file" up -d --no-deps --no-build --pull never \
      --wait --wait-timeout 150 "${rollback_services[@]}" "${background[@]}" && browser_health && knowledge_health
  elif [[ -n "$old_browser" ]]; then
    browser_compose -f "$rollback_file" up -d --no-deps --no-build --pull never \
      --wait --wait-timeout 150 "${rollback_services[@]}" && browser_health
  else
    if (( browser_mode )); then
      release_compose -f "$next_file" stop browser-runner || return
    fi
    compose -f "$rollback_file" up -d --no-deps --no-build --pull never --wait --wait-timeout 150 api web
  fi
}
prepare_native_dependencies() {
  local override="$1"
  local service
  # Compose --wait 等待长驻服务。一次性初始化单独执行，以进程退出码判断是否完成。
  native_compose -f "$override" up -d --no-build --wait --wait-timeout 180 \
    knowledge-objects knowledge-vectors knowledge-embedding || return
  for service in knowledge-objects-init knowledge-embedding-config-init; do
    native_compose -f "$override" run --rm --no-deps -T "$service" </dev/null || return
  done
}
restore_native_dependencies() {
  local compose_profile="$previous_profile"
  prepare_native_dependencies "$rollback_file"
}
finish() {
  local result=$? revision
  trap - EXIT
  set +e
  # 仅编辑检查阶段的暂缓可以按原签名重试，隔离其他进程的退出码。
  if (( result == 75 )) && [[ "$phase" != check_office_activity && "$phase" != reserve_office_cutover &&
    "$phase" != confirm_office_idle ]]; then
    result=1
  fi
  if (( result != 0 && result != 75 )); then
    printf 'FAIL: %s. Evidence remains in the deployment host operations directory.\n' "$phase" >&3
  fi
  local dependencies_restored=1
  if (( result != 0 && native_dependencies_started && rollback_native )) && [[ "$previous_profile" != "$compose_profile" ]]; then
    restore_native_dependencies || dependencies_restored=0
  fi
  if (( !dependencies_restored && !maintenance )); then
    printf '%s\n' "$work" > "$state/recovery-required"
    printf 'RECOVERY REQUIRED: the original knowledge dependencies could not be restored.\n' >&3
    result=1
  fi
  if (( result != 0 && maintenance )); then
    release_compose -f "$next_file" stop web api
    if (( native_mode )); then release_compose -f "$next_file" stop "${background[@]}"; fi
    revision="$(printf 'SELECT version_num FROM alembic_version;\n' | sql | tr -d '\r')"
    if (( dependencies_restored )) && [[ "$revision" == "$old_revision" ]] \
      && restore_release && health; then
      printf '%s\n' "$rollback_file" > "$state/current-compose-override"
      printf 'ROLLBACK OK: previous services are serving on the original schema.\n' >&3
    else
      if (( browser_mode )); then
        release_compose -f "$next_file" stop browser-runner
      fi
      printf '%s\n' "$work" > "$state/recovery-required"
      printf 'RECOVERY REQUIRED: backups and old images are preserved for recovery.\n' >&3
    fi
  elif (( result != 0 && ingress_stopped )); then
    if release_compose start web && health; then
      printf 'PASS: the previous web ingress is available again.\n' >&3
    else
      printf '%s\n' "$work" > "$state/recovery-required"
      printf 'RECOVERY REQUIRED: the previous web ingress could not be restarted.\n' >&3
      result=1
    fi
  fi
  if ! release_office_hold; then
    printf 'STOP: the temporary online editing hold could not be cleared. It expires automatically.\n' >&3
    result=1
  fi
  if [[ -n "$work" ]]; then
    printf '%s\n' "$result" > "$work/exit-status"
  fi
  if [[ "${EA_RELEASE_LOCK_HELD:-0}" != 1 ]]; then rmdir "$state/deploy.lock"; fi
  exit "$result"
}
trap finish EXIT
trap 'exit 130' INT TERM HUP
umask 077
mkdir -p "$state/operations"
work="$(mktemp -d "$state/operations/$commit.XXXXXX")"
printf '%s\n' "$work" > "$state/latest-operation"
exec >"$work/operation.log" 2>&1
printf 'Deployment evidence: %s\n' "$(basename -- "$work")" >&3
origin="$(compose port web 8080 | tr -d '\r')"
[[ "$origin" =~ ^127\.0\.0\.1:[0-9]+$ ]]
health
old_api="$(container_image api '{{.Image}}')"
old_web="$(container_image web '{{.Image}}')"
images=("$api" "$web")
matching_browser=1
matching_knowledge=1
if (( browser_mode )); then
  images+=("$browser")
  if [[ -n "$(release_compose ps -q browser-runner | tr -d '\r')" ]]; then
    old_browser="$(container_image browser-runner '{{.Image}}')"
    rollback_services=(browser-runner api web)
  fi
  if [[ -z "$old_browser" ]] || [[ "$(container_image browser-runner '{{.Config.Image}}')" != "$browser" ]] \
    || ! browser_health; then
    matching_browser=0
  fi
fi
if (( native_mode )); then
  images+=("$worker" "$preview")
  old_worker="$(container_image knowledge-worker '{{.Image}}' || true)"
  old_preview="$(container_image knowledge-preview '{{.Image}}' || true)"
  if [[ -n "$old_worker" && -n "$old_preview" ]]; then rollback_native=1; fi
  if (( ! rollback_native )) || [[ "$(container_image knowledge-worker '{{.Config.Image}}')" != "$worker" ||
    "$(container_image knowledge-preview '{{.Config.Image}}')" != "$preview" ]] || ! knowledge_health; then
    matching_knowledge=0
  fi
fi
if { [[ "$previous_profile" == "$compose_profile" ]] || [[ "${previous_profile##*/}" == "$commit."* ]]; } \
  && (( matching_browser && matching_knowledge )) \
  && [[ "$(container_image api '{{.Config.Image}}')" == "$api" && "$(container_image web '{{.Config.Image}}')" == "$web" ]]; then
  if (( native_mode )); then stop_legacy_knowledge; fi
  printf 'PASS: the requested images are already running and healthy.\n' >&3
  exit 0
fi

phase=check_office_activity
office_cutover_check
phase=anonymous_registry_setup
desktop_endpoint="$(docker_engine context inspect desktop-linux --format '{{.Endpoints.docker.Host}}' | tr -d '\r')"
[[ "$desktop_endpoint" == 'npipe:////./pipe/dockerDesktopLinuxEngine' ]]
mkdir "$work/anonymous-docker"
# 空的 GHCR 条目会保留匿名拉取，并阻止 Windows CLI 自动选择凭据助手。
printf '%s\n' '{"auths":{"ghcr.io":{}}}' > "$work/anonymous-docker/config.json"
anonymous_config="$(native_path "$work/anonymous-docker")"

for image in "${images[@]}"; do
  phase=pull
  env -u DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_AUTH_CONFIG "${EA_DOCKER_BIN:-docker.exe}" \
    --config "$anonymous_config" --host "$desktop_endpoint" image pull --platform linux/amd64 "$image"
  phase=check_image_revision
  [[ "$(docker_engine image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image" | tr -d '\r')" == "$commit" ]]
  if (( native_mode )); then
    case "$image" in
      "$worker") role=knowledge-worker ;;
      "$preview") role=knowledge-preview ;;
      *) continue ;;
    esac
    [[ "$(docker_engine image inspect --format '{{index .Config.Labels "org.opencontainers.image.title"}}' "$image" | tr -d '\r')" == "$role" ]]
  fi
done
phase=prepare_migration
old_revision="$(printf 'SELECT version_num FROM alembic_version;\n' | sql | tr -d '\r')"
[[ "$old_revision" =~ ^[a-zA-Z0-9_]+$ ]]
new_revision="$(docker_engine run --rm --pull never --network none --entrypoint alembic "$api" heads | tr -d '\r' | awk 'NF { print $1 }')"
[[ "$new_revision" =~ ^[a-zA-Z0-9_]+$ ]]
docker_engine run --rm --pull never --network none --entrypoint alembic "$api" history -r "$old_revision:head"
suffix="$(basename -- "$work" | tr '[:upper:]' '[:lower:]')"
docker_engine image tag "$old_api" "ea-prod-rollback-api:$suffix"
docker_engine image tag "$old_web" "ea-prod-rollback-web:$suffix"
rollback_browser=
rollback_worker=
rollback_preview=
if [[ -n "$old_browser" ]]; then
  rollback_browser="ea-prod-rollback-browser:$suffix"
  docker_engine image tag "$old_browser" "$rollback_browser"
fi
if (( rollback_native )); then
  rollback_worker="ea-prod-rollback-knowledge-worker:$suffix"
  rollback_preview="ea-prod-rollback-knowledge-preview:$suffix"
  docker_engine image tag "$old_worker" "$rollback_worker"
  docker_engine image tag "$old_preview" "$rollback_preview"
fi
write_override "$api" "$web" "$browser" "$worker" "$preview" > "$work/compose.release-selected.yaml"
write_override "ea-prod-rollback-api:$suffix" "ea-prod-rollback-web:$suffix" "$rollback_browser" "$rollback_worker" "$rollback_preview" \
  > "$work/compose.release-rollback.yaml"
next_file="$(native_path "$work/compose.release-selected.yaml")"
rollback_file="$(native_path "$work/compose.release-rollback.yaml")"
release_compose -f "$next_file" config --quiet
(
  compose_profile="$previous_profile"
  if (( rollback_native )); then
    native_compose -f "$rollback_file" config --quiet
  elif [[ -n "$old_browser" ]]; then
    browser_compose -f "$rollback_file" config --quiet
  else
    compose -f "$rollback_file" config --quiet
  fi
)

if (( native_mode )); then
  phase=prepare_native_dependencies
  native_dependencies_started=1
  prepare_native_dependencies "$next_file"
  native_compose -f "$next_file" run --rm --no-deps -T --entrypoint python api - <<'PY'
import asyncio

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.services.knowledge_vectors import KnowledgeVectors

async def main() -> None:
    """在维护窗口前等待首次加载权重并验证生成向量。"""
    settings = Settings()
    vectors = KnowledgeVectors(settings)
    try:
        async with asyncio.timeout(180):
            for attempt in range(24):
                try:
                    await vectors.embed(settings.knowledge_embedding_model, ["知识库部署向量检查"])
                    return
                except ApplicationError as exc:
                    if exc.code != "KNOWLEDGE_EMBEDDING_UNAVAILABLE" or attempt == 23:
                        raise
                    await asyncio.sleep(5)
    finally:
        await vectors.aclose()

asyncio.run(main())
PY
fi
phase=backup
backup "$work/postgres-before-switch.dump"
printf 'PASS: online PostgreSQL backup is fully readable.\n' >&3
phase=wait_for_work
for attempt in {1..12}; do
  active="$(printf "%s\n" "SELECT (SELECT count(*) FROM runs WHERE status IN ('pending','running')) + (SELECT count(*) FROM task_runs WHERE status IN ('pending','running'));" | sql | tr -d '\r')"
  [[ "$active" =~ ^[0-9]+$ ]]
  if [[ "$active" == 0 ]]; then
    break
  fi
  sleep 5
done
[[ "$active" == 0 ]]
head="$(current_main)"
[[ "$head" =~ ^[a-f0-9]{40}$ ]]
if [[ "$head" != "$commit" ]]; then
  printf 'SKIP: main changed while preparing. Current services remain available.\n' >&3
  exit 0
fi

phase=reserve_office_cutover
office_cutover_check true
phase=stop_ingress
ingress_stopped=1
release_compose stop -t 30 web
phase=confirm_office_idle
office_cutover_check
phase=stop_api
maintenance=1
release_compose stop -t 30 api
if (( rollback_native )); then release_compose stop -t 30 "${background[@]}"; fi
phase=maintenance_backup
cutoff="$(printf 'SELECT extract(epoch from clock_timestamp())::numeric(20,6);\n' | sql | tr -d '\r')"
[[ "$cutoff" =~ ^[0-9]+\.[0-9]{6}$ ]]
snapshot > "$work/data-before.txt"
backup "$work/postgres-at-cutover.dump"
printf 'PASS: maintenance-window PostgreSQL backup is fully readable.\n' >&3
if (( browser_mode )); then
  phase=start_browser
  release_compose -f "$next_file" up -d --no-deps --no-build --pull never --wait --wait-timeout 150 browser-runner
  browser_smoke
fi
phase=start_api
release_compose -f "$next_file" up -d --no-deps --no-build --pull never --wait --wait-timeout 150 api
[[ "$(printf 'SELECT version_num FROM alembic_version;\n' | sql | tr -d '\r')" == "$new_revision" ]]
phase=check_data
snapshot > "$work/data-after.txt"
cmp "$work/data-before.txt" "$work/data-after.txt"
if (( browser_mode )); then
  phase=check_browser
  browser_health
  [[ "$(container_image browser-runner '{{.Config.Image}}')" == "$browser" ]]
fi
if (( native_mode )); then
  phase=start_native_workers
  native_compose -f "$next_file" up -d --no-deps --no-build --pull never --wait --wait-timeout 150 "${background[@]}"
  knowledge_health
  [[ "$(container_image knowledge-worker '{{.Config.Image}}')" == "$worker" ]]
  [[ "$(container_image knowledge-preview '{{.Config.Image}}')" == "$preview" ]]
fi
phase=start_web
release_compose -f "$next_file" up -d --no-deps --no-build --pull never --wait --wait-timeout 150 web
health
[[ "$(container_image api '{{.Config.Image}}')" == "$api" ]]
[[ "$(container_image web '{{.Config.Image}}')" == "$web" ]]
printf '%s\n' "$next_file" > "$state/current-compose-override"
if [[ "$compose_profile" != "$project" ]]; then
  printf '%s\n' "${compose_profile##*/}" > "$work/current-release-profile"
  mv -f -- "$work/current-release-profile" "$state/current-release-profile"
fi
maintenance=0
ingress_stopped=0
if (( native_mode )); then
  phase=stop_legacy_knowledge
  stop_legacy_knowledge
  printf 'PASS: native knowledge services are running and legacy RAGFlow containers are stopped.\n' >&3
fi
if (( browser_mode )); then
  printf 'PASS: production browser runner and API connection verified at %s.\n' "$commit" >&3
fi
printf 'PASS: production API, Web and existing data verified at %s.\n' "$commit" >&3

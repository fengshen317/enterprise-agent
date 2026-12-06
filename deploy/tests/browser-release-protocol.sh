#!/usr/bin/env bash
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
export MOCK_GIT="$(command -v git)"
temp_root="$(cd -- "${TMPDIR:-/tmp}" && pwd -P)"
work="$(mktemp -d "$temp_root/ea-production-protocol.XXXXXXXX")"
[[ "$work" == "$temp_root"/ea-production-protocol.* && -d "$work" && ! -L "$work" ]]
trap 'cd "$repo"; find "$work" -depth -delete' EXIT
mkdir -p "$work/state" "$work/root/deploy/ragflow" "$work/bin"
cp "$repo/deploy/production/"{receiver.sh,base-fingerprint.sh} "$work/state/"
cp "$repo/"{compose.yaml,compose.funnel.yaml,compose.browser.yaml} "$work/root/"
cp "$repo/deploy/init-service-passwords.py" "$work/root/deploy/"
cp "$repo/deploy/ragflow/"{compose.yaml,entrypoint.sh} "$work/root/deploy/ragflow/"
touch "$work/root/.env"
cat > "$work/bin/docker" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
case "$*" in
  *' context inspect '*) printf 'npipe:////./pipe/dockerDesktopLinuxEngine\n'; exit 0 ;;
  *' image pull '*|*' image tag '*) exit 0 ;;
  *' image inspect '*'.Config.Labels "org.opencontainers.image.title"'*)
    case "${*: -1}" in
      "${MOCK_WORKER:-unused}") echo knowledge-worker ;;
      "${MOCK_PREVIEW:-unused}") echo knowledge-preview ;;
      *) exit 70 ;;
    esac
    exit 0 ;;
  *' image inspect '*) printf '%s\n' "$MOCK_COMMIT"; exit 0 ;;
  *' run '*' heads') printf '0040 (head)\n'; exit 0 ;;
  *' run '*' history '*) exit 0 ;;
esac
shift 2
if [[ "$1" == inspect ]]; then
  case "$4" in
    a1) service=api ;;
    b1) service=web ;;
    c1) service=browser-runner ;;
    d1) service=knowledge-worker ;;
    e1) service=knowledge-preview ;;
    aa) service=knowledge-objects ;;
    bb) service=knowledge-vectors ;;
    cc) service=knowledge-embedding ;;
    *) exit 70 ;;
  esac
  case "$3:$service" in
    *State.Health.Status*:knowledge-objects|*State.Health.Status*:knowledge-vectors) echo healthy ;;
    *State.Health.Status*) exit 70 ;;
    *State.Status*) echo running ;;
    *) cat "$MOCK_STATE/$service" ;;
  esac
  exit
fi
[[ "$1" == compose ]]
shift
override=
while [[ "$1" == -p || "$1" == -f || "$1" == --env-file ]]; do
  if [[ "$1" == -f && "$2" == *compose.release-*.yaml ]]; then override="$2"; fi
  shift 2
done
case "$1" in
  config)
    if [[ "$2" == --services ]]; then printf 'api\nweb\nragflow\nragflow-objects\n';
    else [[ "$2" == --quiet ]]; fi
    ;;
  port) printf '127.0.0.1:18080\n' ;;
  ps)
    if [[ "$2" == --status ]]; then
      [[ ! -s "$MOCK_STATE/$5" ]] || echo 99
      exit 0
    fi
    [[ -s "$MOCK_STATE/$3" ]] || exit 0
    case "$3" in
      api) printf 'a1\n' ;;
      web) printf 'b1\n' ;;
      browser-runner) printf 'c1\n' ;;
      knowledge-worker) echo d1 ;;
      knowledge-preview) echo e1 ;;
      knowledge-objects) echo aa ;;
      knowledge-vectors) echo bb ;;
      knowledge-embedding) echo cc ;;
      *) exit 70 ;;
    esac
    ;;
  stop)
    printf '%s\n' "$*" >> "$MOCK_STATE/service-actions"
    if [[ " $* " == *' browser-runner '* ]]; then : > "$MOCK_STATE/browser-runner"; fi
    if [[ " $* " == *' ragflow '* ]]; then
      [[ -s "$MOCK_STATE/knowledge-worker" && -s "$MOCK_STATE/knowledge-preview" ]]
      : > "$MOCK_STATE/ragflow"
      : > "$MOCK_STATE/ragflow-objects"
    fi
    ;;
  start)
    printf '%s\n' "$*" >> "$MOCK_STATE/service-actions"
    [[ "${MOCK_START_FAIL:-0}" == 0 ]]
    ;;
  up)
    while [[ "$1" != --wait-timeout ]]; do shift; done
    shift 2
    for service; do
      case "$service" in
        knowledge-objects|knowledge-vectors|knowledge-embedding) echo running > "$MOCK_STATE/$service" ;;
        knowledge-objects-init|knowledge-embedding-config-init) exit 70 ;;
        *) awk -v service="$service" '$1 == service ":" {matched=1; next}
          matched && $1 == "image:" {gsub(/"/, "", $2); print $2; exit}' "$override" > "$MOCK_STATE/$service" ;;
      esac
    done
    ;;
  run)
    if [[ "${*: -1}" == knowledge-objects-init || "${*: -1}" == knowledge-embedding-config-init ]]; then
      [[ -s "$MOCK_STATE/knowledge-objects" ]]
    else
      cat >/dev/null; [[ "${MOCK_EMBED_FAIL:-0}" == 0 ]]
    fi
    ;;
  exec)
    case "$3:$4" in
      api:python) cat >/dev/null ;;
      browser-runner:python) cat >/dev/null; [[ "${MOCK_SMOKE_FAIL:-0}" == 0 ]] ;;
      db:pg_restore) cat >/dev/null ;;
      db:sh)
        if [[ "$*" == *pg_dump* ]]; then printf 'postgres fixture\n'; exit 0; fi
        sql="$(cat)"
        case "$sql" in
          *'DELETE FROM system_metadata'*'knowledge_editor_release_hold'*)
            printf 'clear office hold\n' >> "$MOCK_STATE/service-actions" ;;
          *knowledge_edit_drafts*'true AS reserve_office_release'*)
            printf '%s\n' "${MOCK_OFFICE_RESERVE_RESULT:-legacy}" ;;
          *knowledge_edit_drafts*'false AS reserve_office_release'*)
            if grep -Fxq 'stop -t 30 web' "$MOCK_STATE/service-actions" 2>/dev/null; then
              printf '%s\n' "${MOCK_OFFICE_CHECK_RESULT:-legacy}"
            else
              printf '%s\n' "${MOCK_OFFICE_EARLY_RESULT:-legacy}"
            fi ;;
          *task_runs*) printf '0\n' ;;
          *alembic_version*) printf '0040\n' ;;
          *clock_timestamp*) printf '100000.000000\n' ;;
          *'BEGIN READ ONLY'*) printf 'preserved data\n' ;;
          *) exit 70 ;;
        esac
        ;;
      *) exit 70 ;;
    esac
    ;;
  *) exit 70 ;;
esac
SH
cat > "$work/bin/curl" <<'SH'
#!/usr/bin/env bash
case "$*" in
  *'/api/health/ready') printf '{"status":"ready"}\n' ;;
  *'/login') printf '<div id="app"></div>\n' ;;
  *) exit 70 ;;
esac
SH
cat > "$work/bin/git" <<'SH'
#!/usr/bin/env bash
if [[ "$1" == ls-remote ]]; then
  printf '%s\trefs/heads/main\n' "$MOCK_COMMIT"
  exit 0
fi
args=("$@")
for index in "${!args[@]}"; do
  if [[ "${args[$index]}" == https://github.com/fengshen317/enterprise-agent.git ]]; then
    args[$index]="${MOCK_GIT_SOURCE:?}"
  fi
done
exec "$MOCK_GIT" "${args[@]}"
SH
chmod +x "$work/bin/"{docker,curl,git}
export EA_DEPLOY_ROOT="$work/root" EA_DOCKER_BIN="$work/bin/docker" PATH="$work/bin:$PATH"

receive() {
  printf '%s\n' "$@" | bash "$work/state/receiver.sh"
}
expect_rejection() {
  local expected="$1" status=0
  shift
  receive "$@" > "$work/result" || status=$?
  [[ "$status" == "$expected" && ! -e "$work/state/deploy.lock" ]]
}
receive EA-VERIFY-1 | grep -Fq 'HTTP readiness'
expect_rejection 65 EA-VERIFY-2
grep -Fq 'protected browser.env' "$work/result"
printf 'EA_BROWSER_ALLOWED_ORIGIN=https://example.invalid\n' > "$work/state/browser.env"
receive EA-VERIFY-2 | grep -Fq 'browser deployment protocol 2'
expect_rejection 65 EA-DEPLOY-1
grep -Fq 'requires EA-DEPLOY-2' "$work/result"

printf -v commit '%040d' 1
printf -v digest '%064d' 2
export MOCK_COMMIT="$commit" MOCK_STATE="$work/model"
registry='ghcr.io/fengshen317/enterprise-agent-release-test'
expect_rejection 64 EA-DEPLOY-2 "$commit" "$digest" "$registry-api@sha256:$digest" \
  "$registry-web@sha256:$digest" "example.invalid/browser-runner@sha256:$digest"

cd "$work/root"
legacy="$(bash "$work/state/base-fingerprint.sh")"
joint="$(bash "$work/state/base-fingerprint.sh" --with-browser)"
printf '\n# test fixture\n' >> compose.browser.yaml
[[ "$(bash "$work/state/base-fingerprint.sh")" == "$legacy" ]]
[[ "$(bash "$work/state/base-fingerprint.sh" --with-browser)" != "$joint" ]]
joint="$(bash "$work/state/base-fingerprint.sh" --with-browser)"
api="$registry-api@sha256:$digest"
web="$registry-web@sha256:$digest"
browser="$registry-browser-runner@sha256:$digest"

mkdir "$MOCK_STATE"
printf 'old-api\n' > "$MOCK_STATE/api"
printf 'old-web\n' > "$MOCK_STATE/web"
: > "$MOCK_STATE/service-actions"
MOCK_OFFICE_EARLY_RESULT=checked:2 expect_rejection 75 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq '2 online documents are editing or waiting for final save' "$work/result"
[[ ! -s "$MOCK_STATE/service-actions" ]]
MOCK_OFFICE_RESERVE_RESULT=busy:2 expect_rejection 75 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq '2 online documents are editing or waiting for final save' "$work/result"
[[ ! -s "$MOCK_STATE/service-actions" ]]
MOCK_OFFICE_RESERVE_RESULT=reserved:103600 MOCK_OFFICE_CHECK_RESULT=checked:1 \
  expect_rejection 75 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq 'previous web ingress is available again' "$work/result"
printf 'stop -t 30 web\nstart web\nclear office hold\n' > "$work/expected-office-actions"
cmp "$work/expected-office-actions" "$MOCK_STATE/service-actions"
[[ "$(cat "$MOCK_STATE/api")" == old-api && "$(cat "$MOCK_STATE/web")" == old-web ]]
[[ ! -e "$work/state/recovery-required" ]]
: > "$MOCK_STATE/service-actions"
MOCK_OFFICE_RESERVE_RESULT=reserved:103600 MOCK_OFFICE_CHECK_RESULT=checked:1 MOCK_START_FAIL=1 \
  expect_rejection 1 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq 'RECOVERY REQUIRED: the previous web ingress could not be restarted.' "$work/result"
cmp "$work/expected-office-actions" "$MOCK_STATE/service-actions"
mv "$work/state/recovery-required" "$work/office-ingress-recovery-evidence"

MOCK_SMOKE_FAIL=1 expect_rejection 1 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq 'ROLLBACK OK' "$work/result"
[[ ! -s "$MOCK_STATE/browser-runner" ]]
grep -Fq 'ea-prod-rollback-api:' "$MOCK_STATE/api"

printf 'old-browser\n' > "$MOCK_STATE/browser-runner"
MOCK_SMOKE_FAIL=1 expect_rejection 1 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq 'ROLLBACK OK' "$work/result"
grep -Fq 'ea-prod-rollback-browser:' "$MOCK_STATE/browser-runner"

: > "$MOCK_STATE/service-actions"
MOCK_OFFICE_RESERVE_RESULT=reserved:103600 MOCK_OFFICE_CHECK_RESULT=checked:0 \
  receive EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser" > "$work/result"
grep -Fq 'production browser runner and API connection verified' "$work/result"
grep -Fxq 'clear office hold' "$MOCK_STATE/service-actions"
[[ "$(cat "$MOCK_STATE/api")" == "$api" && "$(cat "$MOCK_STATE/web")" == "$web" ]]
[[ "$(cat "$MOCK_STATE/browser-runner")" == "$browser" ]]
printf 'PASS: 生产接收器协议、镜像来源、联合切换与首次/常规回滚验证通过。\n'

mkdir -p deploy/knowledge
for file in compose.knowledge.yaml compose.knowledge-only.yaml compose.knowledge-only-funnel.yaml \
  compose.knowledge-embedding.yaml deploy/knowledge/no-legacy.yaml deploy/knowledge/native-only.env \
  deploy/knowledge/embedding.env; do
  cp "$repo/$file" "$file"
done
standalone="$(bash "$work/state/base-fingerprint.sh" --knowledge-only)"
printf 'EA_KNOWLEDGE_S3_BUCKET=release-test\n' > "$work/state/knowledge.env"
printf -v worker_digest '%064d' 3
printf -v preview_digest '%064d' 4
export MOCK_WORKER="$registry-api@sha256:$worker_digest" MOCK_PREVIEW="$registry-api@sha256:$preview_digest"
printf 'old-legacy\n' > "$MOCK_STATE/ragflow"
printf 'old-legacy-objects\n' > "$MOCK_STATE/ragflow-objects"
request=(EA-DEPLOY-3 "$commit" "$standalone" "$api" "$web" "$browser" "$MOCK_WORKER" "$MOCK_PREVIEW")
MOCK_EMBED_FAIL=1 expect_rejection 1 "${request[@]}"
grep -Fq 'FAIL: prepare_native_dependencies' "$work/result"
[[ -s "$MOCK_STATE/ragflow" && ! -s "$MOCK_STATE/knowledge-worker" ]]
receive "${request[@]}" > "$work/result"
grep -Fq 'native knowledge services are running and legacy RAGFlow containers are stopped' "$work/result"
[[ "$(cat "$MOCK_STATE/knowledge-worker")" == "$MOCK_WORKER" ]]
[[ "$(cat "$MOCK_STATE/knowledge-preview")" == "$MOCK_PREVIEW" ]]
[[ ! -s "$MOCK_STATE/ragflow" && ! -s "$MOCK_STATE/ragflow-objects" ]]
printf 'PASS: 初次启用纯原生服务成功且 RAGFlow 已停止，模型探针失败时保留旧入口。\n'

# 用独立 Git 主分支和实签名覆盖取档、切换配置、故障回退与重试。
cp "$repo/deploy/production/auto-release.sh" "$work/state/"
printf 'EA_DEPLOY_DOMAIN=release-test.invalid\n' > "$work/root/.env"
cp -R "$work/root" "$work/upstream"
mkdir -p "$work/upstream/deploy/production"
cp "$repo/deploy/production/"{receiver.sh,base-fingerprint.sh} "$work/upstream/deploy/production/"
printf '\n# 本次演练使用的新接收器\n' >> "$work/upstream/deploy/production/receiver.sh"
printf '\n# 本次演练使用的新 Compose\n' >> "$work/upstream/compose.funnel.yaml"
"$MOCK_GIT" -C "$work/upstream" init -q -b main
"$MOCK_GIT" -C "$work/upstream" config core.autocrlf false
"$MOCK_GIT" -C "$work/upstream" add -- .
"$MOCK_GIT" -C "$work/upstream" -c user.name=rehearsal -c user.email=rehearsal@example.invalid commit -qm rehearsal
MOCK_GIT_SOURCE="$work/upstream"
if command -v cygpath >/dev/null; then MOCK_GIT_SOURCE="$(cygpath -am "$MOCK_GIT_SOURCE")"; fi
export MOCK_GIT_SOURCE
export MOCK_COMMIT
MOCK_COMMIT="$("$MOCK_GIT" -C "$work/upstream" rev-parse HEAD)"
new_fingerprint="$(cd "$work/upstream" && bash deploy/production/base-fingerprint.sh --knowledge-only)"
[[ "$new_fingerprint" != "$standalone" ]]
ssh-keygen -q -t ed25519 -N '' -f "$work/key"
printf 'enterprise-agent-production %s\n' "$(cat "$work/key.pub")" > "$work/state/auto-release-signers"
printf '%s\n' EA-DEPLOY-3 "$MOCK_COMMIT" "$new_fingerprint" "$api" "$web" "$browser" "$MOCK_WORKER" "$MOCK_PREVIEW" > "$work/request"
ssh-keygen -q -Y sign -f "$work/key" -n enterprise-agent-production-v1 "$work/request"
receive_auto() {
  { printf '%s\n' EA-AUTO-DEPLOY-1; cat "$1"; base64 < "$work/request.sig" | tr -d '\n\r'; printf '\n'; } \
    | bash "$work/state/auto-release.sh"
}
printf '%s\n' EA-AUTO-VERIFY-1 | bash "$work/state/auto-release.sh" | grep -Fq 'automatic release protocol 1'
sed "s/$new_fingerprint/$standalone/" "$work/request" > "$work/tampered"
if receive_auto "$work/tampered" > "$work/result" 2>&1; then exit 1; fi
grep -Fq 'signature could not be verified' "$work/result" || { cat "$work/result"; exit 1; }
[[ ! -e "$work/state/releases" && ! -e "$work/state/deploy.lock" ]]

if MOCK_SMOKE_FAIL=1 receive_auto "$work/request" > "$work/result" 2>&1; then exit 1; fi
grep -Fq 'ROLLBACK OK' "$work/result" || { cat "$work/result"; exit 1; }
[[ ! -e "$work/state/current-release-profile" && ! -e "$work/state/deploy.lock" ]]
[[ "$(bash "$work/state/base-fingerprint.sh" --knowledge-only)" == "$standalone" ]]

: > "$MOCK_STATE/service-actions"
auto_status=0
MOCK_OFFICE_EARLY_RESULT=checked:1 receive_auto "$work/request" > "$work/result" 2>&1 || auto_status=$?
[[ "$auto_status" == 75 && ! -e "$work/state/deploy.lock" && ! -s "$MOCK_STATE/service-actions" ]] \
  || { cat "$work/result"; exit 1; }

receive_auto "$work/request" > "$work/result" 2>&1 || { cat "$work/result"; exit 1; }
grep -Fq "production API, Web and existing data verified at $MOCK_COMMIT" "$work/result"
profile="$(cat "$work/state/current-release-profile")"
cmp "$work/upstream/compose.funnel.yaml" "$work/state/releases/$profile/compose.funnel.yaml"
cmp "$work/upstream/deploy/production/receiver.sh" "$work/state/releases/$profile/deploy/production/receiver.sh"
[[ ! -e "$work/state/deploy.lock" && "$(bash "$work/state/base-fingerprint.sh" --knowledge-only)" == "$standalone" ]]
receive_auto "$work/request" > "$work/result" 2>&1 || { cat "$work/result"; exit 1; }
grep -Fq 'requested images are already running and healthy' "$work/result"
[[ "$(cat "$work/state/current-release-profile")" == "$profile" ]]
printf 'PASS: 已签名的新版接收器和 Compose 已自动切换，签名错误、回滚、编辑暂缓和重复发布已验收。\n'

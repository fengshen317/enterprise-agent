#!/usr/bin/env bash
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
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
    *) exit 70 ;;
  esac
  cat "$MOCK_STATE/$service"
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
  config) [[ "$2" == --quiet ]] ;;
  port) printf '127.0.0.1:18080\n' ;;
  ps)
    [[ -s "$MOCK_STATE/$3" ]] || exit 0
    case "$3" in
      api) printf 'a1\n' ;;
      web) printf 'b1\n' ;;
      browser-runner) printf 'c1\n' ;;
      *) exit 70 ;;
    esac
    ;;
  stop)
    if [[ " $* " == *' browser-runner '* ]]; then : > "$MOCK_STATE/browser-runner"; fi
    ;;
  up)
    while [[ "$1" != --wait-timeout ]]; do shift; done
    shift 2
    for service; do
      awk -v service="$service" '$1 == service ":" {matched=1; next}
        matched && $1 == "image:" {gsub(/"/, "", $2); print $2; exit}' "$override" > "$MOCK_STATE/$service"
    done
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
[[ "$1" == ls-remote ]] || exit 70
printf '%s\trefs/heads/main\n' "$MOCK_COMMIT"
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
MOCK_SMOKE_FAIL=1 expect_rejection 1 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq 'ROLLBACK OK' "$work/result"
[[ ! -s "$MOCK_STATE/browser-runner" ]]
grep -Fq 'ea-prod-rollback-api:' "$MOCK_STATE/api"

printf 'old-browser\n' > "$MOCK_STATE/browser-runner"
MOCK_SMOKE_FAIL=1 expect_rejection 1 EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser"
grep -Fq 'ROLLBACK OK' "$work/result"
grep -Fq 'ea-prod-rollback-browser:' "$MOCK_STATE/browser-runner"

receive EA-DEPLOY-2 "$commit" "$joint" "$api" "$web" "$browser" > "$work/result"
grep -Fq 'production browser runner and API connection verified' "$work/result"
[[ "$(cat "$MOCK_STATE/api")" == "$api" && "$(cat "$MOCK_STATE/web")" == "$web" ]]
[[ "$(cat "$MOCK_STATE/browser-runner")" == "$browser" ]]
printf 'PASS: 生产接收器协议、镜像来源、联合切换与首次/常规回滚验证通过。\n'

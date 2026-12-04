#!/usr/bin/env bash
set -euo pipefail

profile="${1:?需要已验收的 Playwright 配置}"
repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
temp_root="$(cd -- "${TMPDIR:-/tmp}" && pwd -P)"
work="$(mktemp -d "$temp_root/ea-browser-bootstrap.XXXXXXXX")"
[[ "$work" == "$temp_root"/ea-browser-bootstrap.* && -d "$work" && ! -L "$work" ]]
trap 'cd "$repo"; find "$work" -depth -delete' EXIT
host="$work/host"
release="$work/release"
state="$work/state"
for target in "$host" "$release"; do
  mkdir -p "$target/deploy/ragflow"
  cp "$repo/"{compose.yaml,compose.funnel.yaml} "$target/"
  cp "$repo/deploy/init-service-passwords.py" "$target/deploy/"
  cp "$repo/deploy/ragflow/"{compose.yaml,entrypoint.sh} "$target/deploy/ragflow/"
done
mkdir -p "$release/deploy/production" "$state"
cp "$repo/compose.browser.yaml" "$release/"
cp "$repo/deploy/production/"{base-fingerprint.sh,stage-cloud-config.sh} "$release/deploy/production/"
cp "$profile" "$release/deploy/production/seccomp-playwright-1.60.0.json"
touch "$host/.env"
printf 'fixture\n' | tee "$state/windows-entry.cmd" "$state/receiver.sh" >/dev/null

cat > "$work/docker" <<'SH'
#!/usr/bin/env bash
case " $* " in
  *' exec -T api python - '*)
    cat >/dev/null
    printf 'generated\n' >> "$MOCK_LOG"
    printf 'EA_BROWSER_RUNNER_TOKEN=bootstrap-test-token\nEA_BROWSER_STATE_KEY=bootstrap-test-key\n'
    ;;
  *' config --quiet ') [[ "${MOCK_REJECT_CONFIG:-0}" == 0 ]] ;;
  *) exit 70 ;;
esac
SH
chmod +x "$work/docker"
export EA_DEPLOY_ROOT="$host" EA_PRODUCTION_STATE_DIR="$state" EA_DOCKER_BIN="$work/docker" MOCK_LOG="$work/docker.log"
setup="$release/deploy/production/stage-cloud-config.sh"
if printf '%s\n' 'https://example.invalid/#/report' | bash "$setup" daily-report >"$work/result" 2>&1; then
  exit 1
fi
[[ ! -e "$state/browser.env" && ! -e "$host/compose.browser.yaml" && ! -e "$state/deploy.lock" ]]
if printf '%s\n' 'https://example.invalid:8443' | MOCK_REJECT_CONFIG=1 bash "$setup" daily-report >"$work/result" 2>&1; then
  exit 1
fi
[[ ! -e "$state/browser.env" && ! -e "$host/compose.browser.yaml" && ! -e "$state/deploy.lock" ]]
: > "$MOCK_LOG"
printf '%s\n' 'https://example.invalid:8443' | bash "$setup" daily-report > "$work/result"
grep -Fqx 'EA_BROWSER_ALLOWED_ORIGIN=https://example.invalid:8443' "$state/browser.env"
grep -Fqx 'EA_BROWSER_LOGIN_PATH=/jswf/login' "$state/browser.env"
grep -Fqx 'EA_BROWSER_RUNNER_TOKEN=bootstrap-test-token' "$state/browser.env"
! grep -Fq 'bootstrap-test-token' "$work/result"
cmp "$host/compose.browser.yaml" "$release/compose.browser.yaml"
original="$(sha256sum "$state/browser.env")"
bash "$setup" daily-report </dev/null > "$work/result"
[[ "$(sha256sum "$state/browser.env")" == "$original" && "$(cat "$MOCK_LOG")" == generated ]]
bash "$setup" daily-report /ahyh/login </dev/null > "$work/result"
grep -Fqx 'EA_BROWSER_LOGIN_PATH=/ahyh/login' "$state/browser.env"
[[ "$(grep -c '^EA_BROWSER_LOGIN_PATH=' "$state/browser.env")" == 1 ]]
grep -Fqx 'EA_BROWSER_RUNNER_TOKEN=bootstrap-test-token' "$state/browser.env"
grep -Fqx 'EA_BROWSER_STATE_KEY=bootstrap-test-key' "$state/browser.env"
[[ "$(cat "$MOCK_LOG")" == generated ]]
[[ ! -s "$host/.env" && ! -e "$state/deploy.lock" ]]
printf 'PASS: 首次配置、失败重试和令牌保留通过。\n'

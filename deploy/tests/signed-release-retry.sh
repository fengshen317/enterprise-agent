#!/usr/bin/env bash
set -euo pipefail

sender="${1:?缺少待演练的发布发送脚本}"
fixture="$(mktemp -d)"
trap 'rm -f -- "$fixture"/{ssh,sleep,git,payload,calls,delays,result}; rmdir "$fixture"' EXIT
export PATH="$fixture:$PATH" EA_TEST_RELEASE_DIR="$fixture"
export GITHUB_REPOSITORY='example/fixture' GITHUB_SHA='1111111111111111111111111111111111111111'
printf '%s\n' EA-AUTO-DEPLOY-1 EA-DEPLOY-3 "$GITHUB_SHA" synthetic-signature > "$fixture/payload"

cat > "$fixture/ssh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" == '-T production.test deploy' ]]
cmp - "$EA_TEST_RELEASE_DIR/payload"
index="$(wc -l < "$EA_TEST_RELEASE_DIR/calls")"
printf 'called\n' >> "$EA_TEST_RELEASE_DIR/calls"
IFS=',' read -r -a statuses <<< "$MOCK_RELEASE_STATUSES"
exit "${statuses[$index]:?不应再次请求部署}"
SH
cat > "$fixture/sleep" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$1" >> "$EA_TEST_RELEASE_DIR/delays"
SH
cat > "$fixture/git" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ "$*" == 'ls-remote https://github.com/example/fixture.git refs/heads/main' ]]
printf '%s\trefs/heads/main\n' "$MOCK_RELEASE_HEAD"
SH
chmod +x "$fixture/"{ssh,sleep,git}

check_send() {
  local expected_status="$1" expected_calls="$2" expected_delays="$3" status=0
  : > "$fixture/calls"
  : > "$fixture/delays"
  MOCK_RELEASE_STATUSES="$4" MOCK_RELEASE_HEAD="$5" \
    bash "$sender" "$fixture/payload" -T production.test deploy > "$fixture/result" || status=$?
  [[ "$status" == "$expected_status" && $(wc -l < "$fixture/calls") -eq "$expected_calls" ]]
  [[ "$(paste -sd, "$fixture/delays")" == "$expected_delays" ]]
}

check_send 0 1 '' 0 "$GITHUB_SHA"
check_send 0 2 '15' 75,0 "$GITHUB_SHA"
check_send 0 1 '15' 75 '2222222222222222222222222222222222222222'
grep -Fq 'main 已前进' "$fixture/result"
check_send 75 5 '15,30,60,120' 75,75,75,75,75 "$GITHUB_SHA"
grep -Fq '::error::' "$fixture/result"
check_send 65 1 '' 65 "$GITHUB_SHA"
check_send 255 2 '15' 75,255 "$GITHUB_SHA"
printf 'PASS: 签名发布暂缓、原请求重试、主分支推进、重试用尽及 SSH 异常均已验收。\n'

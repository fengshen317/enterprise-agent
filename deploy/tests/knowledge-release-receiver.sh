#!/usr/bin/env bash
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
fixture="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/knowledge-receiver.XXXXXX")"
mkdir -p "$fixture/deploy/ragflow" "$fixture/deploy/knowledge" "$fixture/state" "$fixture/bin"
for file in compose.yaml compose.funnel.yaml compose.browser.yaml compose.knowledge.yaml compose.knowledge-only.yaml \
  compose.knowledge-only-funnel.yaml compose.knowledge-embedding.yaml deploy/init-service-passwords.py \
  deploy/ragflow/compose.yaml deploy/ragflow/entrypoint.sh deploy/knowledge/native-only.env \
  deploy/knowledge/no-legacy.yaml deploy/knowledge/embedding.env; do
  cp "$repo/$file" "$fixture/$file"
done
cd -- "$fixture"

cp "$repo/deploy/production/"{base-fingerprint.sh,receiver.sh} "$fixture/state/"
fingerprint="$fixture/state/base-fingerprint.sh"
receiver="$fixture/state/receiver.sh"
legacy="$(bash "$fingerprint")"
browser="$(bash "$fingerprint" --with-browser)"
standalone="$(bash "$fingerprint" --knowledge-only)"
[[ "$legacy" =~ ^[a-f0-9]{64}$ && "$browser" =~ ^[a-f0-9]{64}$ && "$legacy" != "$browser" ]]
[[ "$standalone" =~ ^[a-f0-9]{64}$ && "$standalone" != "$browser" ]]
printf '\n# 仅变更旧引擎配置。\n' >> deploy/ragflow/compose.yaml
[[ "$(bash "$fingerprint" --knowledge-only)" == "$standalone" ]]
[[ "$(bash "$fingerprint" --with-browser)" != "$browser" && "$(bash "$fingerprint")" != "$legacy" ]]
cp "$repo/deploy/ragflow/compose.yaml" deploy/ragflow/compose.yaml
printf '\n# 配置变动只应影响原生知识库的发布指纹。\n' >> compose.knowledge.yaml
[[ "$(bash "$fingerprint")" == "$legacy" && "$(bash "$fingerprint" --knowledge-only)" != "$standalone" ]]

cat > "$fixture/bin/docker" <<'SH'
#!/usr/bin/env bash
set -eu
case "$*" in
  *'config --quiet') exit 0 ;;
  *'port web 8080') echo '127.0.0.1:18080' ;;
  *) exit 70 ;;
esac
SH
cat > "$fixture/bin/curl" <<'SH'
#!/usr/bin/env bash
case "$*" in
  *'/api/health/ready') echo '{"status":"ready"}' ;;
  *'/login') echo '<div id="app"></div>' ;;
  *) exit 70 ;;
esac
SH
chmod +x "$fixture/bin/"{docker,curl}
export EA_DEPLOY_ROOT="$fixture"
export EA_DOCKER_BIN="$fixture/bin/docker" PATH="$fixture/bin:$PATH"
expect_rejection() {
  local protocol="$1" expected="$2" result=0 output
  output="$(printf '%s\n' "$protocol" | bash "$receiver")" || result=$?
  [[ "$result" == 65 && "$output" == *"$expected"* ]]
}
echo 'EA_BROWSER_ALLOWED_ORIGIN=https://example.invalid' > "$fixture/state/browser.env"
expect_rejection EA-VERIFY-3 'run the native knowledge setup'
expect_rejection EA-DEPLOY-3 'run the native knowledge setup'
echo 'EA_KNOWLEDGE_S3_BUCKET=release-test' > "$fixture/state/knowledge.env"
expect_rejection EA-DEPLOY-2 'requires EA-DEPLOY-3'
printf '%s\n' EA-VERIFY-3 | bash "$receiver" | grep -Fq 'supports native knowledge deployment protocol 3'
echo "纯原生知识库发布指纹与接收协议预检通过。"

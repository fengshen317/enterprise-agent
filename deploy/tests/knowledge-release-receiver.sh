#!/usr/bin/env bash
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
fixture="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/knowledge-receiver.XXXXXX")"
mkdir -p "$fixture/deploy/ragflow" "$fixture/deploy/knowledge"
for file in compose.yaml compose.funnel.yaml compose.knowledge.yaml compose.knowledge-only.yaml \
  compose.knowledge-only-funnel.yaml deploy/init-service-passwords.py deploy/ragflow/compose.yaml \
  deploy/ragflow/entrypoint.sh deploy/knowledge/native-only.env deploy/knowledge/no-legacy.yaml; do
  cp "$repo/$file" "$fixture/$file"
done
cd -- "$fixture"

fingerprint="$repo/deploy/production/base-fingerprint.sh"
receiver="$repo/deploy/production/receiver.sh"
legacy="$(bash "$fingerprint")"
native="$(bash "$fingerprint" --knowledge)"
standalone="$(bash "$fingerprint" --knowledge-only)"
[[ "$legacy" =~ ^[a-f0-9]{64}$ && "$native" =~ ^[a-f0-9]{64}$ && "$legacy" != "$native" ]]
[[ "$standalone" =~ ^[a-f0-9]{64}$ && "$standalone" != "$native" ]]
printf '\n# 仅变更旧引擎配置。\n' >> deploy/ragflow/compose.yaml
[[ "$(bash "$fingerprint" --knowledge-only)" == "$standalone" ]]
[[ "$(bash "$fingerprint" --knowledge)" != "$native" && "$(bash "$fingerprint")" != "$legacy" ]]
cp "$repo/deploy/ragflow/compose.yaml" deploy/ragflow/compose.yaml
printf '\n# 配置变动只应影响原生知识库的发布指纹。\n' >> compose.knowledge.yaml
[[ "$(bash "$fingerprint")" == "$legacy" && "$(bash "$fingerprint" --knowledge)" != "$native" ]]

# 使用不存在的 Docker 路径，证明拒绝发生在任何引擎操作之前。
export EA_DEPLOY_ROOT="$fixture"
export EA_DOCKER_BIN="$fixture/no-docker"
expect_rejection() {
  local protocol="$1" expected="$2" result=0 output
  output="$(printf '%s\n' "$protocol" | bash "$receiver")" || result=$?
  [[ "$result" == 65 && "$output" == *"$expected"* ]]
}
expect_rejection EA-DEPLOY-2 '.env.knowledge'
touch .env.knowledge-only
expect_rejection EA-DEPLOY-2 '.env.knowledge-only requires'
touch .env.knowledge
expect_rejection EA-DEPLOY-1 '.env.knowledge'
echo "原生知识库发布指纹和旧接收协议拒绝检查通过。"

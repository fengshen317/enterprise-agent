#!/usr/bin/env bash
set -euo pipefail
export MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1

native_path() {
  if command -v cygpath >/dev/null; then cygpath -am "$1"; else printf '%s\n' "$1"; fi
}
fail() {
  printf 'STOP: %s\n' "$1" >&2
  exit 1
}

scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
release="$(cd -- "$scripts/../.." && pwd)"
state="${EA_PRODUCTION_STATE_DIR:-$(native_path "${ProgramData:-C:/ProgramData}")/ssh/enterprise-agent-auto}"
project="${EA_DEPLOY_ROOT:-/d/project/enterprise-agent}"
[[ -s "$state/browser.env" && -s "$state/windows-entry.cmd" && -s "$project/.env" ]] \
  || fail '请在已经启用联合发布的生产 Windows 主机执行。'
cd -- "$project"
[[ -s compose.browser.yaml ]] || fail '缺少已上线的云浏览器 Compose 配置。'
cmp -s <(sed 's/\r$//' compose.browser.yaml) <(sed 's/\r$//' "$release/compose.browser.yaml") \
  || fail '生产云浏览器 Compose 与发布包版本不同，请先核对基础设施。'
expected="$(cd "$release" && bash "$scripts/base-fingerprint.sh" --knowledge-only)"
[[ "$expected" =~ ^[a-f0-9]{64}$ ]] || fail '发布包的原生配置不完整。'
if [[ -f "$release/deployment-base-knowledge-only" ]]; then
  [[ "$expected" == "$(cat "$release/deployment-base-knowledge-only")" ]] || fail '发布包指纹不一致。'
fi
mkdir "$state/deploy.lock" || fail '生产机已有部署或配置操作。'
trap 'rmdir "$state/deploy.lock"' EXIT
umask 077

engine() { "${EA_DOCKER_BIN:-docker.exe}" --context desktop-linux "$@"; }
base_args=(-p enterprise-agent --env-file .env -f compose.yaml -f compose.funnel.yaml)
env_file="$state/knowledge.env"
if [[ ! -s "$env_file" ]]; then
  # 凭据在生产机生成，输出只写入受保护的部署目录。
  env_file="$(mktemp "$state/knowledge.staging.XXXXXXXX")"
  engine compose "${base_args[@]}" exec -T api python - <<'PY' > "$env_file"
from secrets import token_urlsafe

for name in ("MINIO_ROOT_PASSWORD", "S3_SECRET_KEY", "QDRANT_KEY"):
    print(f"EA_KNOWLEDGE_{name}={token_urlsafe(36)}")
print("EA_KNOWLEDGE_MINIO_ROOT_USER=sequence-storage-admin")
print("EA_KNOWLEDGE_S3_ACCESS_KEY=sequence-knowledge-app")
print("EA_KNOWLEDGE_S3_BUCKET=sequence-documents")
PY
fi

# 保留原有 Compose 入口和卷名，将旧引擎 include 变为按模式选择。
backup="$(mktemp -d "$state/knowledge-config-before.XXXXXXXX")"
for file in compose.yaml deploy/init-service-passwords.py; do
  mkdir -p "$backup/$(dirname -- "$file")"
  cp -- "$file" "$backup/$file"
done
mkdir -p deploy/knowledge
for file in compose.yaml deploy/init-service-passwords.py compose.knowledge.yaml compose.knowledge-only.yaml \
  compose.knowledge-only-funnel.yaml compose.knowledge-embedding.yaml deploy/knowledge/no-legacy.yaml \
  deploy/knowledge/native-only.env deploy/knowledge/embedding.env; do
  if [[ ! "$release/$file" -ef "$file" ]]; then cp -- "$release/$file" "$file"; fi
done
[[ "$(bash "$scripts/base-fingerprint.sh" --knowledge-only)" == "$expected" ]] || fail '部署机 Compose 指纹不一致。'
EA_DEPLOY_RAGFLOW_COMPOSE=./deploy/knowledge/no-legacy.yaml engine compose "${base_args[@]}" \
  --env-file "$(native_path "$state/browser.env")" --env-file deploy/knowledge/embedding.env \
  --env-file "$(native_path "$env_file")" -f compose.knowledge.yaml -f compose.knowledge-only.yaml \
  -f compose.knowledge-only-funnel.yaml -f compose.browser.yaml -f compose.knowledge-embedding.yaml \
  config --quiet >/dev/null 2>&1 || fail '纯原生 Compose 配置未通过检查。'
if [[ "$env_file" != "$state/knowledge.env" ]]; then mv -- "$env_file" "$state/knowledge.env"; fi
printf 'PASS: native knowledge settings staged.\n'

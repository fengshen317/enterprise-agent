#!/usr/bin/env bash
set -euo pipefail
export MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1
umask 077

fail() { printf 'STOP: %s\n' "$*" >&2; exit 65; }
scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
program_data="$(cygpath -u "${ProgramData:?}")"
state="$program_data/ssh/enterprise-agent-auto"
project=/d/project/enterprise-agent
[[ -s "$state/windows-entry.cmd" && -s "$state/receiver.sh" && -s "$state/browser.env" && -s "$project/.env" ]] \
  || fail 'The original production receiver and browser settings must be installed.'
[[ ! -e "$state/recovery-required" ]] || fail 'Previous release requires host recovery.'
bash -n "$scripts/auto-release.sh"
command -v ssh-keygen >/dev/null || fail 'Git for Windows OpenSSH is required.'
mkdir "$state/deploy.lock" || fail 'Run in Administrator CMD and check that no deployment is active.'
trap 'rmdir "$state/deploy.lock"' EXIT

backup="$(mktemp -d "$state/launcher-before.XXXXXXXX")"
cp -- "$state/windows-entry.cmd" "$backup/"
awk '
  { sub(/\r$/, "") }
  $NF == "enterprise-agent-production-deploy" {
    for (i = 1; i < NF - 1; i++) {
      if ($i == "ssh-ed25519" && $(i + 1) ~ /^[A-Za-z0-9+\/=]+$/) {
        print "enterprise-agent-production namespaces=\"enterprise-agent-production-v1\" " $i " " $(i + 1)
        count++
      }
    }
  }
  END { if (count != 1) exit 1 }
' "$program_data/ssh/administrators_authorized_keys" > "$backup/signers.pending" \
  || fail 'A unique production deployment key was not found.'

if [[ ! -s "$state/knowledge.env" ]]; then
  # 原生对象存储凭据在主机生成，保存在原有 Windows ACL 保护目录。
  api_id="$(docker.exe --context desktop-linux ps --quiet \
    --filter label=com.docker.compose.project=enterprise-agent --filter label=com.docker.compose.service=api | tr -d '\r')"
  [[ "$api_id" =~ ^[a-f0-9]{12,64}$ ]] || fail 'Cannot identify the running production API container.'
  docker.exe --context desktop-linux exec -i "$api_id" python - > "$backup/knowledge.pending" <<'PY'
from secrets import token_urlsafe

for name in ("MINIO_ROOT_PASSWORD", "S3_SECRET_KEY", "QDRANT_KEY"):
    print(f"EA_KNOWLEDGE_{name}={token_urlsafe(36)}")
print("EA_KNOWLEDGE_MINIO_ROOT_USER=sequence-storage-admin")
print("EA_KNOWLEDGE_S3_ACCESS_KEY=sequence-knowledge-app")
print("EA_KNOWLEDGE_S3_BUCKET=sequence-documents")
PY
  mv -- "$backup/knowledge.pending" "$state/knowledge.env"
fi

cp -- "$scripts/auto-release.sh" "$backup/auto-release.pending"
cp -- "$scripts/windows-entry.cmd" "$backup/windows-entry.pending"
mv -f -- "$backup/signers.pending" "$state/auto-release-signers"
mv -f -- "$backup/auto-release.pending" "$state/auto-release.sh"
mv -f -- "$backup/windows-entry.pending" "$state/windows-entry.cmd"
printf '%s\n' EA-AUTO-VERIFY-1 | bash "$state/auto-release.sh"
printf 'OK: One-time automatic production release entry installed.\n'

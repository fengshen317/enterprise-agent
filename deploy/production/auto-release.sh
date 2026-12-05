#!/usr/bin/env bash
set -euo pipefail
export MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1
umask 077

state="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project="${EA_DEPLOY_ROOT:-/d/project/enterprise-agent}"
repository=https://github.com/fengshen317/enterprise-agent.git
namespace=enterprise-agent-production-v1
fail() { printf 'STOP: %s\n' "$*" >&2; exit 65; }

IFS= read -r -n 32 request
case "$request" in
  EA-AUTO-VERIFY-1)
    [[ -s "$state/auto-release-signers" && -s "$state/browser.env" && -s "$project/.env" ]] \
      || fail 'Run the one-time auto-release installation on this host.'
    printf 'PASS: automatic release protocol 1 is installed.\n'
    exit 0 ;;
  EA-VERIFY-1|EA-VERIFY-2|EA-VERIFY-3)
    { printf '%s\n' "$request"; cat; } | bash "$state/receiver.sh"
    exit $? ;;
  EA-AUTO-DEPLOY-1) ;;
  *) fail 'Unsupported automatic release operation.' ;;
esac

[[ ! -e "$state/recovery-required" ]] || fail 'Previous release requires host recovery.'
mkdir "$state/deploy.lock" || fail 'Another release owns the deployment lock.'
scratch=
finish() {
  if [[ -n "$scratch" ]]; then
    rm -f -- "$scratch/request" "$scratch/signature" "$scratch/git-config"
    rmdir "$scratch"
  fi
  rmdir "$state/deploy.lock"
}
trap finish EXIT
trap 'exit 130' INT HUP TERM

scratch="$(mktemp -d "$state/auto-request.XXXXXXXX")"
# 固定字段数和长度，使 SSH 调用方只能请求受支持的发布动作。
for field in protocol commit fingerprint api web browser worker preview; do
  IFS= read -r -n 256 "$field" || fail 'Incomplete release request.'
  value="${!field}"
  [[ -n "$value" && "${#value}" -lt 256 ]] || fail 'Invalid release request field length.'
  printf '%s\n' "$value"
done > "$scratch/request"
IFS= read -r -n 2048 signature || fail 'Missing release signature.'
[[ "${#signature}" -lt 2048 && "$signature" =~ ^[A-Za-z0-9+/=]+$ ]] || fail 'Invalid release signature.'
printf '%s' "$signature" | base64 --decode > "$scratch/signature"
ssh-keygen -Y verify -f "$state/auto-release-signers" -I enterprise-agent-production \
  -n "$namespace" -s "$scratch/signature" < "$scratch/request" \
  || fail 'The production workflow signature could not be verified.'
[[ "$protocol" == EA-DEPLOY-3 && "$commit" =~ ^[a-f0-9]{40}$ && "$fingerprint" =~ ^[a-f0-9]{64}$ ]] \
  || fail 'Invalid release revision or fingerprint.'

native_path() {
  if command -v cygpath >/dev/null; then cygpath -am "$1"; else printf '%s\n' "$1"; fi
}
mkdir -p "$state/releases"
profile="$(mktemp -d "$state/releases/$commit.XXXXXXXX")"
: > "$scratch/git-config"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$(native_path "$scratch/git-config")" GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_COUNT=0
git_dir="$(native_path "$state/auto-source.git")"
git init --bare --quiet "$git_dir"
git --git-dir="$git_dir" -c http.followRedirects=false fetch --quiet --depth=1 "$repository" refs/heads/main
[[ "$(git --git-dir="$git_dir" rev-parse FETCH_HEAD)" == "$commit" ]] \
  || fail 'The request is not for the current main revision.'

# 只读取该提交中已明确列出的文件，安装入口自身留在受保护的固定路径。
for file in compose.yaml compose.funnel.yaml compose.browser.yaml compose.knowledge.yaml compose.knowledge-only.yaml \
  compose.knowledge-only-funnel.yaml compose.knowledge-embedding.yaml deploy/init-service-passwords.py \
  deploy/knowledge/no-legacy.yaml deploy/knowledge/native-only.env deploy/knowledge/embedding.env \
  deploy/ragflow/compose.yaml deploy/ragflow/entrypoint.sh \
  deploy/production/receiver.sh deploy/production/base-fingerprint.sh; do
  mkdir -p "$profile/$(dirname -- "$file")"
  git --git-dir="$git_dir" show "$commit:$file" > "$profile/$file"
done
bash -n "$profile/deploy/production/receiver.sh"
[[ "$(cd "$profile" && bash deploy/production/base-fingerprint.sh --knowledge-only)" == "$fingerprint" ]] \
  || fail 'The signed Compose fingerprint differs from the GitHub revision.'

previous="$project"
if [[ -s "$state/current-release-profile" ]]; then
  previous_name="$(cat "$state/current-release-profile")"
  [[ "$previous_name" =~ ^[a-f0-9]{40}\.[A-Za-z0-9]{8}$ ]] || fail 'Invalid active release profile.'
  previous="$state/releases/$previous_name"
  [[ -s "$previous/compose.yaml" ]] || fail 'The active release profile is missing.'
fi
export EA_RELEASE_STATE_DIR="$state" EA_RELEASE_PROFILE="$profile" EA_PREVIOUS_PROFILE="$previous"
export EA_RELEASE_LOCK_HELD=1
bash "$profile/deploy/production/receiver.sh" < "$scratch/request"

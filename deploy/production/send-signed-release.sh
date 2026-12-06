#!/usr/bin/env bash
set -euo pipefail

payload="${1:?缺少签名发布请求}"
shift
: "${GITHUB_REPOSITORY:?缺少发布仓库}" "${GITHUB_SHA:?缺少发布提交}"

# 最后一个 0 表示用尽重试次数。每次 SSH 都读取同一份签名和镜像摘要。
for delay in 15 30 60 120 0; do
  if ssh "$@" < "$payload"; then
    exit 0
  else
    status=$?
  fi
  if (( status != 75 )); then
    exit "$status"
  fi
  if (( delay == 0 )); then
    echo '::error::生产接收器仍在暂缓发布，请在编辑会话保存结束后重跑此任务。'
    exit "$status"
  fi
  printf '生产接收器暂缓发布，%s 秒后检查是否能继续。\n' "$delay"
  sleep "$delay"
  current="$(git ls-remote "https://github.com/$GITHUB_REPOSITORY.git" refs/heads/main | cut -f1)"
  [[ "$current" =~ ^[a-f0-9]{40}$ ]]
  if [[ "$current" != "$GITHUB_SHA" ]]; then
    echo 'main 已前进，本次停止重试，由最新提交对应的工作流接手。'
    exit 0
  fi
done

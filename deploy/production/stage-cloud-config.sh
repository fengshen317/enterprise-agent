#!/usr/bin/env bash
set -euo pipefail
export MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1

native_path() {
  if command -v cygpath >/dev/null; then
    cygpath -am "$1"
  else
    printf '%s\n' "$1"
  fi
}
fail() {
  printf 'STOP: %s\n' "$1" >&2
  exit 1
}

scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
release="$(cd -- "$scripts/../.." && pwd)"
state="${EA_PRODUCTION_STATE_DIR:-$(native_path "${ProgramData:-C:/ProgramData}")/ssh/enterprise-agent-auto}"
project="${EA_DEPLOY_ROOT:-/d/project/enterprise-agent}"
install_profile="${1:-sequence}"
login_path_override="${2:-}"
case "$install_profile" in
  sequence|daily-report) ;;
  *) fail '支持 sequence 或 daily-report 两种登录配置。' ;;
esac
if [[ -n "$login_path_override" && ! "$login_path_override" =~ ^(/[a-zA-Z0-9_~.-]+)+$ ]]; then
  fail '登录接口需要填写不含主机、查询或片段的精确站内路径。'
fi

[[ -s "$state/windows-entry.cmd" && -s "$state/receiver.sh" ]] || fail '请在已安装接收器的生产机上运行。'
[[ -f "$project/.env" ]] || fail '找不到生产项目的 .env。'
cd -- "$project"
mkdir "$state/deploy.lock" || fail '生产机已有部署在运行。'
staged_env=
staged_profile=
finish() {
  if [[ -n "$staged_env" ]]; then rm -f -- "$staged_env"; fi
  if [[ -n "$staged_profile" ]]; then rm -f -- "$staged_profile"; fi
  rmdir "$state/deploy.lock"
}
trap finish EXIT

fingerprint="$scripts/base-fingerprint.sh"
installed_base="$(bash "$fingerprint")"
release_base="$(cd "$release" && bash "$fingerprint")"
[[ "$installed_base" =~ ^[a-f0-9]{64}$ && "$installed_base" == "$release_base" ]] \
  || fail '生产基础 Compose 与当前项目版本不一致。'
expected="$(cd "$release" && bash "$fingerprint" --with-browser)"
[[ "$expected" =~ ^[a-f0-9]{64}$ ]] || fail '计算发布基线失败。'
if [[ -e "$release/deployment-base" ]]; then
  [[ "$expected" == "$(cat "$release/deployment-base")" ]] || fail '发布包中的 Compose 基线不一致。'
fi
if [[ -e compose.browser.yaml ]]; then
  [[ "$(bash "$fingerprint" --with-browser)" == "$expected" ]] || fail '现有云端 Compose 与当前版本不一致。'
fi

profile=seccomp-playwright-1.60.0.json
digest=cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849
verify_profile() {
  printf '%s  %s\n' "$digest" "$1" | sha256sum --check --status
}
if [[ -e "$state/$profile" ]]; then
  verify_profile "$state/$profile" || fail '生产机已有不同版本的沙箱配置。'
else
  staged_profile="$(mktemp "$state/seccomp.staging.XXXXXXXX")"
  if [[ -f "$scripts/$profile" ]]; then
    cp -- "$scripts/$profile" "$staged_profile"
  else
    curl --fail --silent --show-error --retry 3 --max-time 30 \
      'https://raw.githubusercontent.com/microsoft/playwright/v1.60.0/utils/docker/seccomp_profile.json' \
      -o "$staged_profile"
  fi
  verify_profile "$staged_profile" || fail 'Playwright 沙箱配置的摘要校验失败。'
  mv -- "$staged_profile" "$state/$profile"
  staged_profile=
fi

docker_compose() {
  "${EA_DOCKER_BIN:-docker.exe}" --context desktop-linux compose -p enterprise-agent \
    -f compose.yaml -f compose.funnel.yaml "$@"
}
env_file="$state/browser.env"
if [[ ! -e "$env_file" ]]; then
  read -r -p '输入允许读取的站点来源（协议、主机和端口）：' origin
  [[ "$origin" =~ ^https?://[a-zA-Z0-9.-]+(:[0-9]{1,5})?$ ]] || fail '来源格式不正确，需去掉页面路径和查询。'
  staged_env="$(mktemp "$state/browser.env.staging.XXXXXXXX")"
  {
    printf 'EA_BROWSER_ALLOWED_ORIGIN=%s\n' "$origin"
    printf "EA_BROWSER_SECCOMP_PROFILE='%s'\n" "$(native_path "$state/$profile")"
    if [[ "$install_profile" == daily-report ]]; then
      printf "EA_BROWSER_LOGIN_PAGE='/#/login'\n"
      printf "EA_BROWSER_ACCOUNT_SELECTOR='.el-dropdown-link.el-dropdown-selfdefine'\n"
    fi
    if [[ -n "$login_path_override" ]]; then
      printf 'EA_BROWSER_LOGIN_PATH=%s\n' "$login_path_override"
    elif [[ "$install_profile" == daily-report ]]; then
      printf 'EA_BROWSER_LOGIN_PATH=/jswf/login\n'
    fi
    docker_compose exec -T api python - <<'PY'
from secrets import token_urlsafe
from cryptography.fernet import Fernet

print(f"EA_BROWSER_RUNNER_TOKEN={token_urlsafe(32)}")
print(f"EA_BROWSER_STATE_KEY={Fernet.generate_key().decode()}")
PY
  } > "$staged_env"
  env_file="$staged_env"
elif [[ -n "$login_path_override" ]]; then
  # 只替换站点登录路径，保留现有令牌、加密密钥和其他环境设置。
  staged_env="$(mktemp "$state/browser.env.staging.XXXXXXXX")"
  awk -v login_path="$login_path_override" '
    /^[[:space:]]*(export[[:space:]]+)?EA_BROWSER_LOGIN_PATH[[:space:]]*=/ { next }
    { print }
    END { print "EA_BROWSER_LOGIN_PATH=" login_path }
  ' "$env_file" > "$staged_env"
  env_file="$staged_env"
fi
docker_compose --env-file .env --env-file "$(native_path "$env_file")" \
  -f "$(native_path "$release/compose.browser.yaml")" config --quiet >/dev/null 2>&1 \
  || fail '云端 Compose 配置未通过检查。'
if [[ ! -e compose.browser.yaml ]]; then
  cp -- "$release/compose.browser.yaml" compose.browser.yaml
fi
if [[ -n "$staged_env" ]]; then
  mv -- "$staged_env" "$state/browser.env"
  staged_env=
fi
printf 'PASS: 生产云端配置就绪。\n'

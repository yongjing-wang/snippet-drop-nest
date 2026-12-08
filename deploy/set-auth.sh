#!/usr/bin/env bash
# set-auth.sh —— 修改/查看 SnippetDropNest 的 Basic Auth 账号
#
# 用法：
#   sudo /srv/idea/set-auth.sh           交互菜单
#   sudo /srv/idea/set-auth.sh show      查看当前 username / password
#   sudo /srv/idea/set-auth.sh set       直接修改
#   sudo /srv/idea/set-auth.sh --help
#
# 只改 config.ini 的 [auth] username/password 两行，保留注释和其它段；
# 同步重建 .htpasswd，并通过 nginx -t / reload / idea restart / health 检查。
set -euo pipefail
umask 077

CONFIG_FILE="${AUTH_CONFIG_FILE:-/srv/idea/app/config.ini}"
HTPASSWD_FILE="${AUTH_HTPASSWD_FILE:-/etc/nginx/.htpasswd}"
SKIP_SERVICES="${AUTH_SKIP_SERVICES:-0}"
TEST_HEALTH="${AUTH_TEST_HEALTH:-0}"
TEST_PERMS="${AUTH_TEST_PERMS:-0}"
TEST_HTTPS="${AUTH_TEST_HTTPS:-0}"
SITE_URL="${AUTH_SITE_URL:-https://idea.flexpal.com.cn}"
HEALTH_URL="${AUTH_HEALTH_URL:-http://127.0.0.1:8000/api/health}"
HEALTH_ATTEMPTS="${AUTH_HEALTH_ATTEMPTS:-40}"
HEALTH_INTERVAL="${AUTH_HEALTH_INTERVAL:-0.5}"
HTTPS_ATTEMPTS="${AUTH_HTTPS_ATTEMPTS:-20}"
HTTPS_INTERVAL="${AUTH_HTTPS_INTERVAL:-0.5}"

TMP_FILES=()
# 修改前记录 .htpasswd 的原始权限/属主，回滚时原样恢复（不要硬编码 600）。
HTPASSWD_MODE=""
HTPASSWD_UID=""
HTPASSWD_GID=""
cleanup() {
    if [ "${#TMP_FILES[@]}" -gt 0 ]; then
        rm -f -- "${TMP_FILES[@]}" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

die() {
    echo "错误：$*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
用法：
  sudo /srv/idea/set-auth.sh            交互菜单
  sudo /srv/idea/set-auth.sh show       查看当前 username / password
  sudo /srv/idea/set-auth.sh set        直接修改用户名/密码
  sudo /srv/idea/set-auth.sh --help     显示本帮助

说明：
  * 修改会同步 config.ini [auth]、重建 .htpasswd、nginx -t/reload、重启 idea。
  * .htpasswd 统一为 640 root:www-data，并用 www-data 身份预检可读性。
  * 测试时可设置：
      AUTH_CONFIG_FILE=/tmp/config.ini
      AUTH_HTPASSWD_FILE=/tmp/.htpasswd
      AUTH_SKIP_SERVICES=1
      AUTH_TEST_HEALTH=1        # 跳过服务命令，但仍做健康检查重试
      AUTH_TEST_PERMS=1         # 跳过服务命令，但仍做 www-data 可读性预检
      AUTH_TEST_HTTPS=1         # 跳过服务命令，但仍做 HTTPS 健康检查重试
      AUTH_SITE_URL=http://127.0.0.1:PORT
      AUTH_HEALTH_URL=http://127.0.0.1:PORT/api/health
      AUTH_HEALTH_ATTEMPTS=40   # 默认 40 次
      AUTH_HEALTH_INTERVAL=0.5  # 默认 0.5 秒
      AUTH_HTTPS_ATTEMPTS=20    # 默认 20 次
      AUTH_HTTPS_INTERVAL=0.5   # 默认 0.5 秒
    AUTH_SKIP_SERVICES=1 默认跳过 nginx/systemctl；本地健康检查也会跳过，
    除非同时设置 AUTH_TEST_HEALTH=1 或 AUTH_TEST_HTTPS=1。
EOF
}

# --help 不需要 root，先处理
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
    usage
    exit 0
fi

# 生产必须 root；AUTH_SKIP_SERVICES=1 是本地测试路径，不触碰服务。
if [ "$(id -u)" -ne 0 ] && [ "$SKIP_SERVICES" != "1" ]; then
    die "请用 sudo 运行：sudo $0"
fi

[ -f "$CONFIG_FILE" ] || die "找不到配置文件：$CONFIG_FILE"

# 从 config.ini 读当前账号。密码按原样输出（show 的明确要求）。
read_auth() {
    python3 - "$CONFIG_FILE" <<'PY'
import configparser, sys
path = sys.argv[1]
cp = configparser.ConfigParser(interpolation=None)
cp.read(path, encoding="utf-8")
if not cp.has_section("auth"):
    raise SystemExit("配置里没有 [auth] 段")
print(cp.get("auth", "username", fallback=""))
print(cp.get("auth", "password", fallback=""))
PY
}

show_auth() {
    local values user pass
    values="$(read_auth)"
    user="$(printf '%s\n' "$values" | sed -n '1p')"
    pass="$(printf '%s\n' "$values" | sed -n '2p')"
    echo "⚠️  警告：终端输出可能被记录，请确认当前环境安全。"
    echo "username: $user"
    echo "password: $pass"
}

# restart 返回后 uvicorn 可能还没开始监听，不能只 curl 一次。
# 默认最多约 20 秒（40 次 × 0.5s），成功立即继续。
wait_health() {
    local url="$1" attempts="$HEALTH_ATTEMPTS" interval="$HEALTH_INTERVAL" i
    for ((i = 1; i <= attempts; i++)); do
        if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
            echo "服务已就绪（第 ${i} 次检查）。"
            return 0
        fi
        echo "等待服务启动…（${i}/${attempts}）" >&2
        if [ "$i" -lt "$attempts" ]; then
            sleep "$interval"
        fi
    done
    echo "等待服务启动超时。" >&2
    return 1
}

# nginx worker 以 www-data 运行；.htpasswd 必须是 640 root:www-data。
# 这里用 runuser/sudo 真正以 www-data 身份 test -r，避免 root 视角误判。
require_www_data_readable() {
    local f="$1" rc=0
    if [ "$SKIP_SERVICES" = "1" ] && [ "$TEST_PERMS" != "1" ]; then
        return 0
    fi
    if command -v runuser >/dev/null 2>&1; then
        runuser -u www-data -- test -r "$f" || rc=$?
    elif command -v sudo >/dev/null 2>&1; then
        sudo -u www-data -- test -r "$f" || rc=$?
    elif command -v su >/dev/null 2>&1; then
        su -s /bin/sh www-data -c "test -r '$f'" || rc=$?
    else
        echo "警告：找不到 runuser/sudo/su，跳过 www-data 可读性预检。" >&2
        return 0
    fi
    return "$rc"
}

# 外网 HTTPS 检查也要重试：reload/restart 后证书、nginx、凭据都可能有一小段窗口。
# 凭据通过 stdin 的 curl --config 传入，不出现在 argv/ps。
wait_https_health() {
    local url="$1" user="$2" pass="$3"
    local attempts="$HTTPS_ATTEMPTS" interval="$HTTPS_INTERVAL" i
    local esc_user esc_pass
    esc_user="$(printf '%s' "$user" | sed 's/\\/\\\\/g; s/"/\\"/g')"
    esc_pass="$(printf '%s' "$pass" | sed 's/\\/\\\\/g; s/"/\\"/g')"
    for ((i = 1; i <= attempts; i++)); do
        if printf 'user = "%s:%s"\n' "$esc_user" "$esc_pass" \
            | curl --config - -fsS --max-time 10 "$url" >/dev/null 2>&1; then
            echo "HTTPS 健康检查通过（第 ${i} 次）。" >&2
            return 0
        fi
        echo "等待 HTTPS 就绪…（${i}/${attempts}）" >&2
        if [ "$i" -lt "$attempts" ]; then
            sleep "$interval"
        fi
    done
    return 1
}

validate_user() {
    local user="$1"
    [ -n "$user" ] || die "用户名不能为空"
    if printf '%s' "$user" | LC_ALL=C grep -q '[[:cntrl:]]'; then
        die "用户名检测到控制字符，请重新输入"
    fi
    if printf '%s' "$user" | grep -Eq '[[:space:]:]'; then
        die "用户名不能包含冒号或空白字符"
    fi
}

# 用 stdin 传新密码，避免出现在 argv/ps 里。
rewrite_config() {
    local user="$1" pass="$2"
    printf '%s\n%s\n' "$user" "$pass" | python3 -c '
import re, sys
path = sys.argv[1]
lines = sys.stdin.read().split("\n")
user = lines[0] if lines else ""
password = lines[1] if len(lines) > 1 else ""
with open(path, "r", encoding="utf-8", newline="") as f:
    src = f.readlines()
out = []
in_auth = False
seen_auth = False
seen_user = False
seen_pass = False
for line in src:
    stripped = line.strip()
    if re.match(r"^\[[^\]]+\]$", stripped):
        in_auth = stripped.lower() == "[auth]"
        if in_auth:
            seen_auth = True
        out.append(line)
        continue
    if in_auth:
        m = re.match(r"^(\s*)(username|password)(\s*)=", line, re.I)
        if m:
            key = m.group(2).lower()
            indent = m.group(1)
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            if key == "username":
                out.append("%susername = %s%s" % (indent, user, ending))
                seen_user = True
            else:
                out.append("%spassword = %s%s" % (indent, password, ending))
                seen_pass = True
            continue
    out.append(line)
if not seen_auth:
    raise SystemExit("配置里没有 [auth] 段")
if not seen_user or not seen_pass:
    raise SystemExit("[auth] 段缺少 username/password 行")
with open(path, "w", encoding="utf-8", newline="") as f:
    f.writelines(out)
' "$CONFIG_FILE"
}

# 写完重新读一遍，确认 [auth] 两个值确实正确。
verify_config() {
    local user="$1" pass="$2"
    printf '%s\n%s\n' "$user" "$pass" | python3 -c '
import configparser, sys
path = sys.argv[1]
lines = sys.stdin.read().split("\n")
want_u = lines[0] if lines else ""
want_p = lines[1] if len(lines) > 1 else ""
cp = configparser.ConfigParser(interpolation=None)
cp.read(path, encoding="utf-8")
got_u = cp.get("auth", "username", fallback="")
got_p = cp.get("auth", "password", fallback="")
if got_u != want_u or got_p != want_p:
    raise SystemExit("config.ini 自检失败：写入值与读取值不一致")
' "$CONFIG_FILE"
}

# 最后的落盘校验：**直接验证磁盘上的两份文件互相说得通**。
# 光比对"两次输入"挡不住"两次都输成同一个错值"——那正是上次 .htpasswd 与
# config.ini 长期分叉的事故形态。这里不看输入，只看落盘结果：
#   1) config.ini 的 [auth] 读回来必须和本次输入完全一致（上面的 verify_config 已做）；
#   2) .htpasswd 的用户名必须与 config.ini 一致，且它的哈希必须真的对应
#      config.ini 里那个密码（用 htpasswd -vb 校验；没有 htpasswd 就用 openssl
#      按 .htpasswd 里现成的 salt 重算比对）。
# 密码一律走 stdin，不进 argv（避免出现在 ps 里）。
verify_credentials() {
    python3 - "$CONFIG_FILE" "$HTPASSWD_FILE" <<'PY'
import configparser, shutil, subprocess, sys

config_file, htpasswd_file = sys.argv[1], sys.argv[2]
cp = configparser.ConfigParser(interpolation=None)
cp.read(config_file, encoding="utf-8")
want_user = cp.get("auth", "username", fallback="")
want_pass = cp.get("auth", "password", fallback="")

line = ""
with open(htpasswd_file, "r", encoding="utf-8", errors="replace") as f:
    for raw in f:
        if raw.strip():
            line = raw.rstrip("\r\n")
            break
user, sep, hashed = line.partition(":")
if not sep or not user:
    raise SystemExit(".htpasswd 格式不正确（应为 user:hash）")
if user != want_user:
    raise SystemExit(".htpasswd 用户名（%r）与 config.ini（%r）不一致"
                     % (user, want_user))

def run(cmd, data):
    return subprocess.run(cmd, input=data, capture_output=True, text=True)

if shutil.which("htpasswd"):
    # -v 只读校验；密码从 stdin 喂进去
    r = run(["htpasswd", "-vbi", htpasswd_file, want_user], want_pass + "\n")
    ok = r.returncode == 0
    hint = (r.stdout + r.stderr).strip()
else:
    # 没有 htpasswd（本地测试机常见）：按 .htpasswd 里现成的 salt 重算 apr1
    parts = hashed.split("$")
    if len(parts) < 4 or parts[1] != "apr1":
        raise SystemExit("既没有 htpasswd，.htpasswd 里也不是 apr1 格式，无法校验")
    r = run(["openssl", "passwd", "-apr1", "-salt", parts[2], "-stdin"], want_pass)
    ok = r.returncode == 0 and ("%s:%s" % (want_user, r.stdout.strip())) == line
    hint = "" if ok else "openssl 重算的哈希与 .htpasswd 不一致"
if not ok:
    raise SystemExit(".htpasswd 里的哈希与 config.ini 的密码不匹配：%s" % hint)
PY
}

# htpasswd 缺失时用 openssl apr1 兜底（仍然从 stdin 读密码）。
write_htpasswd() {
    local user="$1" pass="$2"
    if command -v htpasswd >/dev/null 2>&1; then
        printf '%s\n' "$pass" | htpasswd -c -i "$HTPASSWD_FILE" "$user"
    elif command -v openssl >/dev/null 2>&1; then
        local hash
        hash="$(printf '%s' "$pass" | openssl passwd -apr1 -stdin)"
        printf '%s:%s\n' "$user" "$hash" > "$HTPASSWD_FILE"
    else
        die "既没有 htpasswd 也没有 openssl，无法生成 .htpasswd"
    fi
}

backup_path() {
    local src="$1" ts="$2" candidate n
    candidate="${src}.bak-${ts}"
    n=1
    while [ -e "$candidate" ]; do
        candidate="${src}.bak-${ts}-${n}"
        n=$((n + 1))
    done
    printf '%s' "$candidate"
}

rollback() {
    local config_bak="$1" htpasswd_bak="$2" had_htpasswd="$3"
    if [ -f "$config_bak" ]; then
        cp -p -- "$config_bak" "$CONFIG_FILE" 2>/dev/null || true
    fi
    if [ -f "$htpasswd_bak" ]; then
        if ! install -m 600 -- "$htpasswd_bak" "$HTPASSWD_FILE"; then
            echo "警告：恢复 .htpasswd 内容失败，请人工处理。" >&2
        else
            # 先恢复属主，再恢复原始 mode（生产原文件是 640 root:www-data）。
            if [ "$(id -u)" -eq 0 ] && [ -n "$HTPASSWD_UID" ]; then
                chown "$HTPASSWD_UID:$HTPASSWD_GID" "$HTPASSWD_FILE" \
                    || echo "警告：恢复 .htpasswd 属主失败，请人工处理。" >&2
            fi
            if [ -n "$HTPASSWD_MODE" ]; then
                chmod "$HTPASSWD_MODE" "$HTPASSWD_FILE" \
                    || echo "警告：恢复 .htpasswd 权限失败，请人工处理。" >&2
            fi
        fi
    elif [ "$had_htpasswd" = "0" ]; then
        rm -f -- "$HTPASSWD_FILE" 2>/dev/null || true
    fi
    echo "已回滚 config.ini 和 .htpasswd。" >&2
}

restore_services_after_rollback() {
    if [ "$SKIP_SERVICES" = "1" ]; then
        return 0
    fi
    if nginx -t >/dev/null 2>&1; then
        systemctl reload nginx >/dev/null 2>&1 || true
    fi
    systemctl restart idea >/dev/null 2>&1 || true
    if wait_health "$HEALTH_URL"; then
        echo "回滚后健康检查通过。" >&2
    elif systemctl is-active --quiet idea && systemctl is-active --quiet nginx; then
        echo "回滚后 idea/nginx 处于 active，但健康检查未通过，请人工检查。" >&2
    else
        echo "警告：回滚后服务状态异常，请立即人工检查。" >&2
    fi
}

rollback_and_die() {
    local message="$1"
    rollback "$CONFIG_BAK_PATH" "$HTPASSWD_BAK_PATH" "$HAD_HTPASSWD"
    restore_services_after_rollback
    die "$message"
}

prompt_new_auth() {
    local user pass confirm
    while true; do
        read -r -p "新用户名: " user
        if [ -z "$user" ]; then
            echo "用户名不能为空。" >&2
            continue
        fi
        if printf '%s' "$user" | LC_ALL=C grep -q '[[:cntrl:]]'; then
            echo "检测到控制字符，请重新输入。" >&2
            continue
        fi
        if printf '%s' "$user" | grep -Eq '[[:space:]:]'; then
            echo "用户名不能包含冒号或空白。" >&2
            continue
        fi
        break
    done
    while true; do
        read -r -s -p "新密码: " pass
        echo
        read -r -s -p "再次输入密码: " confirm
        echo
        if [ -z "$pass" ]; then
            echo "密码不能为空。" >&2
            continue
        fi
        if [ "$pass" != "$confirm" ]; then
            echo "两次密码不一致。" >&2
            continue
        fi
        break
    done
    NEW_USER="$user"
    NEW_PASS="$pass"
}

do_set() {
    prompt_new_auth
    local user="$NEW_USER" pass="$NEW_PASS"
    validate_user "$user"
    [ -n "$pass" ] || die "密码不能为空"
    # configparser/部署脚本会剥离首尾空白；为避免 htpasswd 与 config.ini 不一致，直接拒绝。
    case "$pass" in
        [[:space:]]*|*[[:space:]]) die "密码不能以空白字符开头或结尾" ;;
    esac

    local ts had_htpasswd=0
    ts="$(date +%Y%m%d-%H%M%S)"
    local config_bak htpasswd_bak
    config_bak="$(backup_path "$CONFIG_FILE" "$ts")"
    cp -p -- "$CONFIG_FILE" "$config_bak"
    chmod 600 "$config_bak"
    if [ -f "$HTPASSWD_FILE" ]; then
        had_htpasswd=1
        if ! read -r HTPASSWD_MODE HTPASSWD_UID HTPASSWD_GID \
            <<< "$(stat -c '%a %u %g' "$HTPASSWD_FILE")"; then
            die "无法读取 .htpasswd 原始权限：$HTPASSWD_FILE"
        fi
        htpasswd_bak="$(backup_path "$HTPASSWD_FILE" "$ts")"
        cp -p -- "$HTPASSWD_FILE" "$htpasswd_bak"
        chmod 600 "$htpasswd_bak"
    else
        htpasswd_bak="${HTPASSWD_FILE}.bak-${ts}"
    fi
    CONFIG_BAK_PATH="$config_bak"
    HTPASSWD_BAK_PATH="$htpasswd_bak"
    HAD_HTPASSWD="$had_htpasswd"
    echo "已备份：$config_bak"
    if [ "$had_htpasswd" = "1" ]; then
        echo "已备份：$htpasswd_bak"
    fi

    if ! rewrite_config "$user" "$pass"; then
        rollback "$config_bak" "$htpasswd_bak" "$had_htpasswd"
        die "写入 config.ini 失败"
    fi
    if ! verify_config "$user" "$pass"; then
        rollback "$config_bak" "$htpasswd_bak" "$had_htpasswd"
        die "config.ini 自检失败"
    fi
    if ! write_htpasswd "$user" "$pass"; then
        rollback "$config_bak" "$htpasswd_bak" "$had_htpasswd"
        die "重建 .htpasswd 失败"
    fi
    # 落盘校验：config.ini 与 .htpasswd 必须互相对得上，再动服务。
    # 不合就直接回滚——绝不让"401 但服务是绿的"这种状态上线。
    if ! verify_credentials; then
        rollback_and_die "账号文件落盘校验失败（config.ini 与 .htpasswd 不一致），已回滚账号文件。"
    fi

    # 统一 640 root:www-data：nginx worker（www-data）需要读权限，600 会导致 500。
    if [ "$SKIP_SERVICES" != "1" ]; then
        chown root:www-data "$HTPASSWD_FILE" \
            || rollback_and_die "设置 .htpasswd 属主 root:www-data 失败，已回滚账号文件。"
    fi
    chmod 640 "$HTPASSWD_FILE" \
        || rollback_and_die "设置 .htpasswd 权限 640 失败，已回滚账号文件。"

    # 关键预检：以 www-data 身份 test -r，避免 root 能读就误判成功。
    if ! require_www_data_readable "$HTPASSWD_FILE"; then
        rollback_and_die "nginx worker（www-data）无法读取 .htpasswd（需要 640 root:www-data），已回滚账号文件。"
    fi

    if [ "$SKIP_SERVICES" = "1" ] && [ "$TEST_HEALTH" != "1" ] && [ "$TEST_HTTPS" != "1" ]; then
        echo "已更新 config.ini 和 .htpasswd（AUTH_SKIP_SERVICES=1，跳过服务检查）。"
        return 0
    fi

    if [ "$SKIP_SERVICES" != "1" ]; then
        if ! nginx -t; then
            rollback_and_die "nginx 配置测试失败，已回滚账号文件。"
        fi
        if ! systemctl reload nginx; then
            rollback_and_die "nginx reload 失败，已回滚账号文件。"
        fi
        if ! systemctl restart idea; then
            rollback_and_die "idea 重启失败，已回滚账号文件。"
        fi
    fi

    # 本机健康检查：restart 返回后 uvicorn 可能还未监听，必须重试等待。
    if ! wait_health "$HEALTH_URL"; then
        rollback_and_die "idea 健康检查超时（服务未就绪），已回滚账号文件。"
    fi

    if [ "$SKIP_SERVICES" != "1" ] || [ "$TEST_HTTPS" = "1" ]; then
        if ! wait_https_health "$SITE_URL/api/health" "$user" "$pass"; then
            rollback_and_die "HTTPS 健康检查失败（新凭据或 nginx 权限可能不正确），已回滚账号文件。"
        fi
    fi

    echo "完成：用户名/密码已更新，健康检查通过。"
}

case "${1:-}" in
    "")
        echo "SnippetDropNest 账号管理"
        echo "  1) 查看当前账号"
        echo "  2) 修改用户名/密码"
        echo "  3) 退出"
        read -r -p "请选择 [1-3，默认 2]: " choice
        choice="${choice:-2}"
        case "$choice" in
            1) show_auth ;;
            2) do_set ;;
            3) exit 0 ;;
            *) die "无效选项：$choice" ;;
        esac
        ;;
    show)
        show_auth
        ;;
    set)
        do_set
        ;;
    *)
        usage >&2
        die "未知参数：$1"
        ;;
esac

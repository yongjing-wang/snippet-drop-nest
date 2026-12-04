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
SITE_URL="${AUTH_SITE_URL:-https://idea.flexpal.com.cn}"
HEALTH_URL="${AUTH_HEALTH_URL:-http://127.0.0.1:8000/api/health}"
HEALTH_ATTEMPTS="${AUTH_HEALTH_ATTEMPTS:-40}"
HEALTH_INTERVAL="${AUTH_HEALTH_INTERVAL:-0.5}"

TMP_FILES=()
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
  * 测试时可设置：
      AUTH_CONFIG_FILE=/tmp/config.ini
      AUTH_HTPASSWD_FILE=/tmp/.htpasswd
      AUTH_SKIP_SERVICES=1
      AUTH_TEST_HEALTH=1        # 跳过服务命令，但仍做健康检查重试
      AUTH_HEALTH_URL=http://127.0.0.1:PORT/api/health
      AUTH_HEALTH_ATTEMPTS=40   # 默认 40 次
      AUTH_HEALTH_INTERVAL=0.5  # 默认 0.5 秒
    跳过 nginx/systemctl/curl（仍会备份和写文件）。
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
        if [ "$SKIP_SERVICES" = "1" ] || [ "$(id -u)" -ne 0 ]; then
            install -m 600 -- "$htpasswd_bak" "$HTPASSWD_FILE" \
                || echo "警告：恢复 .htpasswd 失败，请人工处理。" >&2
        else
            # 生产 .htpasswd 保持 root:www-data 600（现网实测 nginx 可读）。
            install -m 600 -o root -g www-data -- "$htpasswd_bak" "$HTPASSWD_FILE" \
                || echo "警告：恢复 .htpasswd 失败，请人工处理。" >&2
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

    if [ "$SKIP_SERVICES" = "1" ] && [ "$TEST_HEALTH" != "1" ]; then
        chmod 600 "$HTPASSWD_FILE" 2>/dev/null || true
        echo "已更新 config.ini 和 .htpasswd（AUTH_SKIP_SERVICES=1，跳过服务检查）。"
        return 0
    fi

    if [ "$SKIP_SERVICES" != "1" ]; then
        # 生产权限：沿用现网 root:www-data 600（当前 nginx 可读）。
        chown root:www-data "$HTPASSWD_FILE" 2>/dev/null || true
        chmod 600 "$HTPASSWD_FILE" 2>/dev/null || true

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

    if [ "$SKIP_SERVICES" != "1" ]; then
        # 外网健康检查：用 --config - 从 stdin 传凭据，避免 -u 出现在 ps。
        local esc_user esc_pass
        esc_user="$(printf '%s' "$user" | sed 's/\\/\\\\/g; s/"/\\"/g')"
        esc_pass="$(printf '%s' "$pass" | sed 's/\\/\\\\/g; s/"/\\"/g')"
        if ! printf 'user = "%s:%s"\n' "$esc_user" "$esc_pass" \
            | curl --config - -fsS --max-time 15 "$SITE_URL/api/health" >/dev/null; then
            rollback_and_die "HTTPS 健康检查失败（新凭据可能不正确），已回滚账号文件。"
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

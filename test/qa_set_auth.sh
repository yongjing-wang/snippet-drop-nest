#!/usr/bin/env bash
# 本机测试 deploy/set-auth.sh（不触碰生产路径、不调用 nginx/systemctl/curl 到生产）。
# 覆盖：show / set / 备份 / 注释保留 / htpasswd 重建 / 慢启动健康检查重试 /
#       健康检查超时回滚 / 空密码 / 两次不一致 / 用户名含冒号 / 控制字符。
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$HERE/../deploy/set-auth.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/idea-auth.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# Git Bash 下把 POSIX 临时路径转成 Python/Windows 可读路径
CONFIG="$TMP/config.ini"
HTPASSWD="$TMP/.htpasswd"
SLOW_PY="$TMP/slow_server.py"
if command -v cygpath >/dev/null 2>&1; then
    CONFIG="$(cygpath -m "$CONFIG")"
    HTPASSWD="$(cygpath -m "$HTPASSWD")"
    SLOW_PY="$(cygpath -m "$SLOW_PY")"
fi

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

cat > "$CONFIG" <<'EOF'
# top comment must survive
[site]
domain = example.test

# auth comment must survive
[auth]
username = olduser
password = oldpass

[limits]
page_size = 200
EOF
printf 'olduser:oldhash\n' > "$HTPASSWD"
chmod 600 "$HTPASSWD"
cp "$CONFIG" "$TMP/orig.ini"

echo "== --help =="
bash "$SCRIPT" --help | grep -q '修改用户名/密码'

echo "== show =="
show_out="$(AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
    AUTH_SKIP_SERVICES=1 bash "$SCRIPT" show)"
printf '%s\n' "$show_out"
grep -q 'username: olduser' <<<"$show_out"
grep -q 'password: oldpass' <<<"$show_out"
grep -q '可能被记录' <<<"$show_out"

echo "== set（跳过服务） =="
NEWPASS="qa-pass-$$"
printf 'newuser\n%s\n%s\n' "$NEWPASS" "$NEWPASS" \
    | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/set.out"
cat "$TMP/set.out"

grep -q '^username = newuser$' "$CONFIG"
grep -q "^password = ${NEWPASS}$" "$CONFIG"
grep -q '^# top comment must survive$' "$CONFIG"
grep -q '^# auth comment must survive$' "$CONFIG"
grep -q '^\[limits\]$' "$CONFIG"
[ "$(grep -c '^username = ' "$CONFIG")" -eq 1 ]
[ "$(grep -c '^password = ' "$CONFIG")" -eq 1 ]
# 只允许 username/password 两行发生 -/+（共 4 个 diff 行）
[ "$(diff -u "$TMP/orig.ini" "$CONFIG" | grep -Ec '^[+-][^+-]')" -eq 4 ]
[ -f "$HTPASSWD" ]
[ "$(stat -c '%a' "$HTPASSWD")" = "640" ] \
    || fail "重建后的 .htpasswd 权限不是 640"
head -n 1 "$HTPASSWD" | grep -Eq '^newuser:(\$apr1\$|\$2[aby]\$|\{SHA\})'
! grep -q '^olduser:' "$HTPASSWD"
grep -q '^olduser:oldhash$' "$HTPASSWD".bak-*
ls "$CONFIG".bak-* >/dev/null
[ "$(stat -c '%a' "$CONFIG".bak-* | head -n 1)" = "600" ]
[ "$(stat -c '%a' "$HTPASSWD".bak-* | head -n 1)" = "600" ]

# ---------------------------------------------------------------- 权限预检
echo "== 权限预检失败 → 回滚，原 640 必须恢复 =="
mkdir -p "$TMP/fakebin-fail"
cat > "$TMP/fakebin-fail/runuser" <<'SH'
#!/usr/bin/env bash
exit 1
SH
chmod +x "$TMP/fakebin-fail/runuser"
chmod 640 "$HTPASSWD"
cp "$CONFIG" "$TMP/before_perm.ini"
cp "$HTPASSWD" "$TMP/before_perm.htpasswd"
set +e
printf 'permfail\n%s\n%s\n' "$NEWPASS" "$NEWPASS" \
    | PATH="$TMP/fakebin-fail:$PATH" \
      AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 AUTH_TEST_PERMS=1 \
      bash "$SCRIPT" set > "$TMP/perm_fail.out" 2>&1
perm_rc=$?
set -e
cat "$TMP/perm_fail.out"
if [ "$perm_rc" -eq 0 ]; then
    fail "www-data 不可读时脚本仍然成功"
fi
grep -q 'www-data）无法读取 .htpasswd' "$TMP/perm_fail.out" \
    || fail "权限预检失败没有给出清晰错误"
diff -q "$TMP/before_perm.ini" "$CONFIG" >/dev/null \
    || fail "权限预检失败后 config.ini 未回滚"
diff -q "$TMP/before_perm.htpasswd" "$HTPASSWD" >/dev/null \
    || fail "权限预检失败后 .htpasswd 内容未回滚"
[ "$(stat -c '%a' "$HTPASSWD")" = "640" ] \
    || fail "权限预检失败后 .htpasswd 权限未恢复为原 640"
! grep -q '^permfail:' "$HTPASSWD"

echo "== 权限预检通过 → 继续 =="
mkdir -p "$TMP/fakebin-ok"
cat > "$TMP/fakebin-ok/runuser" <<'SH'
#!/usr/bin/env bash
exit 0
SH
chmod +x "$TMP/fakebin-ok/runuser"
printf 'permok\n%s\n%s\n' "$NEWPASS" "$NEWPASS" \
    | PATH="$TMP/fakebin-ok:$PATH" \
      AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 AUTH_TEST_PERMS=1 \
      bash "$SCRIPT" set > "$TMP/perm_ok.out" 2>&1
cat "$TMP/perm_ok.out"
grep -q '^username = permok$' "$CONFIG" \
    || fail "权限预检通过后没有写入新账号"
[ "$(stat -c '%a' "$HTPASSWD")" = "640" ] \
    || fail "权限预检通过后 .htpasswd 权限不是 640"

# ---------------------------------------------------------------- 健康检查
free_port() {
    python3 - <<'PY'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PY
}

cat > "$SLOW_PY" <<'PY'
import sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

delay = float(sys.argv[2])
time.sleep(delay)

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

# 只服务一次就退出，避免测试留下后台进程。
HTTPServer(("127.0.0.1", int(sys.argv[1])), H).handle_request()
PY

echo "== 健康检查：慢启动 2s 后成功 =="
PORT="$(free_port)"
python3 "$SLOW_PY" "$PORT" 2 &
SLOW_PID=$!
sleep 0.2

HEALTHPASS="${NEWPASS}-health"
printf 'healthuser\n%s\n%s\n' "$HEALTHPASS" "$HEALTHPASS" \
    | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 AUTH_TEST_HEALTH=1 \
      AUTH_HEALTH_URL="http://127.0.0.1:${PORT}/api/health" \
      bash "$SCRIPT" set > "$TMP/health_ok.out" 2>&1
wait "$SLOW_PID" 2>/dev/null || true
cat "$TMP/health_ok.out"
grep -q '服务已就绪' "$TMP/health_ok.out"
grep -q '^username = healthuser$' "$CONFIG"
grep -q '^healthuser:' "$HTPASSWD"

echo "== 健康检查：始终拒绝 → 超时回滚 =="
DEAD_PORT="$(free_port)"
cp "$CONFIG" "$TMP/before_timeout.ini"
cp "$HTPASSWD" "$TMP/before_timeout.htpasswd"
set +e
printf 'timeoutuser\n%s\n%s\n' "$HEALTHPASS" "$HEALTHPASS" \
    | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 AUTH_TEST_HEALTH=1 \
      AUTH_HEALTH_URL="http://127.0.0.1:${DEAD_PORT}/api/health" \
      AUTH_HEALTH_ATTEMPTS=3 AUTH_HEALTH_INTERVAL=0.2 \
      bash "$SCRIPT" set > "$TMP/health_fail.out" 2>&1
timeout_rc=$?
set -e
cat "$TMP/health_fail.out"
if [ "$timeout_rc" -eq 0 ]; then
    fail "健康检查超时本应失败，但脚本返回 0"
fi
grep -q '等待服务启动超时' "$TMP/health_fail.out"
grep -q '已回滚 config.ini 和 .htpasswd' "$TMP/health_fail.out"
diff -q "$TMP/before_timeout.ini" "$CONFIG" >/dev/null \
    || fail "回滚后 config.ini 与失败前不一致"
diff -q "$TMP/before_timeout.htpasswd" "$HTPASSWD" >/dev/null \
    || fail "回滚后 .htpasswd 与失败前不一致"
[ "$(stat -c '%a' "$HTPASSWD")" = "640" ] \
    || fail "回滚后 .htpasswd 权限不是原 640（被硬编码成 600 了）"
[ "$(stat -c '%a' "$CONFIG")" = "600" ] \
    || fail "回滚后 config.ini 权限不是 600"
! grep -q '^timeoutuser:' "$HTPASSWD"

# ---------------------------------------------------------------- HTTPS 重试
echo "== HTTPS 检查：延迟 2s 后成功 =="
HPORT="$(free_port)"
SPORT="$(free_port)"
python3 "$SLOW_PY" "$HPORT" 0 &
H_PID=$!
python3 "$SLOW_PY" "$SPORT" 2 &
S_PID=$!
sleep 0.2
HTTPSPASS="${NEWPASS}-https"
printf 'httpsuser\n%s\n%s\n' "$HTTPSPASS" "$HTTPSPASS" \
    | PATH="$TMP/fakebin-ok:$PATH" \
      AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 AUTH_TEST_PERMS=1 AUTH_TEST_HTTPS=1 \
      AUTH_HEALTH_URL="http://127.0.0.1:${HPORT}/api/health" \
      AUTH_SITE_URL="http://127.0.0.1:${SPORT}" \
      AUTH_HTTPS_ATTEMPTS=10 AUTH_HTTPS_INTERVAL=0.5 \
      bash "$SCRIPT" set > "$TMP/https_ok.out" 2>&1
wait "$H_PID" 2>/dev/null || true
wait "$S_PID" 2>/dev/null || true
cat "$TMP/https_ok.out"
grep -q 'HTTPS 健康检查通过' "$TMP/https_ok.out" \
    || fail "HTTPS 慢启动重试没有等到成功"
grep -q '^username = httpsuser$' "$CONFIG"
[ "$(stat -c '%a' "$HTPASSWD")" = "640" ] \
    || fail "HTTPS 成功后 .htpasswd 权限不是 640"

echo "== HTTPS 检查失败 → 回滚，原 640 必须恢复 =="
HPORT2="$(free_port)"
DEAD_SITE="$(free_port)"
python3 "$SLOW_PY" "$HPORT2" 0 &
H2_PID=$!
sleep 0.2
cp "$CONFIG" "$TMP/before_https_fail.ini"
cp "$HTPASSWD" "$TMP/before_https_fail.htpasswd"
set +e
printf 'httpsfail\n%s\n%s\n' "$HTTPSPASS" "$HTTPSPASS" \
    | PATH="$TMP/fakebin-ok:$PATH" \
      AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 AUTH_TEST_PERMS=1 AUTH_TEST_HTTPS=1 \
      AUTH_HEALTH_URL="http://127.0.0.1:${HPORT2}/api/health" \
      AUTH_SITE_URL="http://127.0.0.1:${DEAD_SITE}" \
      AUTH_HTTPS_ATTEMPTS=2 AUTH_HTTPS_INTERVAL=0.2 \
      bash "$SCRIPT" set > "$TMP/https_fail.out" 2>&1
https_rc=$?
set -e
wait "$H2_PID" 2>/dev/null || true
cat "$TMP/https_fail.out"
if [ "$https_rc" -eq 0 ]; then
    fail "HTTPS 健康检查失败时脚本仍然成功"
fi
grep -q 'HTTPS 健康检查失败' "$TMP/https_fail.out" \
    || fail "HTTPS 失败没有给出清晰错误"
diff -q "$TMP/before_https_fail.ini" "$CONFIG" >/dev/null \
    || fail "HTTPS 失败后 config.ini 未回滚"
diff -q "$TMP/before_https_fail.htpasswd" "$HTPASSWD" >/dev/null \
    || fail "HTTPS 失败后 .htpasswd 内容未回滚"
[ "$(stat -c '%a' "$HTPASSWD")" = "640" ] \
    || fail "HTTPS 失败后 .htpasswd 权限未恢复为原 640"

# ---------------------------------------------------------------- 落盘校验
# 模拟上次事故：.htpasswd 的哈希与 config.ini 的密码对不上。写完之后这一步
# 必须发现并回滚，而不是放行到 nginx/reload/健康检查。
echo "== 落盘校验：.htpasswd 与 config.ini 不一致 → 回滚 =="
# 桩只做两件事：写入模式故意落一个"其他密码"的合法 apr1 哈希；校验模式回调真实实现。
# 真实 htpasswd 的位置用 command -v 取（Git Bash 下没有 htpasswd，就走 openssl 兜底）。
REAL_HTPASSWD="$(command -v htpasswd || true)"
mkdir -p "$TMP/fakebin-badhash"
cat > "$TMP/fakebin-badhash/htpasswd" <<SH
#!/usr/bin/env bash
# 参数形态：htpasswd -c -i <文件> <用户名>  → 文件是 \$3，用户名是 \$4
if [[ "\${1:-}" == -*c* ]]; then
    # 写入模式：丢掉真实密码，落一个别的密码的哈希（模拟"两次输成同一个错值"）
    cat >/dev/null
    printf '%s\n' "\${4:-admin}:\$apr1\$zzzzzzzz\$lTHbV7CqX5S1bV0m6QJ1w0" > "\${3}"
    exit 0
fi
if [ -n "$REAL_HTPASSWD" ]; then
    exec "$REAL_HTPASSWD" "\$@"
fi
exit 1
SH
chmod +x "$TMP/fakebin-badhash/htpasswd"
cp "$CONFIG" "$TMP/before_badhash.ini"
cp "$HTPASSWD" "$TMP/before_badhash.htpasswd"
BADPASS="${NEWPASS}-badhash"
set +e
printf 'badhashuser\n%s\n%s\n' "$BADPASS" "$BADPASS" \
    | PATH="$TMP/fakebin-badhash:$PATH" \
      AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 \
      bash "$SCRIPT" set > "$TMP/badhash.out" 2>&1
badhash_rc=$?
set -e
cat "$TMP/badhash.out"
if [ "$badhash_rc" -eq 0 ]; then
    fail ".htpasswd 与 config.ini 不一致时脚本仍然成功"
fi
grep -q '落盘校验失败' "$TMP/badhash.out" \
    || fail "落盘校验失败没有给出清晰错误"
# 必须精确命中"哈希与密码不匹配"这条，而不是被用户名检查先拦下来
grep -q '哈希与 config.ini 的密码不匹配' "$TMP/badhash.out" \
    || fail "落盘校验没有校验到哈希本身（可能只是被用户名检查拦下）"
grep -q '已回滚 config.ini 和 .htpasswd' "$TMP/badhash.out" \
    || fail "落盘校验失败后没有回滚"
diff -q "$TMP/before_badhash.ini" "$CONFIG" >/dev/null \
    || fail "落盘校验失败后 config.ini 未回滚"
diff -q "$TMP/before_badhash.htpasswd" "$HTPASSWD" >/dev/null \
    || fail "落盘校验失败后 .htpasswd 未回滚"
! grep -q '^badhashuser:' "$HTPASSWD"

# 正路：正常写入后落盘校验通过（无 htpasswd 的机器走 openssl 兜底路径）
echo "== 落盘校验：正常写入 → 通过（openssl 兜底或 htpasswd -vb） =="
OKPASS="${NEWPASS}-verifyok"
printf 'verifyok\n%s\n%s\n' "$OKPASS" "$OKPASS" \
    | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/verify_ok.out" 2>&1
cat "$TMP/verify_ok.out"
grep -q '^username = verifyok$' "$CONFIG" \
    || fail "落盘校验通过后没有写入新账号"
grep -q '^verifyok:' "$HTPASSWD" \
    || fail "落盘校验通过后 .htpasswd 里没有新用户"
! grep -q '落盘校验失败' "$TMP/verify_ok.out" \
    || fail "正常路径被落盘校验误判为失败"

# 生产走的是 htpasswd -vbi 分支。本地未必有 htpasswd，用一个只实现 -vbi 的替身，
# 确保"哈希对得上才通过、对不上就失败"这条规则真的被执行（不能只测 openssl 兜底）。
echo "== 落盘校验：htpasswd -vbi 分支 =="
if [ -n "$REAL_HTPASSWD" ]; then
    echo "    （本机已有 htpasswd，vbi 分支随上面的正常路径覆盖）"
else
    # 本机没有 htpasswd：用只实现 -vbi 的替身，强制走到生产那条分支
    mkdir -p "$TMP/fakebin-vbi"
    cat > "$TMP/fakebin-vbi/htpasswd" <<'SH'
#!/usr/bin/env bash
# 写入（-c -i 文件 用户名）：从 stdin 读密码，落 apr1
if [[ "${1:-}" == -*c* ]]; then
    IFS= read -r pass
    printf '%s:%s\n' "$4" "$(printf '%s' "$pass" | openssl passwd -apr1 -stdin)" > "$3"
    exit 0
fi
# 校验（-vbi 文件 用户名）：从 stdin 读密码，按文件里的 salt 重算比对
[ "$1" = "-vbi" ] || { echo "stub: unexpected $*" >&2; exit 9; }
IFS= read -r pass
line="$(head -n 1 "$2")"
salt="$(printf '%s' "$line" | cut -d'$' -f3)"
want="$(printf '%s' "$pass" | openssl passwd -apr1 -salt "$salt" -stdin)"
[ "$line" = "$3:$want" ] && { echo ok; exit 0; }
echo "Password for user $3 incorrect." >&2
exit 1
SH
    chmod +x "$TMP/fakebin-vbi/htpasswd"
    VBPASS="${NEWPASS}-vbi"
    printf 'vbiuser\n%s\n%s\n' "$VBPASS" "$VBPASS" \
        | PATH="$TMP/fakebin-vbi:$PATH" \
          AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
          AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/vbi_ok.out" 2>&1
    cat "$TMP/vbi_ok.out"
    grep -q '^username = vbiuser$' "$CONFIG" \
        || fail "htpasswd -vbi 分支的正常写入没有通过"
    grep -q '已更新 config.ini' "$TMP/vbi_ok.out" \
        || fail "htpasswd -vbi 分支没有走到成功分支"
fi

# ---------------------------------------------------------------- 输入校验
echo "== 拒绝空密码 =="
before="$(sha256sum "$CONFIG")"
set +e
printf 'u\n\n' | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
    AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/empty.out" 2>&1
empty_rc=$?
set -e
if [ "$empty_rc" -eq 0 ]; then
    fail "空密码被接受"
fi
[ "$before" = "$(sha256sum "$CONFIG")" ] || fail "空密码场景修改了 config.ini"

echo "== 拒绝两次密码不一致 =="
set +e
printf 'u\npass1\npass2\n' | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
    AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/mismatch.out" 2>&1
mismatch_rc=$?
set -e
if [ "$mismatch_rc" -eq 0 ]; then
    fail "两次不一致被接受"
fi
grep -q '两次密码不一致' "$TMP/mismatch.out" \
    || fail "两次不一致没有给出提示"
[ "$before" = "$(sha256sum "$CONFIG")" ] || fail "两次不一致场景修改了 config.ini"

echo "== 拒绝用户名含冒号 =="
set +e
printf 'bad:user\npass\npass\n' \
    | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/colon.out" 2>&1
colon_rc=$?
set -e
if [ "$colon_rc" -eq 0 ]; then
    fail "含冒号的用户名被接受"
fi
grep -q '不能包含冒号或空白' "$TMP/colon.out" \
    || fail "含冒号的用户名没有给出提示"
[ "$before" = "$(sha256sum "$CONFIG")" ] || fail "含冒号用户名场景修改了 config.ini"

echo "== 控制字符提示并重新输入 =="
CTRLPASS="${NEWPASS}-ctrl"
printf 'bad\001user\nctrluser\n%s\n%s\n' "$CTRLPASS" "$CTRLPASS" \
    | AUTH_CONFIG_FILE="$CONFIG" AUTH_HTPASSWD_FILE="$HTPASSWD" \
      AUTH_SKIP_SERVICES=1 bash "$SCRIPT" set > "$TMP/ctrl.out" 2>&1
cat "$TMP/ctrl.out"
grep -q '检测到控制字符' "$TMP/ctrl.out" \
    || fail "控制字符没有给出提示"
grep -q '^username = ctrluser$' "$CONFIG" \
    || fail "重新输入后没有使用合法用户名"

echo "SET_AUTH: 全部通过"

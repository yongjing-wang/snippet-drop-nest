#!/usr/bin/env bash
# deploy.sh 的前置检查自测（不需要 root，不会真的部署）
# 验证：缺文件时能不能挡住、参数解析对不对、guard 有没有生效。

BUNDLE="/mnt/m/idea center/bundle"
WORK="/tmp/deploytest"
rm -rf "$WORK"; mkdir -p "$WORK"
cp -r "$BUNDLE"/. "$WORK"/
cd "$WORK" || exit 1

pass=0; fail=0
chk() {  # chk <名字> <期望退出码> <实际退出码> [额外输出]
    if [ "$2" = "$3" ]; then
        echo "OK   $1"; pass=$((pass+1))
    else
        echo "FAIL $1  期望 exit=$2 实际 exit=$3"; echo "     ${4:-}"; fail=$((fail+1))
    fi
}

echo "=== 1. 缺 config.ini 应被挡住 ==="
mv config.ini config.ini.bak
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 config.ini 退出码 1" 1 "$rc" "$out"
case "$out" in *"config.ini"*) echo "OK   报错里点名了 config.ini"; pass=$((pass+1));;
                      *) echo "FAIL 报错里没点名 config.ini"; echo "$out"; fail=$((fail+1));; esac
mv config.ini.bak config.ini

echo ""
echo "=== 2. 缺 wheels/ 应被挡住 ==="
mv wheels wheels.bak
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 wheels 退出码 1" 1 "$rc" "$out"
case "$out" in *"wheels"*) echo "OK   报错里点名了 wheels"; pass=$((pass+1));;
                      *) echo "FAIL 报错里没点名 wheels"; fail=$((fail+1));; esac
mv wheels.bak wheels

echo ""
echo "=== 3. 缺 requirements.txt 应被挡住 ==="
mv requirements.txt requirements.txt.bak
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 requirements.txt 退出码 1" 1 "$rc" "$out"
mv requirements.txt.bak requirements.txt

echo ""
echo "=== 4. 缺 app/ 应被挡住 ==="
mv app app.bak
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 app/ 退出码 1" 1 "$rc" "$out"
mv app.bak app

echo ""
echo "=== 5. 缺 idea.service / idea.conf 应被挡住 ==="
mv idea.service idea.service.bak
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 idea.service 退出码 1" 1 "$rc" "$out"
mv idea.service.bak idea.service
mv idea.conf idea.conf.bak
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 idea.conf 退出码 1" 1 "$rc" "$out"
mv idea.conf.bak idea.conf

echo ""
echo "=== 6. config.ini 缺 [auth] 应被挡住 ==="
cp config.ini config.ini.bak
sed -i 's/^username = .*/username =/' config.ini
out=$(bash deploy.sh 2>&1); rc=$?
chk "缺 username 退出码 1" 1 "$rc" "$out"
case "$out" in *"username"*) echo "OK   报错里点名了 username"; pass=$((pass+1));;
                      *) echo "FAIL 报错里没点名 username"; fail=$((fail+1));; esac
cp config.ini.bak config.ini

echo ""
echo "=== 7. 参数解析 ==="
out=$(bash deploy.sh --bogus 2>&1); rc=$?
chk "未知参数退出码 1" 1 "$rc" "$out"
case "$out" in *"--harden"*) echo "OK   提示里列出了可用参数"; pass=$((pass+1));;
                      *) echo "FAIL 提示里没列参数"; fail=$((fail+1));; esac

out=$(bash deploy.sh --help 2>&1); rc=$?
chk "--help 退出码 0" 0 "$rc" "$out"
case "$out" in *"--harden"*) echo "OK   --help 里有 --harden"; pass=$((pass+1));;
                      *) echo "FAIL --help 里没 --harden"; fail=$((fail+1));; esac

echo ""
echo "=== 8. 全部文件齐了，应卡在「不是 root」这一步 ==="
out=$(bash deploy.sh 2>&1); rc=$?
if grep -q "用 root 跑" <<<"$out"; then
    echo "OK   卡在 root 检查（说明前面的检查全过了）"; pass=$((pass+1))
else
    echo "FAIL 没卡在 root 检查：$out"; fail=$((fail+1))
fi

echo ""
echo "=== 9. 部署脚本里的关键约束（静态检查）==="
# 9a. cp -r 必须带 /. 
if grep -q 'cp -r "\$SRC/wheels/\." "\$OFFLINE/wheels/"' deploy.sh; then
    echo "OK   cp -r wheels 带 /. （不会拷成 wheels/wheels/）"; pass=$((pass+1))
else
    echo "FAIL cp -r wheels 没带 /. "; fail=$((fail+1))
fi
# 9b. pip 引导必须 --ignore-installed
if grep -q -- '--no-index --ignore-installed --find-links="\$OFFLINE/wheels" pip' deploy.sh; then
    echo "OK   pip 引导带 --ignore-installed"; pass=$((pass+1))
else
    echo "FAIL pip 引导缺 --ignore-installed"; fail=$((fail+1))
fi
# 9c. 离线装依赖必须 -r + --no-index
if grep -q -- '--no-index --find-links="\$OFFLINE/wheels" -r "\$OFFLINE/requirements.txt"' deploy.sh; then
    echo "OK   离线装依赖用 -r requirements.txt + --no-index"; pass=$((pass+1))
else
    echo "FAIL 离线装依赖没用 -r/--no-index"; fail=$((fail+1))
fi
# 9d. 绝不能有 --no-deps（那会漏掉传递依赖）
if grep -q -- '--no-deps' deploy.sh; then
    echo "FAIL deploy.sh 里出现了 --no-deps（会漏传递依赖）"; fail=$((fail+1))
else
    echo "OK   deploy.sh 里没有 --no-deps"; pass=$((pass+1))
fi
# 9e. venv 必须 --without-pip
if grep -q -- 'venv --without-pip' deploy.sh; then
    echo "OK   venv 用 --without-pip（绕开 ensurepip 缺失）"; pass=$((pass+1))
else
    echo "FAIL venv 没带 --without-pip"; fail=$((fail+1))
fi
# 9f. config.ini 权限必须 600
if grep -q 'install -m 600 -o idea -g idea' deploy.sh; then
    echo "OK   config.ini 用 install -m 600"; pass=$((pass+1))
else
    echo "FAIL config.ini 权限不是 600"; fail=$((fail+1))
fi
# 9g. .htpasswd 权限 640，不是 644
if grep -q 'chmod 640 "\$HPASS"' deploy.sh; then
    echo "OK   .htpasswd 权限 640"; pass=$((pass+1))
else
    echo "FAIL .htpasswd 权限不是 640"; fail=$((fail+1))
fi
# 9h. swap 必须幂等
if grep -q '\[ ! -f /swapfile \]' deploy.sh; then
    echo "OK   swap 有 [ -f /swapfile ] 幂等判断"; pass=$((pass+1))
else
    echo "FAIL swap 缺幂等判断"; fail=$((fail+1))
fi
# 9i. ufw 必须放行 22
if grep -q 'ufw allow 22/tcp' deploy.sh; then
    echo "OK   ufw 放行了 22/tcp（不锁死自己）"; pass=$((pass+1))
else
    echo "FAIL ufw 没放行 22/tcp"; fail=$((fail+1))
fi
# 9j. 加固必须 opt-in
if grep -q 'HARDEN=0' deploy.sh && grep -q '\[ "\$HARDEN" -eq 1 \]' deploy.sh; then
    echo "OK   加固段默认不跑（要 --harden）"; pass=$((pass+1))
else
    echo "FAIL 加固段不是 opt-in"; fail=$((fail+1))
fi
# 9k. 绝对不能出现改 SSH 端口 / 禁 root / 禁密码登录
for bad in "Port 22" "PermitRootLogin" "PasswordAuthentication"; do
    if grep -q "$bad" deploy.sh; then
        echo "FAIL deploy.sh 里出现了 '$bad'（SSH 加固必须是手工的）"; fail=$((fail+1))
    else
        echo "OK   deploy.sh 里没有 '$bad'"; pass=$((pass+1))
    fi
done
# 9l. certbot 必须在 ufw 之前（行号比较）
cert_line=$(grep -n 'certbot --nginx' deploy.sh | head -1 | cut -d: -f1)
ufw_line=$(grep -n 'ufw --force enable' deploy.sh | head -1 | cut -d: -f1)
if [ -n "$cert_line" ] && [ -n "$ufw_line" ] && [ "$cert_line" -lt "$ufw_line" ]; then
    echo "OK   certbot 在 ufw 之前（$cert_line < $ufw_line）"; pass=$((pass+1))
else
    echo "FAIL certbot($cert_line) 不在 ufw($ufw_line) 之前"; fail=$((fail+1))
fi
# 9m. nginx(www-data) 必须能穿越 $APP 并读到 static/
#     否则 health 正常但 / 与 /app.js 全是 403（Permission denied）。
if grep -q 'chmod 751 "\$APP"' deploy.sh && grep -q 'a+rX "\$APP/static"' deploy.sh && grep -q 'go-w "\$APP/static"' deploy.sh; then
    echo "OK   /srv/idea 对 other 可穿越、static 可读（nginx 不会 403）"; pass=$((pass+1))
else
    echo "FAIL /srv/idea 仍是 750 或 static 未放开——nginx(www-data) 会 403"; fail=$((fail+1))
fi

echo ""
echo "=== 10. nginx 配置的关键约束 ==="
# 10a. auth_basic 必须在 server 层（不在 location 里）
if grep -q '^\s*auth_basic\s*"idea";' idea.conf; then
    echo "OK   auth_basic 存在（server 层）"; pass=$((pass+1))
else
    echo "FAIL 找不到 auth_basic"; fail=$((fail+1))
fi
# 10b. listen 443 ssl http2（不是独立的 http2 on;）
if grep -q 'listen 443 ssl http2;' idea.conf; then
    echo "OK   listen 443 ssl http2"; pass=$((pass+1))
else
    echo "FAIL listen 写法不对"; fail=$((fail+1))
fi
if grep -q '^\s*http2 on;' idea.conf; then
    echo "FAIL 出现了独立的 'http2 on;'（nginx 1.18.0 不认）"; fail=$((fail+1))
else
    echo "OK   没有独立的 http2 on;"; pass=$((pass+1))
fi
# 10c. limit_req rate=10r/s burst=30
if grep -q 'rate=10r/s' idea.conf && grep -q 'burst=30' idea.conf; then
    echo "OK   limit_req rate=10r/s burst=30"; pass=$((pass+1))
else
    echo "FAIL 限流参数不对"; fail=$((fail+1))
fi
# 10d. 两个 location 都要有安全头（add_header 不继承）
loc_count=$(grep -c 'location ' idea.conf)
sniff_count=$(grep -c 'X-Content-Type-Options' idea.conf)
frame_count=$(grep -c 'X-Frame-Options' idea.conf)
ref_count=$(grep -c 'Referrer-Policy' idea.conf)
if [ "$sniff_count" -ge 2 ] && [ "$frame_count" -ge 2 ] && [ "$ref_count" -ge 2 ]; then
    echo "OK   安全头在每个 location 里都写了（nosniff $sniff_count / DENY $frame_count / referrer $ref_count）"; pass=$((pass+1))
else
    echo "FAIL 安全头没写全（nosniff $sniff_count / DENY $frame_count / referrer $ref_count，至少各 2）"; fail=$((fail+1))
fi
# 10e. 不能有 CORS 头（要排除注释行，注释里有说明文字）
if grep -vE '^\s*#' idea.conf | grep -q 'Access-Control-Allow-Origin'; then
    echo "FAIL nginx 里加了 CORS 头（方案里不需要跨源）"; fail=$((fail+1))
else
    echo "OK   没有 CORS 头（注释里的说明不算）"; pass=$((pass+1))
fi
# 10f. Authorization 要透传
if grep -q 'proxy_set_header   Authorization' idea.conf; then
    echo "OK   Authorization 透传"; pass=$((pass+1))
else
    echo "FAIL Authorization 没透传"; fail=$((fail+1))
fi

echo ""
echo "=== 11. systemd unit ==="
if grep -q 'User=idea' idea.service && grep -q 'WorkingDirectory=/srv/idea/app' idea.service \
   && grep -q 'MemoryMax=400M' idea.service; then
    echo "OK   User / WorkingDirectory / MemoryMax 都对"; pass=$((pass+1))
else
    echo "FAIL systemd 关键项缺失"; fail=$((fail+1))
fi
if grep -q 'WantedBy=multi-user.target' idea.service; then
    echo "OK   WantedBy=multi-user.target"; pass=$((pass+1))
else
    echo "FAIL 缺 WantedBy"; fail=$((fail+1))
fi

echo ""
echo "=== 12. bundle 内容 ==="
n_whl=$(ls wheels/*.whl 2>/dev/null | wc -l)
if [ "$n_whl" -eq 35 ]; then echo "OK   wheels 35 个"; pass=$((pass+1));
else echo "FAIL wheels $n_whl 个（预期 35）"; fail=$((fail+1)); fi
n_win=$(ls wheels/ 2>/dev/null | grep -c -E 'win_amd64|win32')
if [ "$n_win" -eq 0 ]; then echo "OK   零个 Windows wheel"; pass=$((pass+1));
else echo "FAIL $n_win 个 Windows wheel"; fail=$((fail+1)); fi
if ls wheels/pip-*.whl >/dev/null 2>&1; then echo "OK   含 pip 的 wheel"; pass=$((pass+1));
else echo "FAIL 缺 pip 的 wheel"; fail=$((fail+1)); fi
# 页面不能有 CDN 外链
# ⚠️ 只认双引号紧跟 src=/href= 的 http(s)://：favicon 是 data: URI，
#    内含 xmlns='http://www.w3.org/2000/svg'（单引号），不是外链。
if grep -oE '(src|href)="https?://[^"]*"' static/index.html | grep -q .; then
    echo "FAIL index.html 骨架里有外链"; fail=$((fail+1))
else
    echo "OK   index.html 骨架无外链"; pass=$((pass+1))
fi
for f in static/app.js static/app.css; do
    if grep -qE 'https?://' "$f"; then
        echo "FAIL $f 里有 http(s):// 外链"; fail=$((fail+1))
    else
        echo "OK   $f 里无外链"; pass=$((pass+1))
    fi
done
# config.ini 权限位：源文件不该是 644 明文进 git
if grep -q 'install -m 600' deploy.sh; then echo "OK   config.ini 部署时收紧到 600"; pass=$((pass+1));
else echo "FAIL config.ini 权限没收紧"; fail=$((fail+1)); fi

echo ""
echo "=================================================="
echo "DEPLOY-SELF-TEST: $pass passed, $fail failed"
rm -rf "$WORK"
[ "$fail" -eq 0 ] || exit 1

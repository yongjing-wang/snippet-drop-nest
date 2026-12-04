#!/usr/bin/env bash
#
# deploy.sh —— 个人 Idea 采集站一键部署（方案 §14.4.1）
#
# 用法：
#   sudo ./deploy.sh              # 只做「安装」（第 1~8、10 步），可重复跑
#   sudo ./deploy.sh --harden     # 安装 + 「加固」（第 9 步：ufw / swap / 时区）
#   sudo ./deploy.sh --reset-auth # 强制用 config.ini 重新生成 .htpasswd（改了密码时用）
#   sudo ./deploy.sh --no-certbot # 跳过签证书（本机演练 / DNS 还没指过来时用）
#
# bundle 目录结构（这个脚本和下面这些东西同级，§14.1）：
#   deploy.sh  requirements.txt  config.ini  idea.service  idea.conf
#   wheels/    app/    static/
#
# 设计原则：
#   1. set -euo pipefail —— 出错即停，绝不带着半成品往下跑。
#   2. 默认只做加法，**任何一步都可以重复跑**（幂等）。
#   3. **会致命的操作不自动化**：改 SSH 端口、禁 root 登录、禁密码登录
#      这三项手工做（决策 14：本阶段完全不管）。
#      自动化"会留疤"的操作可以，自动化"会致命"的不能。
#   4. certbot 排在 ufw 之前 —— 签发要靠 80 端口做 HTTP-01 验证，
#      先把 443 关上会导致证书签不出来。
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"     # 脚本所在目录 = bundle 根（wheels/ 与它同级）
APP=/srv/idea
OFFLINE=$APP/offline
DOMAIN_PLACEHOLDER='idea.flexpal.com.cn'   # idea.conf / idea.service 里的占位域名

HARDEN=0
RESET_AUTH=0
USE_CERTBOT=1
for arg in "$@"; do
    case "$arg" in
        --harden)     HARDEN=1 ;;
        --reset-auth) RESET_AUTH=1 ;;
        --no-certbot) USE_CERTBOT=0 ;;
        -h|--help)    sed -n '1,30p' "$0"; exit 0 ;;
        *) echo "未知参数：$arg（可用：--harden / --reset-auth / --no-certbot）"; exit 1 ;;
    esac
done

say()  { echo "==> $*"; }
note() { echo "    $*"; }
die()  { echo "!! $*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# 0. 前置检查
#
# ⚠️ **顺序很重要**：bundle 完整性检查排在 root 检查**前面**。
#    因为 bundle 的问题在**任何机器上**都能查出来，而 root 检查要求当前就是 root
#    ——如果把 root 检查放前面，非 root 用户跑脚本只会看到"用 root 跑"，
#    永远看不到"你的 bundle 缺了哪个文件"。反过来先查 bundle，
#    缺文件时立刻能指出缺哪个；bundle 齐了才轮到问你要不要 root。
# ---------------------------------------------------------------------------
[ -d "$SRC/wheels" ]           || die "bundle 里缺 wheels/（§14.7.1 打包：跑 package-wheels.ps1）"
[ -f "$SRC/requirements.txt" ] || die "bundle 里缺 requirements.txt"
[ -f "$SRC/config.ini" ]       || die "bundle 里缺 config.ini（唯一配置文件，决策 11）"
[ -d "$SRC/app" ]              || die "bundle 里缺 app/"
[ -d "$SRC/static" ]           || die "bundle 里缺 static/"
[ -f "$SRC/idea.service" ]     || die "bundle 里缺 idea.service"
[ -f "$SRC/idea.conf" ]        || die "bundle 里缺 idea.conf"

# 从 config.ini 读要注入到 nginx / systemd 的值。
# ⚠️ INI 的行尾注释不生效（§3.1），所以这里读出来的就是原值，不会被注释污染。
CFG_DOMAIN=$(sed -n 's/^domain[[:space:]]*=[[:space:]]*//p' "$SRC/config.ini" | head -1)
CFG_PORT=$(sed -n 's/^port[[:space:]]*=[[:space:]]*//p'     "$SRC/config.ini" | head -1)
CFG_USER=$(sed -n 's/^username[[:space:]]*=[[:space:]]*//p' "$SRC/config.ini" | head -1)
CFG_PASS=$(sed -n 's/^password[[:space:]]*=[[:space:]]*//p' "$SRC/config.ini" | head -1)

[ -n "$CFG_DOMAIN" ] || die "config.ini 里缺 [site] domain"
[ -n "$CFG_PORT" ]   || die "config.ini 里缺 [server] port"
[ -n "$CFG_USER" ]   || die "config.ini 里缺 [auth] username"
[ -n "$CFG_PASS" ]   || die "config.ini 里缺 [auth] password"

# bundle 检查过了，才问权限
[ "$(id -u)" -eq 0 ] || die "用 root 跑（sudo ./deploy.sh）"
command -v nginx   >/dev/null 2>&1 || die "先装 nginx：apt install -y nginx"
command -v python3 >/dev/null 2>&1 || die "先装 python3：apt install -y python3"

say "部署 $CFG_DOMAIN（app 监听 127.0.0.1:$CFG_PORT），bundle 在 $SRC"
note "加固段：$([ "$HARDEN" -eq 1 ] && echo '会跑（--harden）' || echo '跳过（加 --harden 才跑）')"

# ---------------------------------------------------------------------------
# 1. 用户 + 目录骨架
# ---------------------------------------------------------------------------
say "[1/10] 建用户和目录"
id -u idea >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin idea
mkdir -p "$APP"/{app,static,logs,venv} "$OFFLINE/wheels"
mkdir -p "$APP"/data/{queue,done,failed,gone,uploads,trash,archives}
mkdir -p /var/www/certbot                     # ACME HTTP-01 的根（§13）

# 1a. 拷代码和页面。用 tar 而不是 cp -r：一是避开「拷进已存在目录多一层」的坑，
#     二是顺手排除 __pycache__（拷过来的 .pyc 是打包机的 Python 版本编的，
#     留着会有陈旧字节码），三是**不碰服务器上已有的 config.ini**。
say "    拷 app/ 和 static/"
mkdir -p "$APP/app" "$APP/static"
(cd "$SRC/app"    && tar -cf - --exclude='__pycache__' --exclude='config.ini' .) | (cd "$APP/app"    && tar -xf -)
(cd "$SRC/static" && tar -cf - --exclude='*.log' .)                             | (cd "$APP/static" && tar -xf -)

# 1b. 唯一配置文件（决策 11）。明文密码，所以 600、属主 idea。
#     ⚠️ 这一步必须在拷代码**之后**——顺序反了会被上面的 tar 覆盖掉权限位。
say "    写 config.ini（权限 600）"
install -m 600 -o idea -g idea "$SRC/config.ini" "$APP/app/config.ini"

chown -R idea:idea "$APP"
# data/ 和 logs/ 必须 idea 可写（写入全靠 os.replace，目录不可写就抓不了）
chmod 750 "$APP/data" "$APP/data/queue" "$APP/data/done" \
           "$APP/data/failed" "$APP/data/gone" \
           "$APP/data/uploads" "$APP/data/trash" \
           "$APP/data/archives" "$APP/logs"
# ⚠️ $APP 不能是 750：nginx worker 跑在 www-data，而 idea 账户的文件
#    在 750 下对「other」完全不可达 → / 和 /app.js 直接 403
#    （Permission denied，见 /var/log/nginx/error.log）。
#    这里给 other 只留 +x（可穿越），不给读目录列表的权限；
#    static/ 是公开资源，单独放开读权限。
chmod 751 "$APP"
chmod -R a+rX "$APP/static"
# tar 从 Windows 带过来的是 777/666，去掉 group/other 的写位，收紧到 755/644
chmod -R go-w "$APP/static"

# 1c. 用 config.ini 里的凭据生成 .htpasswd（非交互）——这就是表里的第 7 步。
#     决策 17：用户名密码只写在 config.ini 里；.htpasswd 是它生成出来的**哈希文件**，
#     不是第二个配置源。
say "    生成 /etc/nginx/.htpasswd"
HPASS=/etc/nginx/.htpasswd
gen_htpasswd() {
    if command -v htpasswd >/dev/null 2>&1; then
        htpasswd -cb "$HPASS" "$CFG_USER" "$CFG_PASS"
    elif command -v openssl >/dev/null 2>&1; then
        # 没装 apache2-utils 时的退路：openssl 出的 $apr1$ nginx 也认
        note "没有 htpasswd，用 openssl passwd -apr1 生成（效果相同）"
        printf '%s:%s\n' "$CFG_USER" "$(openssl passwd -apr1 "$CFG_PASS")" > "$HPASS"
    else
        die "既没有 htpasswd 也没有 openssl：apt install -y apache2-utils"
    fi
}
if [ -f "$HPASS" ] && [ "$RESET_AUTH" -eq 0 ]; then
    note "已存在，保留不动（要按 config.ini 重新生成：./deploy.sh --reset-auth）"
    note "改密码就能踢掉所有人——这是纯 Basic Auth 唯一的吊销手段（§12.3.3）"
else
    gen_htpasswd
    note "已按 config.ini 的 [auth] 生成（用户 $CFG_USER）"
fi
# ⚠️ 不要 644：那等于把哈希公开给同机任何人。640 root:www-data 够 nginx 读。
chmod 640 "$HPASS"
chown root:www-data "$HPASS"

# ---------------------------------------------------------------------------
# 2. 离线装依赖（§14.7.1 / §14.7.2 路 A）
# ---------------------------------------------------------------------------
say "[2/10] 离线安装依赖（--no-index，一个字节都不从网上下）"
# ⚠️ 带 /. —— `cp -r "$SRC/wheels" "$OFFLINE/"` 拷进已存在的目录会变成 wheels/wheels/
cp -r "$SRC/wheels/." "$OFFLINE/wheels/"
cp "$SRC/requirements.txt" "$OFFLINE/"

WHEEL_N=$(find "$OFFLINE/wheels" -name '*.whl' | wc -l)
WIN_N=$(find "$OFFLINE/wheels" -name '*win_amd64*' -o -name '*win32*' | wc -l)
note "wheels/ 共 $WHEEL_N 个 .whl（预期 35 个），其中 Windows 包 $WIN_N 个（预期 0）"
[ "$WIN_N" -eq 0 ] || die "包里混进了 Windows wheel——§14.7.1 的 --platform 没写对"

# 决策 13：wheel 的 cp 版本必须和服务器上的 Python 一致，否则装不上。
PYVER_SYS=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
PYTAG="cp${PYVER_SYS/./}"          # 3.10 -> cp310
note "服务器 Python：$PYVER_SYS（决策 13：按这个版本打包 wheel）"
if ! ls "$OFFLINE"/wheels/*"${PYTAG}"*.whl >/dev/null 2>&1; then
    note "⚠️ wheels/ 里没有 $PYTAG 的包——确认打包时的 --python-version 和 --abi 是不是 $PYVER_SYS"
    note "   （lxml / pydantic_core / uvloop / httptools 这四个带 C 扩展，版本不对当场就装不上）"
fi

# 坑 1：python3-venv 没装时 `python3 -m venv` 报 ensurepip is not available。
# 路 A：venv 本身（stdlib 部分）不依赖 ensurepip → --without-pip，再用 wheels/ 里的
# pip wheel 自举。整条路径零外部工具（连 unzip 都不用，python3 -m zipfile 是标准库）。
if [ -x "$APP/venv/bin/python" ] && "$APP/venv/bin/python" -m pip --version >/dev/null 2>&1; then
    note "venv 已就绪且带 pip，跳过引导（幂等）"
else
    if [ ! -x "$APP/venv/bin/python" ]; then
        python3 -m venv --without-pip "$APP/venv" \
            || die "建 venv 失败：apt install -y python3-venv（联网时最省事，§14.7.2 路 B）"
    fi
    rm -rf /tmp/pipkit && mkdir -p /tmp/pipkit
    # 用 python 的 glob 而不是 shell 展开：wheels/ 里有多个 pip 版本时 shell 展开会炸
    python3 -c 'import glob,sys,zipfile; f=sorted(glob.glob(sys.argv[1]))[-1]; \
                zipfile.ZipFile(f).extractall("/tmp/pipkit"); print("    解出 " + f)' \
             "$OFFLINE/wheels/pip-*.whl"

    # ⚠️ --ignore-installed 不能省！少了它，pip 会把 PYTHONPATH 里那份当成"已装好"，
    #    打印 Requirement already satisfied，venv 里实际是空的 → 下一步 No module named pip
    PYTHONPATH=/tmp/pipkit "$APP/venv/bin/python" -m pip install \
        --no-index --ignore-installed --find-links="$OFFLINE/wheels" pip
fi
"$APP/venv/bin/python" -m pip --version | sed 's/^/    venv 里的 pip：/'

# ⚠️ 必须 -r requirements.txt，不能用裸包名：裸包名让 pip 现场解析依赖，
#    离线时它会去找索引 → 卡死。--no-index 禁止访问任何索引。
if ! "$APP/venv/bin/python" -c 'import fastapi, uvicorn, trafilatura' >/dev/null 2>&1; then
    "$APP/venv/bin/python" -m pip install \
        --no-index --find-links="$OFFLINE/wheels" -r "$OFFLINE/requirements.txt"
else
    note "四个依赖已装好，跳过安装（要升级：先覆盖 wheels/ 再 --force-reinstall）"
fi
"$APP/venv/bin/python" -c 'import fastapi, uvicorn, trafilatura; print("    依赖 OK, trafilatura " + trafilatura.__version__)'

# ---------------------------------------------------------------------------
# 3. 前端 JS 校验 sha256 + vendor.txt（§14.7.3）
# ---------------------------------------------------------------------------
say "[3/10] 校验 vendored 前端库"
if [ -f "$APP/static/vendor.txt" ]; then
    # vendor.txt 的格式：本地文件名 | 来源 URL | 版本 | sha256（# 开头是注释）
    ENTRIES=$(awk -F'[ |]+' '!/^#/ && NF>=4 {print $1"|"$4}' "$APP/static/vendor.txt")
    for entry in $ENTRIES; do
        f="${entry%%|*}"; want="${entry##*|}"
        case "$f" in *.js) ;; *) continue ;; esac
        if [ ! -f "$APP/static/$f" ]; then
            die "static/$f 不存在（页面会白屏——没有 CDN 兜底）"
        fi
        got=$(sha256sum "$APP/static/$f" | cut -d' ' -f1)
        [ "$got" = "$want" ] || die "static/$f 的 sha256 对不上：$got != $want"
        note "$f sha256 OK"
    done
else
    note "⚠️ 没有 static/vendor.txt —— 无法复核第三方库来源"
fi
# 页面骨架里不能有任何 CDN 外链（§14.7.5 最后一条）。
#
# ⚠️ 匹配要**只认双引号紧跟在 src=/href= 后面**的 http(s)://：
#    index.html 里 favicon 是个 data: URI，内含 xmlns='http://www.w3.org/2000/svg'，
#    单引号 + data: 前缀——不是外链。用宽泛的 'https?://' 会把它误判成外链。
if grep -oE '(src|href)="https?://[^"]*"' "$APP/static/index.html" | grep -q .; then
    grep -oE '(src|href)="https?://[^"]*"' "$APP/static/index.html" >&2
    die "index.html 的骨架里有外链——离线部署不成立（外链只允许出现在渲染出来的正文里）"
fi
note "index.html 无 CDN 外链 OK"

# ---------------------------------------------------------------------------
# 4. systemd unit
# ---------------------------------------------------------------------------
say "[4/10] 装 systemd unit"
# 端口从 config.ini 注入 → 改端口只改 config.ini 一处（决策 11）
sed -e "s@--port 8000@--port $CFG_PORT@" "$SRC/idea.service" > /etc/systemd/system/idea.service
systemctl daemon-reload
systemctl enable idea >/dev/null 2>&1
note "已 enable（Restart=always, MemoryMax=400M）"

# ---------------------------------------------------------------------------
# 5. nginx 配置
# ---------------------------------------------------------------------------
say "[5/10] 装 nginx 配置"
CERT="/etc/letsencrypt/live/$CFG_DOMAIN/fullchain.pem"
NGX=/etc/nginx/conf.d/idea.conf
mkdir -p "$OFFLINE"
[ -f "$APP/offline/idea.conf.bak" ] || [ ! -f "$NGX" ] || \
    cp "$NGX" "$OFFLINE/idea.conf.bak.$(date +%Y%m%d-%H%M%S)" 2>/dev/null || true

if [ -f "$CERT" ] || [ "$USE_CERTBOT" -eq 0 ]; then
    # 证书已有（或明确不签）→ 装正式配置（80 跳转 + 443 TLS）
    sed -e "s@$DOMAIN_PLACEHOLDER@$CFG_DOMAIN@g" \
        -e "s@127.0.0.1:8000@127.0.0.1:$CFG_PORT@" \
        "$SRC/idea.conf" > "$NGX"
    note "正式配置（含 TLS）已写入 $NGX"
else
    # 证书还没有：正式配置里 ssl_certificate 指向不存在的文件，nginx -t 会直接失败。
    # 所以先装一份只监听 80 的**引导配置**（鉴权照旧，功能可用），
    # 让 certbot 能做 HTTP-01 验证。签完证书第 6 步末尾会再装回正式配置。
    cat > "$NGX" <<EOF
# 引导配置（证书还没签，先让 HTTP-01 验证能过 + 网站能用）
limit_req_zone  \$binary_remote_addr zone=api:5m    rate=10r/s;
limit_conn_zone \$binary_remote_addr zone=perip:5m;

server {
    listen 80;
    server_name $CFG_DOMAIN;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }

    # ⚠️ auth_basic 只在 server 层写一次（它会继承；add_header 不会）
    auth_basic           "idea";
    auth_basic_user_file /etc/nginx/.htpasswd;

    client_max_body_size 2m;
    limit_conn perip 10;
    server_tokens off;

    location / {
        root  $APP/static;
        index index.html;
        add_header Cache-Control            "no-store"  always;
        add_header X-Content-Type-Options   nosniff     always;
        add_header X-Frame-Options          DENY        always;
        add_header Referrer-Policy          no-referrer always;
    }
    # 上传：放宽 body 上限（与 upload_max_total_bytes=40MiB 对齐）
    location = /api/uploads {
        client_max_body_size 42m;
        limit_req zone=api burst=30 nodelay;
        proxy_pass         http://127.0.0.1:$CFG_PORT;
        proxy_set_header   Host              \$host;
        proxy_set_header   X-Real-IP         \$remote_addr;
        proxy_set_header   X-Forwarded-Proto \$scheme;
        proxy_set_header   Authorization     \$http_authorization;
        proxy_read_timeout 60s;
        add_header X-Content-Type-Options   nosniff     always;
        add_header X-Frame-Options          DENY        always;
        add_header Referrer-Policy          no-referrer always;
    }
    # 原文件预览：同源 iframe 允许（否则 PDF/图片白屏）
    location ~ ^/api/items/[^/]+/file$ {
        limit_req zone=api burst=30 nodelay;
        proxy_pass         http://127.0.0.1:$CFG_PORT;
        proxy_set_header   Host              \$host;
        proxy_set_header   X-Real-IP         \$remote_addr;
        proxy_set_header   X-Forwarded-Proto \$scheme;
        proxy_set_header   Authorization     \$http_authorization;
        proxy_read_timeout 30s;
        add_header X-Content-Type-Options   nosniff     always;
        add_header X-Frame-Options          SAMEORIGIN  always;
        add_header Referrer-Policy          no-referrer always;
    }
    location /api/ {
        limit_req zone=api burst=30 nodelay;
        proxy_pass         http://127.0.0.1:$CFG_PORT;
        proxy_set_header   Host              \$host;
        proxy_set_header   X-Real-IP         \$remote_addr;
        proxy_set_header   X-Forwarded-Proto \$scheme;
        proxy_set_header   Authorization     \$http_authorization;
        proxy_read_timeout 30s;
        add_header X-Content-Type-Options   nosniff     always;
        add_header X-Frame-Options          DENY        always;
        add_header Referrer-Policy          no-referrer always;
    }
}
EOF
    note "⚠️ 还没有 $CFG_DOMAIN 的证书，先装只监听 80 的引导配置"
fi
nginx -t
systemctl reload nginx 2>/dev/null || systemctl restart nginx

# ---------------------------------------------------------------------------
# 6. certbot 签发 + 自动续期（§12.4）—— 必须排在 ufw 之前（坑 3）
# ---------------------------------------------------------------------------
say "[6/10] TLS 证书"
if [ "$USE_CERTBOT" -eq 0 ]; then
    note "跳过（--no-certbot）。正式对外服务前必须签：certbot --nginx -d $CFG_DOMAIN"
elif command -v certbot >/dev/null 2>&1 && [ -f "$CERT" ]; then
    note "证书已存在，不重复签发（certbot 会问要不要续期，幂等要靠 [ -f ] 判断）"
elif ! command -v certbot >/dev/null 2>&1; then
    note "⚠️ 没装 certbot：apt install -y certbot python3-certbot-nginx，然后手工跑"
    note "   certbot --nginx -d $CFG_DOMAIN --agree-tos -m 你的@mail.com --non-interactive"
else
    note "HTTP-01 验证要公网访问 80 端口——确认 DNS 已指向本机：dig $CFG_DOMAIN"
    EMAIL="${CERTBOT_EMAIL:-root@$CFG_DOMAIN}"
    certbot --nginx -d "$CFG_DOMAIN" --agree-tos -m "$EMAIL" --non-interactive \
        || die "签发失败：先确认 ufw 放行 80、DNS 指向本机（§12.4 排查）"
    # 签完了 → 换回正式配置（自带完整 ssl_* 与 HSTS 之外的安全头）
    sed -e "s@$DOMAIN_PLACEHOLDER@$CFG_DOMAIN@g" \
        -e "s@127.0.0.1:8000@127.0.0.1:$CFG_PORT@" \
        "$SRC/idea.conf" > "$NGX"
    nginx -t && systemctl reload nginx
    note "证书已签发，正式配置已换回"
fi
# 续期是 apt 包自带的 certbot.timer 在跑（每天两次，到期前 30 天续）。
# /etc/cron.d/certbot 在 systemd 系统上是空操作，别去动它。
if command -v certbot >/dev/null 2>&1; then
    systemctl list-timers certbot.timer >/dev/null 2>&1 \
        && note "certbot.timer 在跑（每天两次，到期前 30 天自动续）" \
        || note "⚠️ 看不到 certbot.timer，自己确认一下续期"
    # certbot 的 nginx 插件一般会自动加 deploy-hook；没加就补一条，免得续期后 nginx 还拿旧证书
    for RENEW in "/etc/letsencrypt/renewal/$CFG_DOMAIN.conf" "/etc/letsencrypt/renewal/$CFG_DOMAIN.ini"; do
        [ -f "$RENEW" ] || continue
        grep -q '^renew_hook' "$RENEW" \
            || sed -i "s@^\[renewal\]@[renewal]\nrenew_hook = systemctl reload nginx@" "$RENEW"
        note "renew_hook 已确认（$RENEW）"
    done
fi

# ---------------------------------------------------------------------------
# 8. 定时任务：maintain.py（§14.6）
# ---------------------------------------------------------------------------
say "[8/10] 装 cron（maintain.py，每天 04:00）"
# ⚠️ 路径必须是 app/maintain.py（tar 把 app/ 拷到 $APP/app）。
# 幂等检查必须与期望行**完全一致**；旧版本只 grep 'maintain.py'，会把
# $APP/maintain.py 这种错误路径也当成已存在而永远跳过。
CRON_LINE="0 4 * * * $APP/venv/bin/python $APP/app/maintain.py"
CURRENT_CRON="$(crontab -u idea -l 2>/dev/null || true)"
HAS_EXACT=0
printf '%s\n' "$CURRENT_CRON" | grep -qxF "$CRON_LINE" && HAS_EXACT=1 || true
BAD_MAINTAIN="$(printf '%s\n' "$CURRENT_CRON" | grep 'maintain\.py' | grep -vxF "$CRON_LINE" || true)"
if [ "$HAS_EXACT" -eq 1 ] && [ -z "$BAD_MAINTAIN" ]; then
    note "idea 用户的 crontab 已有正确行，跳过"
else
    mkdir -p "$OFFLINE"
    if [ -n "$CURRENT_CRON" ]; then
        CRON_BAK="$OFFLINE/crontab-idea.bak-$(date +%Y%m%d-%H%M%S)"
        printf '%s\n' "$CURRENT_CRON" > "$CRON_BAK"
        chmod 600 "$CRON_BAK"
        note "旧 idea crontab 已备份：$CRON_BAK"
    fi
    # 删除所有旧的 maintain.py 行（包括错误路径），再写入唯一正确行。
    CRON_KEEP="$(printf '%s\n' "$CURRENT_CRON" | grep -v 'maintain\.py' || true)"
    {
        if [ -n "$CRON_KEEP" ]; then
            printf '%s\n' "$CRON_KEEP"
        fi
        printf '%s\n' "$CRON_LINE"
    } | crontab -u idea -
    note "已修正 crontab：$CRON_LINE"
fi
note "maintain.py 做五件事：环形上限 200 / failed 上限 50 / 磁盘水位 / gone 轮转 / 证书剩余天数告警"
note "删除只由**数量**触发，不看文件年龄（决策 12）"

# ---------------------------------------------------------------------------
# 9. 系统加固（默认不跑，加 --harden 才跑）
# ---------------------------------------------------------------------------
if [ "$HARDEN" -eq 1 ]; then
    say "[9/10] 系统加固：swap / 时区 / ufw"
    # 2G 内存必做（§14.5）。[ -f ] 判断保证幂等——重复跑会报 swapfile already exists
    if [ ! -f /swapfile ]; then
        fallocate -l 2G /swapfile && chmod 600 /swapfile \
            && mkswap /swapfile && swapon /swapfile \
            && echo '/swapfile none swap sw 0 0' >> /etc/fstab
        note "已建 2G swap"
    else
        note "/swapfile 已存在，跳过"
    fi

    command -v timedatectl >/dev/null 2>&1 && timedatectl set-timezone Asia/Shanghai
    note "时区已设 Asia/Shanghai（id 前缀的时间戳靠它）"

    # ⚠️ 顺序：上面第 6 步已经签完证书，现在才允许收紧防火墙（坑 3）
    if command -v ufw >/dev/null 2>&1; then
        ufw default deny incoming
        ufw allow 80/tcp
        ufw allow 443/tcp
        # ⚠️ 还没改 SSH 端口时，先放行默认端口 22——漏了这条，重启后连不上服务器
        ufw allow 22/tcp
        ufw --force enable
        note "ufw 已放行 22 / 80 / 443"
    else
        note "⚠️ 没有 ufw，自己确认端口策略"
    fi

    cat <<'MANUAL'
    ---- 以下三项**故意不自动化**（决策 7 / 决策 14）----
    它们有一个共同点：做错了就没有第二次机会。
    ufw 漏一条最多是网站打不开，重启就恢复；改错 SSH 端口是**当场失联**，只能重装。
      1. 改 SSH 端口 —— 必须手工，且先同时保留旧端口，确认新端口能连上再关旧的
      2. 禁用 root 登录 —— 如果你平时用 root 登录，会把自己锁在外面
      3. SSH 禁密码登录 —— 先试一次 ssh -i ~/.ssh/id_ed25519 user@host 确认密钥能用
    决策 14：本阶段这三项完全不管，也不排后续计划。后果说清楚：SSH 保持 22 端口、
    保持密码登录，这是这台机器上唯一的已知弱点（TLS 保护了网页和 API，SSH 是另一套）。
    哪天你开始担心，捡起来做就行。
MANUAL
else
    say "[9/10] 跳过系统加固（加 --harden 才跑）"
    note "先确认网站能起来，再单独跑 ./deploy.sh --harden——装依赖失败时防火墙还没被动过"
fi

# ---------------------------------------------------------------------------
# 10. 启动 + 自检
# ---------------------------------------------------------------------------
say "[10/10] 启动并自检"
systemctl restart idea
sleep 2
systemctl --no-pager --lines=0 status idea 2>/dev/null | head -4 || true

note "本机 API：$(curl -fsS "http://127.0.0.1:$CFG_PORT/api/health" || echo '!! 不通')"
if [ -f "$CERT" ]; then
    note "HTTPS（带 Basic Auth）：$(curl -fsS -u "$CFG_USER:$CFG_PASS" "https://$CFG_DOMAIN/api/health" || echo '!! 不通')"
fi
note "静态页无鉴权头时应 401：$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$CFG_PORT/" 2>/dev/null || true)（走 nginx 才有 401）"

# nginx 读不读得到 static/ 只能从外部验证：API 通不代表静态资源通
# （曾经出现 health=ok 但 / 与 /app.js 全是 403）。
if [ -f "$CERT" ]; then
    STATIC_CODE=$(curl -s -o /dev/null -w '%{http_code}' -u "$CFG_USER:$CFG_PASS" "https://$CFG_DOMAIN/" || true)
    note "静态页（HTTPS + 鉴权）：HTTP $STATIC_CODE"
    [ "$STATIC_CODE" = "200" ] || die "静态页不是 200（多半是 nginx 读不到 $APP/static：查 /var/log/nginx/error.log 的 Permission denied）"
fi

if curl -fsS "http://127.0.0.1:$CFG_PORT/api/health" >/dev/null; then
    echo
    echo "部署完成。"
    echo "  网页    https://$CFG_DOMAIN/   （$CFG_USER / config.ini 里的密码）"
    echo "  健康    https://$CFG_DOMAIN/api/health"
    echo "  日志    journalctl -u idea -f        /    $APP/logs/"
    echo "  数据    $APP/data/{queue,done,failed,gone}"
    echo "  本地同步  见 ref-data/pull/idea-pull.py（§10）"
    [ "$HARDEN" -eq 0 ] && echo "  还没加固：确认网站正常后跑  sudo ./deploy.sh --harden"
else
    die "自检失败：journalctl -u idea -n 50 看原因（多半是 config.ini 路径或依赖没装）"
fi

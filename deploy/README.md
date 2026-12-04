# deploy/ —— 离线部署（方案 §14.4 / §14.7）

这一目录是「把采集站搬到服务器上」的全套东西。**核心目标：装好之后，服务器再也不需要访问 PyPI / CDN。**

> **"离线"指的是「不依赖公共包仓库 / CDN」，不是「服务器断网也能工作」。**
> 服务器必须能出网去抓豆包 / DeepSeek / 元宝 / WorkBuddy 的分享页——那是业务本质决定的。
> 真正要摆脱的是"被外部仓库的可用性绑架"：PyPI 挂了、jsdelivr 被墙、某个包被撤版，都不会让你的网站挂掉。

## 文件

| 文件 | 干什么 | 装到哪 |
|---|---|---|
| `deploy.sh` | 一键部署（10 步） | bundle 根目录，跑 `sudo ./deploy.sh` |
| `set-auth.sh` | 查看/修改 Basic Auth 账号（同步 config.ini + .htpasswd） | `/srv/idea/set-auth.sh`（`root:idea`，750） |
| `idea.service` | systemd unit | `/etc/systemd/system/idea.service` |
| `idea.conf` | nginx 配置 | `/etc/nginx/conf.d/idea.conf` |
| `package-wheels.ps1` | 在**你的电脑**上打包 Linux wheel | 产出 `wheels/` |
| `package-bundle.ps1` | 组装 bundle 目录 | 产出 `../bundle/` |

## 完整流程

### 第 1 步：查服务器上的 Python 版本

**决策 13：Python 版本不预设。** 先在服务器上看：

```bash
ssh user@server 'python3 -V'      # 例：Python 3.10.12
```

拿到 `3.10` 这个数，下一步要用。忘了这步 → wheel 的 cp 版本和服务器对不上 → 装不上。

### 第 2 步：打包 wheel（在你的电脑上）

```powershell
cd deploy
.\package-wheels.ps1 -PyVer 3.10
```

产出 `deploy/wheels/`。脚本会自己体检并报：

```
  wheel 总数      : 35   （3.10 实测 35）
  总体积          : 18.48 MB
  sdist 数        : 0    （必须是 0）
  Windows wheel 数 : 0    （必须是 0）
  含 pip 的 wheel  : 1    （必须 ≥1）
  cp 版本不匹配数 : 0    （必须 0）
```

**任意一条不通过，服务器上 `pip install --no-index` 就会当场失败。** 这四条硬规矩的由来见 `package-wheels.ps1` 的文件头。

### 第 3 步：组装 bundle

```powershell
.\package-bundle.ps1
```

产出 `bundle/`：

```
bundle/
├── deploy.sh            # 一键部署
├── requirements.txt     # 4 个直接依赖
├── config.ini           # 唯一配置（决策 11）——⚠️ 里面有明文密码
├── idea.service         # systemd unit
├── idea.conf            # nginx 配置
├── wheels/              # 35 个 Linux wheel
├── app/                 # 后端代码
└── static/              # 前端页面 + vendored JS
```

> ⚠️ **bundle 里有明文密码**（`config.ini` 的 `[auth]`）。别打进 git，别放公开的云盘目录，拷完记得清掉 `/tmp` 里的副本。

### 第 4 步：拷到服务器并部署

```bash
scp -r bundle user@server:/tmp/idea-bundle
ssh user@server
cd /tmp/idea-bundle
sudo ./deploy.sh              # 只做「安装」（第 1~8、10 步），可重复跑
```

`deploy.sh` 跑完会自检：

```
==> [10/10] 启动并自检
    本机 API：{"status":"ok",...}
    HTTPS（带 Basic Auth）：{"status":"ok",...}
部署完成。
```

### 第 5 步：确认没问题之后，再加固

```bash
sudo ./deploy.sh --harden
```

**加固段默认不跑**——这是有意的（§14.4.1 坑 1）。先跑一次纯安装，确认网站能起来；如果装依赖就失败了，**你的防火墙还没被动过**。加固有可能把自己关在门外，所以放在最后、单独跑。

加固段做三件事：2G swap、时区 `Asia/Shanghai`、ufw 放行 22/80/443。

## `deploy.sh` 的 10 步

| # | 做什么 | 幂等吗 |
|---|---|---|
| 1 | 建 `idea` 用户 + 目录骨架 + 权限 + 写 `config.ini`（600） | ✅ |
| 2 | 离线装依赖（`--no-index`） | ✅（已装好就跳过） |
| 3 | 校验 vendored JS 的 sha256 + 检查页面无 CDN 外链 | ✅ |
| 4 | 装 systemd unit + `enable` | ✅ |
| 5 | 装 nginx 配置 + `nginx -t` + reload | ✅ |
| 6 | certbot 签发 + 自动续期 | ⚠️ 已有证书就跳过 |
| 7 | 从 `config.ini` 生成 `.htpasswd` | ⚠️ 已有就跳过（`--reset-auth` 强制重生成） |
| 8 | 装 cron（`app/maintain.py`，每天 04:00） | ✅（必须与期望行完全一致） |
| 9 | **系统加固**：ufw / swap / 时区 | 🔒 **要 `--harden` 才跑** |
| 10 | `systemctl restart idea` + `curl /api/health` 自检 | ✅ |

**"幂等"的意思是：重复跑安全。** 整套脚本只做加法，不删任何东西（除了 §11 描述的正常维护）。

第 8 步的 cron 行必须与部署脚本里的 `CRON_LINE` **完全一致**：

```cron
0 4 * * * /srv/idea/venv/bin/python /srv/idea/app/maintain.py
```

注意是 `app/maintain.py`。`maintain.py` 用 `__file__` 定位 `config.ini`，不依赖当前目录，所以不需要 `cd`。
旧版部署脚本只 `grep maintain.py`，会把 `/srv/idea/maintain.py` 这种错误路径当成已存在而永远跳过；
现在会备份旧 crontab、删除所有 `maintain.py` 行，再写入唯一正确行。历史错误路径会在下次
`sudo ./deploy.sh` 时被自动修正。

## 三个必须知道的顺序

### certbot 必须在 ufw 之前

签证书靠 **HTTP-01 验证**——必须从公网访问 80 端口。如果先把 443 打开、80 关了，证书签不出来。

脚本里的顺序是：**第 6 步签证书 → 第 9 步才收紧 ufw**。

### 证书还没签时，nginx 用「引导配置」

正式配置里有 `ssl_certificate` 指向 `/etc/letsencrypt/live/<域名>/fullchain.pem`。证书不存在时 `nginx -t` 会直接失败，脚本会卡在第 5 步。

所以脚本会先装一份**只监听 80 的引导配置**（鉴权照旧、功能照旧），让 certbot 能做验证；签完证书立刻换回正式配置。

### `cp -r` 那个坑

```bash
cp -r "$SRC/wheels" "$OFFLINE/"      # ❌ 变成 wheels/wheels/
cp -r "$SRC/wheels/." "$OFFLINE/wheels/"   # ✅ 带 /. 
```

`deploy.sh` 用的是带 `/.` 的写法。

## 故意**不**自动化的三件事

**决策 7**：自动化"会留疤"的操作可以，自动化"会致命"的不能。
**决策 14**：这三项本阶段完全不管，也不排后续计划。

| 操作 | 为什么手工 |
|---|---|
| 改 SSH 端口 | **唯一可能让你永久失去访问权**的操作。改端口必须同时保留旧端口，确认新端口能连上再关旧的 |
| 禁用 root 登录 | 如果你平时用 root 登录，会把自己锁在外面 |
| SSH 禁密码登录 | 必须先确认密钥登录真的能用（`ssh -i ~/.ssh/id_ed25519 user@host` 试一次） |

**后果说清楚**：SSH 端口保持默认 22、密码登录保持开启——**这是这台机器上唯一的已知弱点**。TLS 保护了网页和 API，但 SSH 走的是另一套。哪天你开始担心，把这三项捡起来做就行（做之前务必先确认新端口能连上）。

另外：**任何删东西的步骤都不进脚本**。部署脚本应该只做加法。

## 改了密码怎么办

用 `set-auth.sh`，它会同时改 `config.ini` 的 `[auth]` 和 `/etc/nginx/.htpasswd`，不会出现两处不一致：

```bash
sudo /srv/idea/set-auth.sh            # 交互菜单：1 查看 2 修改 3 退出
sudo /srv/idea/set-auth.sh show       # 打印当前 username / password（终端可能被记录）
sudo /srv/idea/set-auth.sh set        # 直接修改
sudo /srv/idea/set-auth.sh --help
```

修改流程：

1. 备份 `config.ini` 和 `.htpasswd`（`*.bak-<时间戳>`，600），并记录 `.htpasswd` 原始 mode/uid/gid。
2. 只替换 `[auth]` 的 `username` / `password` 两行，保留注释和其它段。
3. 重建单用户 `.htpasswd`（密码从 stdin 进入，不出现在 `ps`），统一设为 `640 root:www-data`。
4. 用 `runuser -u www-data -- test -r /etc/nginx/.htpasswd` 预检 worker 可读性；失败立即回滚。
5. `nginx -t` → `reload nginx` → `restart idea`。
6. 本机健康检查**带重试**（默认 40 次 × 0.5 秒，约 20 秒），等 uvicorn 真正监听。
7. 用新凭据访问 `https://idea.flexpal.com.cn/api/health`，同样**带重试**；只有本机 200、worker 可读、HTTPS 200 三者都通过才算成功。

任一步失败都会回滚两个文件，`.htpasswd` 恢复为**修改前的原始权限和属主**（不再硬编码 600），并在生产环境重新 reload/restart、再次确认健康。
本地测试可设 `AUTH_CONFIG_FILE` / `AUTH_HTPASSWD_FILE` / `AUTH_SKIP_SERVICES=1`；
要单独测健康检查重试，用 `AUTH_TEST_HEALTH=1` + `AUTH_HEALTH_URL=...`；
测 www-data 可读性预检用 `AUTH_TEST_PERMS=1`（可 mock `runuser`）；
测 HTTPS 重试用 `AUTH_TEST_HTTPS=1` + `AUTH_SITE_URL=...`。

手工兜底（不推荐，容易只改一边）：

```bash
sudo htpasswd /etc/nginx/.htpasswd yourname
sudo systemctl reload nginx
```

**改密码就能踢掉所有人**——这是纯 Basic Auth 唯一的吊销手段。

## 日常运维

```bash
systemctl restart idea              # 改完 config.ini 之后
journalctl -u idea -f               # 看日志
journalctl -u idea -n 50            # 看最近的报错
/srv/idea/venv/bin/python /srv/idea/app/maintain.py   # 手动跑一次维护
curl -s localhost:8000/api/health   # 健康检查（带 tls_days_left）
```

## 换机器

**目录即数据结构**——迁移就是拷目录：

```bash
rsync -a /srv/idea/data/done/ newserver:/srv/idea/data/done/
```

新服务器不用装解析依赖、不用调 API，**ID 和 `.pulled` 标记原样保留**。

## 离线部署检查清单

`deploy.sh` 跑完之前，这几条要成立（脚本大部分会自己验）：

```
□ 查过服务器 Python 版本，wheel 的 cp 版本和它一致
□ wheels/ 里全是 manylinux / 对应 cp3xx / py3-none-any，零个 win_amd64，零个 sdist
□ wheels/ 里含 pip-*.whl（引导 venv 靠它）
□ bundle 根目录有 requirements.txt（安装时用 -r 指定它）
□ bundle 根目录有 config.ini，【auth】段填好了用户名密码
□ python3 -m venv --without-pip 能成功
□ PYTHONPATH=/tmp/pipkit ... pip install --no-index --ignore-installed pip 成功
□ 之后的 venv/bin/python -m pip --version 不带 PYTHONPATH 也能跑
□ pip install --no-index -r requirements.txt 成功，无一条 "Downloading"
□ python -c "import fastapi, uvicorn, trafilatura" 通过
□ static/marked.min.js 与 purify.min.js 存在，sha256 对得上
□ static/vendor.txt 记录了来源和哈希
□ index.html 骨架里没有 http:// 或 https:// 的外链
□ /srv/idea/app/config.ini 权限 600，属主 idea:idea
□ /etc/nginx/.htpasswd 已由 config.ini 生成，nginx -t 通过
```

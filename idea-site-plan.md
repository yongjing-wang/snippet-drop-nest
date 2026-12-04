# 个人 Idea 采集站 · 方案设计

> 域名：`idea.flexpal.com.cn`
> 服务器：2 核 / 2G 内存 / 40G 硬盘 / Ubuntu 22.04 / 200M 带宽
> 协议：**HTTPS**（certbot 自动续期）　使用者：单人
> 数据量：每天最多 2 条
> 部署：**离线优先**——依赖与前端库全部本地化，装好后服务器不需要访问 PyPI / npm / CDN（§14.7）

采集能力已用真实分享链接实测（见 §6.5），本文档中的每个技术断言都标了依据。

---

## 0. 一句话概括

粘贴链接 → 服务器按站取数（**4 个 AI 适配器 + trafilatura 通用引擎**）转成 md → **自动打标**（标签尽量打、**允许为空**）→ 左侧列表在线浏览（**标题、标签都可手动改**）→ 本地脚本拉走 → 拉走的内容**留在服务器上**（可回看、可改标题和标签），**环形上限 200 条**自动顶掉最旧的。

服务器是**流动的管道**，不是仓库。它只在你"投进去"和"拉走"之间持有数据，**最多留 200 条**。

> **这个取舍说清楚**：不做"拉走即删"，改成"**拉走留着、满了自动顶掉最旧的**"。代价是服务器上多存一份副本（几百 KB 到十几 MB），换来的是**随时能回去看、能改标签**。

### 0.1 关于「不要自己写」的诚实说明

你希望直接嵌一个开源项目。我把候选项目实测筛了一遍，结论是：**完整应用层没有能用的，转换引擎层有非常契合的**。

| 项目 | 内存 | 为什么不选 |
|---|---|---|
| **trafilatura** | ~5 MB（库） | ✅ **选中**。直接支持 URL→markdown，内置正文提取 + 元数据（title/author/date/tags），官方明确"no database required"，被 HuggingFace、微软研究院、Internet Archive 使用 |

我理解你的真实意图是**不想自己写网页解析**——普通网页这一半 trafilatura 100% 覆盖。

但**实测推翻了这个结论对 AI 分享站的部分**：trafilatura 对豆包 / DeepSeek / 元宝 / WorkBuddy 的分享页**全部返回 0 字符**（§6.5）。所以 §6.6 设计了「按站适配器」：这 4 个站各写 20~40 行取数逻辑，合计约 200 行。这不是"自己写解析器"——不解析 DOM、不猜正文块，只是**读各家公开的 JSON 结构**。

需要自己写的仍然只是薄壳：提交页、列表页、一个后台线程、一个同步脚本。

**如果硬套一个完整应用**，为了"取走即删 + 不要数据库 + 2G 内存"这三条，改动的代码量会超过从零写薄壳，且会被它的技术选型（PostgreSQL / 无头 Chrome）绑死。这是我把结论摆出来让你判断，而不是替你决定：**想省事就选 trafilatura 薄壳（本方案），想要现成 UI 就得接受 4GB 内存 + PostgreSQL**。

---

## 1. 生命周期

整条链路只有五个状态，全部靠**文件在哪个目录**来表达，没有任何数据库：

```
① 提交
   你粘贴链接
        ↓  写入 queue/<id>.url
② 待抓取  【queue/】
   后台线程 3 秒轮询一次
        ↓  适配器优先，失败降级 trafilatura（§6.4）
③ 已完成  【done/】
   md + front-matter 就在这一步生成
   自动打标器同时跑一遍，tags 不是空的（§5.4）
   左侧列表可见、可浏览、可改标签
        ↓  你的同步脚本跑完，写 .pulled 标记
④ 已拉走  【done/ + .pulled】
   正文留在服务器上，列表照常显示，标灰"已拉走"
   可以回看、可以改标签（改完同步脚本会自动把新标签带回来，§10.2）
        ↓  环形上限 200 条触发 → 删最旧的已拉走条目
⑤ 已删除  【gone/ 只留一行索引】
   正文消失，列表条目一起消失
```

**没有"确认清理"步骤**（决策 2）。服务器是**流动的管道**：拉走的内容会留一阵子（够你回看、够改标签），但不会无限堆积——环形上限 200 条自动顶掉最旧的。

> **删除只由数量触发，不按时间**（决策 12）：没有"未拉走放满 30 天就自动删"这条规则。**未拉走的条目不会被时间清掉**——它会一直留着，直到数量上限把它顶掉、或者你在网页上点【删除】、或者磁盘水位 > 85% 的兜底触发。完整清单见 §11.1。（手动删除先进**回收站**，回收站里的条目 30 天后才自动彻底删——那已经是你主动删过的内容，不碰未拉走的条目。）

### 1.1 为什么用目录而不是数据库

| 需求 | 数据库做法 | 目录做法 |
|---|---|---|
| 找待抓取任务 | `SELECT * FROM jobs WHERE status='pending'` | `os.listdir('queue/')` |
| 找已完成 | `WHERE status='done'` | `os.listdir('done/')` |
| 标记已拉取 | `UPDATE docs SET pulled=1` | `touch done/<id>.pulled` |
| 删除 | `DELETE` + 删文件 | `rm` 文件 |
| 崩溃恢复 | 可能写入一半 | 文件系统原子改名，天然一致 |

**单人每天 2 条，`os.listdir()` 的开销完全无所谓**（几百个文件是微秒级）。换来的是：零迁移、零备份脚本、可以直接 `ls`、`cat` 查看和修，出问题用 `mv` 手工救。

状态转移**全部用原子改名**（`os.rename`，同一文件系统内是原子操作），所以永远不会出现"文件写了一半、状态不一致"。

### 1.2 front-matter 承载元数据

不用数据库的代价是：**查询靠文件名，元数据靠 md 自己**。所以 front-matter 必须自足：

```yaml
---
id: "20261201-143022-a3f9"
title: "关于 XXX 的想法"
source: "https://www.doubao.com/thread/xxxx"
domain: "doubao.com"
created: "2026-12-01T14:30:22+08:00"
tags: ["AI", "设计"]
tags_manual: false
engine: "fetch:doubao"
words: 1830
sha256: "9f2c1e..."            # 正文（front-matter 之后）的哈希
---
```

需要列表页时，**只读 `done/*.md` 的 front-matter 区**，不读正文。这就是"不要数据库"成立的技术前提。

> **列表快的原因不是"少读字段"，是"不打开文件"。** 真正的免费午餐是**文件名本身就是索引**（`YYYYMMDD-HHMMSS-<hex>` 直接给出 id / created / 排序键），一次目录遍历就能拿到列表要的大部分信息，**一个文件都不用打开**。
>
> 本地实测（1000 个文件，Windows/NTFS，取 5 次最快值，见 §18.7）：
>
> | 做法 | 耗时 |
> |---|---|
> | `sorted(os.listdir())` | **1.2 ms** |
> | `open()` 但不读内容 | **185 ms** ← 瓶颈在这 |
> | `open()` + 读满 12 KB 正文 | 202 ms |
> | 同上，但正文 600 KB | **6467 ms**（前缀读法仍 178 ms） |
>
> 结论有两条，方向相反，都要记：
> 1. **正文小的时候（你的实际场景，单条 5~20 KB），"只读 front-matter"几乎不省时间**——省下的只是 202−185=17 ms。固定开销是"打开文件"这个动作本身，不是读多少字节。所以"不读正文所以很快"是**错的归因**。
> 2. **但一旦正文变大，差别就是数量级的**：600 KB/文件时整读 6.5 s vs 前缀读 0.18 s，省 88%。这条对**本地整理脚本**有用（`notes/` 里可能有几百 KB 的大文件），所以规则保留，只是理由换成"防将来变慢"而不是"现在很快"。
>
> **列表页现在到底需要读几个文件？一个都不用。** 见 §7.2 的"先切页再打开"实现。

> **解析规则**：**从第 1 行的 `---` 读到下一个单独成行的 `---`**，而不是「读前 15 行」——原因：标题里可能有换行、正文第一行可能正好是 `---`（markdown 分隔线 / setext 标题下划线），按行数截会解析错位。
>
> **读的方式：一次 `read(4096)` 读进来再找终止符，不要用 `readline()` 循环**（实测理由见 §7.2：固定开销在 `open()`，多读几字节不要钱）。**注意 CRLF**：`read()` 在文本模式下会自动统一成 `\n`，但要确保**文件本身是按 `\n` 写的**（§5.3 行尾规则已保证）；若用二进制模式读，判终止符时要 `.rstrip()` 掉 `\r`。
>
> **截断保护**：4096 字节内没找到闭合的 `---` → 重读 64 KB 再找一次 → 仍没有就判"格式异常"（不崩整个页面）。正常数据永远走不到这条分支。

---

## 2. 边界与目标

### 2.1 要做

| 能力 | 说明 |
|---|---|
| 链接提交 | 浏览器粘贴 URL，一键提交，支持多行 |
| **AI 站适配器** | 豆包 / DeepSeek / 元宝 / WorkBuddy 各写专用取数逻辑（§6.6），服务端直取正文 |
| 开源引擎兜底 | 普通文章 / 博客 / 文档站走 trafilatura，含元数据提取 |
| **在线浏览** | 左侧列表（标题 / 域名 / 时间 / 标签 / 字数），点击读正文，正文右上角有「原文」链接 |
| **标题编辑** | 左侧名字（title）**可手动改**（§9.3.2），写回 front-matter，不影响文件名 |
| **标签编辑** | **自动打标打底**（§5.4，**标签允许为空**），列表内直接改，写回 front-matter |
| 脚本拉取 | 本地 cron 拉取，**不用点击下载** |
| **离线部署** | 依赖打包成 wheel 离线安装，前端 JS 库落地本地文件（§14.7）。装好后服务器**不需要**能访问 PyPI / npm / CDN |
| **保留 + 标记** | 拉走后**保留**在服务器上（可回看、可改标签），环形上限 200 条自动顶掉最旧的 |
| 失败可见 | 失败任务在列表里标红，可重试、可删除 |

### 2.2 不做

- 不做数据库（SQLite / MySQL 全不引入）
- 不做多用户、不做登录体系
- 不做图片本地化（保留远程 URL）
- 不做全文检索（量太小，浏览器 `Ctrl+F` 够用）
- 不常驻无头浏览器
- 不做长期归档（GitHub 才是真源）
- 不做在线编辑器（只改标题和标签，不改正文）
- **不做书签回传 / HTML 回传**——4 个 AI 站的正文服务端都能直取，不需要浏览器配合（实测见 §6.5）
- **不做 PDF/图片等非 md 上传**——当前只接受 `.md` / `.markdown`，其余格式预留前端 iframe 分支与 `/api/items/<id>/file` 端点，见 §7.6

---

## 3. 已锁定参数

| 参数 | 值 | 影响 |
|---|---|---|
| 域名 | `idea.flexpal.com.cn` | Nginx `server_name` |
| 宽带 | **动态 IP** | IP 白名单已废弃，用 Basic Auth（§12.2） |
| 用户数 | 1 | 无 user 表 |
| 提交量 | ≤ 2 条/天 | 队列永不堆积，并发 1 足够 |
| 存储 | 40G，但**环形上限 200 条** | 稳态占用 < 20 MB（§11.2） |
| 协议 | **HTTPS** | certbot 自动续期；凭证不再明文（§12.3 对比后决定上 TLS） |
| 图片 | 保留远程 URL | 零磁盘增长 |
| 来源 | AI 分享链接 + 普通文章 | §6.6 适配器（豆包/DeepSeek/元宝/WorkBuddy）+ trafilatura 兜底 |
| 数据库 | **无** | 目录 + front-matter |
| **配置** | **一个文件**：`config.ini` | 所有可调项（用户名、密码、路径、上限值……）全在里面（§3.1） |
| **Python 版本** | **不预设**——本地是什么环境，服务器就装什么环境 | §14.7.1 |
| **SSH** | **本阶段不管**（不改端口、不禁密码、不禁 root） | §14.4.1 |
| **自动删除** | **只看数量，不看时间**——主闸门是**环形上限 200 条**，兜底是**磁盘水位 > 85%**；`failed/` 另有**上限 50 条** | 没有"超期 N 天"这条规则（§11.1、§11.7） |

### 3.1 唯一配置文件 `config.ini`（决策 11）

**所有可调的东西放在一个文件里**，你手改这个文件就行——不用改代码、不用改命令行参数、不用记"哪个参数在哪个地方"。

服务器上放 `/srv/idea/app/config.ini`；本地同步脚本用**同一个文件**（一份本地副本）。

```ini
# /srv/idea/app/config.ini
# 唯一配置文件。改完 systemctl restart idea 生效。
# 权限：chmod 600，属主 idea:idea（里面有密码）

[site]
domain = idea.flexpal.com.cn
base_url = https://idea.flexpal.com.cn

[auth]
username = yourname
password = 换成20位随机串

[server]
host = 127.0.0.1
port = 8000
workers = 1

[paths]
data_dir = /srv/idea/data
static_dir = /srv/idea/static
log_dir = /srv/idea/logs
tagwords = /srv/idea/app/tagwords.txt

[limits]
ring_limit = 200
failed_limit = 50
page_size = 200
max_urls = 20
disk_pause_pct = 70
disk_clean_pct = 85
gone_keep_months = 12

[worker]
poll_interval = 3
```

**怎么读**（约 5 行）：

```python
import configparser
cfg = configparser.ConfigParser()
cfg.read("/srv/idea/app/config.ini")
DATA      = cfg["paths"]["data_dir"]
RING_LIMIT = int(cfg["limits"]["ring_limit"])
```

**为什么用 INI 格式**：`configparser` 是**标准库，Python 3.x 全版本都有**，零新增依赖。TOML 的 `tomllib` 要 **Python 3.11+**——本方案**不预设服务器 Python 版本**（§14.7.1），所以不用 TOML。

> **INI 的一个坑：行尾注释默认不生效**。`configparser` 的 `inline_comment_prefixes` 默认是 `None`，所以 `ring_limit = 200   ; 环形上限` 会把值读成字符串 `"200   ; 环形上限"`，`int()` 直接崩。**注释必须整行写**（单独一行，以 `#` 或 `;` 开头），或者干脆别写。

**密码在两个地方被用到，但只有一个源头**：

| 谁要密码 | 从哪拿 | 说明 |
|---|---|---|
| nginx（校验请求） | `/etc/nginx/.htpasswd` | `deploy.sh` 读 `config.ini` 的 `[auth]`，用 `htpasswd -b` **生成**它。`.htpasswd` 是 nginx 要求的**哈希格式**，不是第二个配置源 |
| 本地同步脚本 | 本地 `config.ini` 副本 | 脚本读 `[auth]` 拼出 `curl -u user:pass`（§10.5） |

> **应用层不读密码**。鉴权全部由 nginx 的 `auth_basic` 完成（§12.2），FastAPI 里**没有一行**比对密码的代码。`config.ini` 的 `[auth]` 是给**部署脚本**和**本地脚本**用的。

**权限要求**：`chmod 600 config.ini` + 属主 `idea:idea`——同机其它服务读不到。

**这个文件不进 git**。本地那份放 `ref-data/pull/config.ini`，仓库 `.gitignore` 必须包含它（§10.3）。

**改完要不要重启**：要。路径、上限值这些**在进程启动时读一次**最省事——改完 `systemctl restart idea`（1 秒内）生效。

---

## 4. 目录即数据结构

全部状态放在一个目录树里，**没有任何数据库**：

```
/srv/idea/data/
├── queue/                          ← 待抓取
│   └── 20261201-143022-a3f9.url    ← 一个文件 = 一个 id = 一行 URL
├── done/                           ← 已完成，列表页读这里
│   ├── 20261201-143022-a3f9.md
│   ├── 20261201-143022-a3f9.pulled ← 脚本拉走后 touch（空文件）
│   └── 20261201-150011-b7c2.md
├── failed/                         ← 失败，列表页标红
│   └── 20261201-160033-c1d8.md     ← 存错误说明，不是正文
├── trash/                          ← 回收站：删除先挪到这里，30 天后自动彻底删
│   ├── 20261201-143022-a3f9.md     ← 正文原样保留
│   └── 20261201-143022-a3f9.json   ← sidecar：原目录 / 是否已拉走 / 删除时间
└── gone/                           ← 彻底删除，只留一行索引
    └── 2026-12.log                 ← 追加式日志，每行一条 JSON
```

**`done/` 里的条目不会自动消失**——拉走后只标记 `.pulled`，正文一直留着，直到**环形上限 200 条**触发时才删最旧的。

> **一个文件就是一条任务，不是一批**。一次提交 5 个链接 = **5 个 id = 5 个 `.url` 文件**（§7.1 的 `accepted` 数组里 5 个 id）。**每个文件里只有一行 URL**，没有别的内容。
>
> **为什么这么定**：文件里的东西越少越好解析——后台线程读一个文件就得到一个 URL，`splitlines()[0]` 完事（§8.1）。要是在一个文件里塞 5 行，后台线程得自己拆，拆错了就是两个任务串到一条 id 上。
>
> **顺带解决了"retry 怎么保住 created"**：提交时间**编码在 id 里**（`YYYYMMDD-HHMMSS`），不需要在 `.url` 里额外存一行时间。所以 retry 把 `failed/<id>.md` 搬回 `queue/<id>.url` 时，**光靠 id 就能还原 `created`**（§5.2）。

### 4.1 文件命名

`<YYYYMMDD>-<HHMMSS>-<4位随机hex>.md`

例：`20261201-143022-a3f9.md`

- 时间前缀保证 `ls` 自然有序，**这个排序就是列表的默认排序依据**——排序不需要读任何文件内容
- 随机后缀防同秒冲突
- **ID 就是文件名主干**，API 里直接用它，不需要额外映射

> **文件名承担了索引职责**：`id`、`created`、排序键三样东西都编码在文件名里。这是 §1.2 "目录即索引"的技术落点——`os.listdir()` 一次调用（实测 1000 文件 1.2 ms）就拿到列表页的骨架数据，**不需要打开任何文件**。`.pulled` 标记同理：`listdir('done/')` 里出现 `<id>.pulled` 就说明已拉取，也不用打开。
>
> 只有 `title` / `tags` / `words` / `domain` **不在文件名里**，必须打开文件读 front-matter。所以 §7.2 的原则是：**能不打开就不打开——先按文件名切出这一页的 200 条，再只对这 200 条读 front-matter。**

### 4.2 三个目录各自的职责

| 目录 | 内容 | 谁写 | 谁删 |
|---|---|---|---|
| `queue/` | 一个文件 = 一行 URL（一个 id 一条任务） | 提交接口 / retry 端点 | 后台线程（转成功后改名移走） |
| `done/` | 完整 md | 后台线程 | **环形上限触发时**删最旧的已拉走条目（§11.5） |
| `failed/` | 错误说明（同样是 `.md`） | 后台线程 | 你点【删除】或【重试】，或**数量上限**触发（§11.7） |
| `gone/` | 一行 JSON 日志 | 清理动作 | 每月轮转一次（§11.4） |

### 4.3 状态转移（全是原子改名）

```python
# 抓取成功（md 必须先写 tmp 再 os.replace，见下方"三个必须遵守的细节"）
os.rename(f'queue/{id}.url', f'done/{id}.tmp')    # 先占位，避免重复处理
write_atomic(f'done/{id}.md', md_content)         # open(tmp) → write → flush+fsync → os.replace
os.remove(f'done/{id}.tmp')

# 抓取失败（和成功路径对称：先 rename 到 .tmp 占位，再写最终内容）
os.rename(f'queue/{id}.url', f'failed/{id}.tmp')
write_atomic(f'failed/{id}.md', error_md)         # 错误说明（§8.3 的格式）
os.remove(f'failed/{id}.tmp')

# 脚本拉走后 —— 只标记，不删除
open(f'done/{id}.pulled', 'w').close()            # 空文件即标记
append_index(f'done/_index.tsv', id, sha256, now_iso())   # 追加到清单（§11.6，三列）

# 环形上限触发时：删最旧的已拉走条目
# ⚠️ 顺序：先写 gone 日志，再删文件（§11.5）
log_gone(f'gone/{YYYY-MM}.log', {id, title, source, goned_at})
os.remove(f'done/{id}.md')
os.remove(f'done/{id}.pulled')
```

> **`failed/` 里是 `.md` 不是 `.url`**——和 `done/` 一样是 markdown 文件（内容是错误说明，见 §8.3）。它有 front-matter，所以列表页能用同一套解析器读出来（§7.2）。
>
> **两个目录的差别只在内容，不在扩展名**：`done/<id>.md` 是正文，`failed/<id>.md` 是"为什么失败"。都用 `.md`，**列表页的解析逻辑只有一份**。
>
> **为什么失败路径也先 rename 到 `.tmp` 再写**：如果直接 `rename(queue/x.url → failed/x.md)`，那中间有一小段时间 `failed/<id>.md` 里装的是**裸 URL**而不是错误说明——列表页解析不到 front-matter，会显示"格式异常"。**先落到 `.tmp`**（`listdir` 不认它），再原子替换成真正的 `.md`，列表页从头到尾只看到合法内容。
>
> **为什么先 `rename` 再 `write_atomic`**：rename 是原子的，一步就把任务从 `queue/` 挪走，**不会被下一个轮询周期重复处理**。如果先写文件再 rename，中间崩溃会留下"文件已写好但还在 queue/"的重复任务。代价是 rename 和 write 之间有一个极短的窗口，文件里是旧的（空的或 URL 原文）——这个窗口内列表页可能显示为空，但**不会崩**（front-matter 缺失 → 显示"格式异常"）。
>
> **残留的 `.tmp` 文件**：占位文件 `done/<id>.tmp` 和 `write_atomic` 内部的临时文件（通常叫 `done/<id>.md.tmp`）都**不以 `.md` 结尾**，`listdir` 的 `.md` 过滤会跳过它们——**不会污染列表**。但会堆积。`maintain.py` 里加一行清理 `done/*.tmp` 和 `failed/*.tmp`（超过 1 天的才删，避免删掉正在写的）。

**关键点**：`.pulled` 是**空文件的存不存在**，不是内容。所以 `touch` 就行，检查用 `os.path.exists`。

**没有"确认清理"这一步**（决策 2）。拉走就是拉走，服务器上留着正文，随时能回看、能改标签。删除由**自动机制**触发，全部**按数量、不按时间**：**环形上限 200 条**（主闸门）、**`failed/` 上限 50 条**（§11.7）、**磁盘水位 > 85%**（紧急兜底）——完整清单见 §11.1。

> **不再有"未拉走超期 N 天"这条规则**（决策 12）：删除**只由数量上限控制**，不按时间删。理由见 §11.1 的说明。唯一按时间的是**回收站**：手动删过的条目在 `trash/` 里放 30 天自动彻底删——那只清理你已经删掉的内容，不影响未拉走的条目。

**三个必须遵守的细节**（都是评审时发现的坑）：

1. **写 md 一律 `tmp + os.replace`**。§7.4 改标签处已经这么写了，但 §4.3 抓取路径没写。直接 `write()` 到目标名，会在写到一半时被列表页读到，front-matter 解析失败、列表显示"格式异常"。
2. **失败路径也要先 rename 到 `.tmp`**，再写最终的 `failed/<id>.md`。直接 rename 成 `.md` 的话，中间有一小段时间文件里装的是裸 URL，列表页同样会显示"格式异常"。
3. **禁止用 `mtime` 判断文件是否被人工改过**。`os.replace` 会刷新 mtime，改标签、重新抓取都会动 mtime，靠它判断必然误判。**唯一可靠的是内容哈希**——这就是 §5.2 加 `sha256` 字段的首要原因（未来上传去重是附带收益）。

> 顺带说明：`reset_caches()` 之后 lxml 解析出的树不会被回收，靠的是函数作用域结束 + GC。所以「每次转换后调 `reset_caches()`」是**必要但不充分**的，`MemoryMax=400M` 的兜底重启不是装饰（详见 §6.3）。

### 4.4 gone/ 日志为什么还要留

正文被删了（环形上限，或磁盘兜底），但万一你过几天想不起"我上周扔过什么链接"，一行索引就是保险：

```json
{"id":"20261201-143022-a3f9","title":"关于XXX","source":"https://...","goned_at":"2026-12-02T09:00:00+08:00"}
```

每条约 150 字节，**一年 730 条也才 110 KB**。这不违背"减轻负担"——它是纯文本追加，读它需要主动去 `gone/` 翻，不在列表里显示。

**留着**（决策 8）。它和 `done/_index.tsv`（§11.6）记的是**不同的事**：`_index.tsv` 记"**拉走**"，`gone/` 记"**删除**"。一条被拉走但还在服务器上的条目，只在前者里。
如果你连这个都不想要，删掉这一行代码即可，其他逻辑不受影响。

---

## 5. md 文件格式

### 5.1 完整示例

```markdown
---
id: "20261201-143022-a3f9"
title: "关于产品冷启动的一些想法"
source: "https://www.doubao.com/thread/abc123"
domain: "doubao.com"
created: "2026-12-01T14:30:22+08:00"
tags: ["AI", "设计"]
tags_manual: false
engine: "fetch:doubao"
words: 1830
sha256: "9f2c1e8a4b7d3f60..."
---

# 关于产品冷启动的一些想法

正文……

## 相关链接

- 原始地址：https://www.doubao.com/thread/abc123
```

### 5.2 字段来源

| 字段 | 来源 | 兜底 |
|---|---|---|
| `id` | 生成时的时间戳 + 随机 | — |
| `title` | 适配器/引擎提取的标题（§5.2.3） | 首条用户提问 / 首句 → 域名 + 日期；**可手动改**（§9.3.2） |
| `source` | 你提交的 URL（规范化后） | 上传的 md 为空字符串 |
| `domain` | URL 解析 | 上传的 md 为空字符串 |
| `created` | 提交时间 | — |
| `tags` | **自动打标器**（§5.4）产出，关键词词典打分 | 关键词一个没命中时走**域名兜底**（§5.4.6）；仍打不出才写空数组 |
| `tags_manual` | 你手改标签时置 `true` | `false` |
| `engine` | 见下方值域 | — |
| `words` | 正文词数（**自己算**） | — |
| `sha256` | 正文（front-matter 之后**全部内容**）的 sha256 | — |
| `format` / `origin` / `filename` / `size` | 仅上传 md 写入：`md` / `upload` / 原文件名 / 原始字节数 | URL 条目不写；列表接口补默认 `md` / `url` / `""` / `0` |

> **`sha256` 覆盖哪一段？** front-matter 之后的**所有内容**——包括正文标题行、正文、以及末尾自动追加的「## 相关链接」小节。**不含 front-matter 本身**。
>
> 为什么不含 front-matter：front-matter 里存着 `sha256` 自己，也存着会被你随时改的 `tags`。如果把它算进去，改一次标签就会让哈希失效，去重和"是否人工改过"的判断全乱。
>
> **代码里就一句**：`sha = hashlib.sha256(body.encode("utf-8")).hexdigest()`，其中 `body` 是拼好 front-matter 之前的那段完整正文。

#### 5.2.1 `engine` 的值域

`engine` 记录的是「**这条数据怎么来的**」，不是固定的引擎名。前缀区分大类：

| 值 | 含义 | 当前是否实现 |
|---|---|---|
| `fetch:trafilatura` | 普通网页/博客/文档，走通用引擎 | ✅ |
| `fetch:doubao` | 豆包适配器 | ✅ |
| `fetch:deepseek` | DeepSeek 适配器 | ✅ |
| `fetch:yuanbao` | 元宝适配器 | ✅ |
| `fetch:workbuddy` | WorkBuddy 适配器 | ✅ |
| `upload:md` | 直接上传的 md（当前只有 md） | ✅ 已实现，见 §7.6 / §17.1 |

**为什么这样设计**：上传功能仍复用 front-matter 主结构，只追加 `format/origin/filename/size`；同步脚本只认 `id` / `sha256` / `title`，不认 `engine` 的具体值。`engine` 现在用于排错和列表页展示来源方式；**去重不再按 engine 分流**（§7.1）。

#### 5.2.2 `words` 必须自己算

**trafilatura 的 `Document` 对象没有 `word_count` 属性**，`extract()` 的返回值也不带词数。实测确认，所以：

```python
# 中文按字符数，英文按空白分词，取较大值（粗略但够用）
def count_words(text: str) -> int:
    cjk = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
    latin = len(re.findall(r"[A-Za-z0-9']+", text))
    return max(cjk, latin)
```

> 注意：**不能直接用 `text.split()` 算中文**——整段中文没有空格，`split()` 会得到 1。

**关于 tags 的实话**：引擎能提取网页 `<meta name="keywords">`，但 **AI 分享链接基本没有这个标签**，普通博客也不一定有。所以**不能指望引擎自带 tags**。

方案按你的选择做了「自动 + 可手动改」：**标签由自动打标器按内容生成（§5.4），但允许为空**（决策 18）——关键词打不出来时有域名兜底（§5.4.6），仍不行就留空；你随时可以在列表里手动改（包括清空），改完标记 `tags_manual: true`，自动打标不再覆盖它。

**关于 `sha256`**：对 front-matter 之后的**正文部分**取 sha256，十六进制 64 位。用途有三个，其中**第一个是现在就要修的 bug**：

1. **判断 md 是否被人工改过** —— mtime 不可靠（见 §4.3），只有内容哈希可信
2. **同步脚本去重** —— §10.2 的"比对本地已存在文件的 sha256"目前服务器不提供，只能整篇下完再比，白跑一次 GET。有了它，列表阶段就能决定跳过
3. **未来上传去重** —— 同一个 md 传两次不能生成两条（§7.1）

#### 5.2.3 标题（`title`）怎么生成

标题在**抓取时由服务端生成**，写进 front-matter 的 `title`；列表页直接读它（§7.2，列表不打开正文）。按优先级取第一个"有效"的：

```
① 适配器/引擎给的标题（各站 JSON 的 title、trafilatura 的 metadata.title）
       ↓ 无效（空 / <2 字 / 通用占位词）就往下
② AI 对话：首条用户提问（"## 我" 那段的第一句）→  "<平台>对话：<提问摘要>"
       ↓ 没有用户提问就往下
③ 普通文章：正文首个 H1/H2，或第一句话
       ↓ 都没有就往下
④ 兜底：域名 + 日期
```

**"有效"判定**：非空、长度 ≥2、**不在通用占位词黑名单**。黑名单至少要含 `shared conversation` / `untitled` / `无标题` / `new chat`——DeepSeek 分享页的 `biz_data.title` 实测就是 `"Shared Conversation"`，不排掉列表会全变成它。

**平台名映射**（用于 ② 的前缀）：`engine` 的 `fetch:doubao/deepseek/yuanbao/workbuddy` → `豆包/DeepSeek/元宝/WorkBuddy`（也可用 `domain` 映射兜底）。

**清洗**（每条都要做）：去 markdown 符号（`#` `*` `` ` `` 链接）、去换行、压缩空白、截断（存储 ≤60 字，列表显示截 48 字）。

> **为什么不用标题做文件名**：见 §10.4——标题会变（源站改、人工改），slug 一变就要加 `.1` 后缀、还要靠文件名反查 id。文件名固定用服务器 id，标题只存 front-matter。
>
> **为什么不能只靠引擎标题**：4 个 AI 站里有 2 个（DeepSeek、豆包偶发）给不出好标题。**"首条用户提问"是这四个站都稳定存在的信号**，所以它是 AI 对话的默认标题来源。

### 5.3 生成规则

| 规则 | 做法 |
|---|---|
| 正文格式 | 适配器直接产出 md；通用路径用 trafilatura `output_format="markdown"` |
| 保留结构 | 标题层级、列表、引用、代码块、表格、链接 |
| 图片 | 保留远程 `![](url)`，不下载不 base64 |
| 空内容 | 提取结果 < 100 字符 → 判失败，进 `failed/`，**不写空 md** |
| 编码 | trafilatura 内部处理（含 GBK 中文站）；适配器统一 utf-8 |
| 行尾 | 统一 `\n` |
| front-matter | 自己拼，不用 YAML 库（字段简单，手拼约 15 行代码，省一个依赖） |
| 落盘 | **一律 `tmp + os.replace`**（见 §4.3） |
| sha256 | 正文部分算完再写 front-matter（顺序有依赖，见下） |

#### 5.3.1 空内容检查的例外（为上传预留）

`engine` 以 `fetch:` 开头时，< 100 字符判失败。
`engine` 以 `upload:` 开头时**跳过 100 字符检查**——你手写的一条想法可能就 50 字，是有效的；只拒绝 0 字节或纯空白文件。

#### 5.3.2 front-matter 手拼的三个坑

手拼 YAML 是本方案里最容易出错的地方之一，实测确认三个 bug：

| 坑 | 现象 | 修法 |
|---|---|---|
| `title` 里含 `": "` | 生成 `title: "A: B"` → YAML 解析把 `B"` 当成别的 | **用 `json.dumps(s)` 转义**所有字符串值（JSON 字符串是合法 YAML 标量） |
| `title` 含换行 | 写坏整个文件 | 同上，`json.dumps` 会转成 `\n` 两个字符 |
| 字段名撞 YAML 保留字 | `yes` / `no` / `on` / `off` / `null` 会被解析成布尔/null | 全部字段名固定且都是非保留词；值一律 `json.dumps` 加引号 |

```python
import json
def fm(k, v):
    return f"{k}: {json.dumps(v, ensure_ascii=False)}"
# tags 是数组，要单独处理
lines = [fm("id", id_), fm("title", title), fm("source", src),
         fm("domain", dom), fm("created", created),
         "tags: " + json.dumps(tags, ensure_ascii=False),
         "tags_manual: " + ("true" if tags_manual else "false"),
         fm("engine", engine), "words: " + str(words),
         fm("sha256", sha)]
```

**写入顺序有依赖**：`sha256` 是正文内容的哈希，但正文要写在 front-matter 之后。所以流程必须是——**先算正文哈希 → 再拼 front-matter → 再写文件**，不能反过来。

**解析侧**：不要用 YAML 库（就 **10 个字段**，手写 20 行解析器足够，避免 `pyyaml` 依赖）。但**要能容错**：单个文件解析失败时，列表页显示"格式异常"而不是整个页面 500（§16 风险表已列，代码里必须 try/except 包住每个文件）。 |

### 5.4 自动打标

**要解决的问题**：抓下来的内容如果没有任何分类线索，久了之后不知道某条是干什么的。所以**尽量**按内容自动生成标签，作为草稿。

**但标签允许为空**（决策 18）：自动打标打不出来、或者你手动清空，标签就是空数组，这是**合法状态**，不是错误。空标签不影响抓取、不影响列表、不影响同步。**不再有"标签恒不为空"的承诺**——那是早期设计，现已放宽。

**自动标签只是草稿**，随时可以手改（§9.3）。用户改过的标签**不被自动重算覆盖**（判据：front-matter 里 `tags_manual: true`，就不动它）。

#### 5.4.1 三条设计原则（都是踩出来的）

1. **不能用绝对阈值**。第一版用「命中词数够了就打这个标签」，在长文档上必然过打——8000 字的 Ladybird 浏览器项目文章，`Linux` / `Windows` / `Rust` / `内核` / `进程` / `显卡` 全都出现过，于是**同时被打上 10 个标签**：`AI` `编程` `前端` `操作系统` `开源` `硬件` `设计` `职场` `安全` `生活`。实测**平均每条打 4.1 个标签，最多 10 个，精确率只有 39%**。教训：**长文档里几乎每个关键词都会出现一次**，绝对阈值救不回来。
2. **单个泛词永远不足以产生一个标签**。所以有**证据门槛**：一个标签必须命中 **≥1 个强特征词，且总共命中 ≥2 个词**，或者命中 **≥2 个强特征词**。没有门槛时，「代码」「工具」「系统」这类词一出现就成标签。
3. **打分用相对筛选，不用绝对门槛**。算完所有标签的分数后排序，只保留**分数 ≥ 榜首 × 0.6** 的（再叠加一个绝对下限 3.0 兜底），最多留 2 个。这叫"相对阈值"——它衡量的是"这个词在这篇里有多核心"，而不是"这个词出现了几次"。

#### 5.4.2 打分公式

```
分数 = 3.0 × 命中强特征词的个数
     + 0.5 × 命中弱特征词的个数
     + 0.3 × (min(总出现次数, 6) − 命中词总数)
     + 标题里命中该标签的【强】特征词 → +6.0
     + 否则，首段（前 300 字）里命中【强】特征词 → +2.0
```

- **强特征词** = 这个领域特有的名词（`LLM`、`Rust`、`HTML`、`显卡`、`开源`、`面试`）
- **弱特征词** = 泛化的相关词（`模型`、`代码`、`网页`、`性能`、`设计`），只给 0.5 分
- **标题加权给到 6.0**，因为标题短、判别力强。实测去掉标题加权，精确率从 93% 掉到 82%（§18.8.1 策略 E）
- **标题加分和首段加分不叠加**：标题命中就不再看首段（标题比首段更可信）
- 英文词加**词边界**匹配（`(?<![A-Za-z])Git(?![A-Za-z])`），否则 `Git` 会命中 `GitHub`；中文词直接子串匹配

#### 5.4.3 标签词表（11 个领域标签）

只保留**领域**标签，不打**类型**标签（实测类型标签精确率 0%，见 §5.4.5）：

| 标签 | 强特征词（节选） | 弱特征词（节选） |
|---|---|---|
| AI | 人工智能、大模型、LLM、GPT、Claude、DeepSeek、智能体、提示词、RAG、机器学习 | 模型、推理、训练、token、上下文、向量 |
| 编程 | 编程、源码、语法、面向对象、正则表达式、Python、Rust、npm、SDK、数据结构 | 编译、部署、服务器、开发工具 |
| 前端 | HTML、CSS、JavaScript、DOM、Chromium、响应式、视口、无障碍、W3C、层叠、选择器 | 网页、页面、Web、渲染、样式、元素 |
| 操作系统 | macOS、Windows、Linux、Ubuntu、Android、iOS、内核、发行版、WSL、文件系统、进程 | 系统、桌面、软件、配置、设置 |
| 开源 | 开源、GitHub、Gitee、自部署、许可证、MIT、AGPL、仓库、贡献者 | 社区、生态、独立开发 |
| 效率工具 | 效率工具、生产力、快捷启动、剪贴板、截图、待办、输入法、语音输入、工作流 | 工具、软件、应用、效率 |
| 硬件 | 显卡、CPU、固态硬盘、主板、传感器、显示器、分辨率、帧率 | 性能、占用 |
| 设计 | UI、UX、排版、配色、字体、主题、动效、暗黑模式、可读性、交互设计 | 界面、设计、风格、美观 |
| 职场 | 职场、面试、简历、汇报、绩效、晋升、同事、需求评审、OKR、KPI、用户协议 | 工作、项目、团队、规范、管理 |
| 安全 | 漏洞、CVE、加密、越权、注入、XSS、CSRF、认证、授权、防火墙、提权、密钥 | 安全、风险、校验、密码 |
| 生活 | 健身、运动、睡眠、饮食、旅行、摄影、宠物、育儿、读书、咖啡、理财 | 生活、日常、爱好 |

> 词表放在**单独的纯文本文件**里（`app/tagwords.txt`），一行一个标签，格式 `标签|强词1,强词2|弱词1,弱词2`。改词表不用改代码。
>
> **这个文件也可以在网页上直接编辑**（决策 6，§9.6）——**写的是同一个文件**，不是两份拷贝。但网页写入**必须先过格式校验**（§9.7），因为词表一坏，打标器对所有条目都失效。
>
> 这个格式**实测可无损往返**：把 11 个标签的强/弱词表导出成 11 行文本（1283 字符）再读回来，逐个标签比对，**强词和弱词全部一致**。前提是词里不含 `|` `,` 和换行——实测当前词表**没有**一个词含这三个字符。
>
> **已验证**：把词表写成文件、再**从磁盘读回来驱动打标**，19 条语料重跑一遍，指标与内存里的词表**完全相同**（精确 93% / 召回 76% / F1 83% / 全对 11/19 / 空 0）。所以"改词表文件即时生效"这条不是设想，是跑过的。

#### 5.4.4 engine 规则：AI 分享页必带 `AI`

这一条**不是猜的，是确定的事实**。`engine` 字段已经记下了这条内容是谁抓的：

| engine | 必打标签 |
|---|---|
| `fetch:doubao` / `fetch:deepseek` / `fetch:yuanbao` / `fetch:workbuddy` | `AI` |

理由：内容是这四个 AI 站的分享页，**它必然是一段 AI 对话**。而关键词猜不出来——实测这 4 条语料里，**豆包和 WorkBuddy 的正文一个 AI 强特征词都没命中**（豆包正文开头是 `Tool call "pwsh": Unexpected non-whitespace character...`，WorkBuddy 正文是 `你能控制我的wsl吗` + `I have a Bash tool...`，两篇通篇没提过 AI）。反过来，DeepSeek 和元宝的正文**确实**出现了 `AI`（2 次 / 5 次）——但那是因为用户**在提问里聊 AI 的话题**，不代表文档本身是 AI 对话。靠正文猜，四个站有两个猜不到。

这条规则**不占「最多 2 个标签」的额度**，因为它是确定的事实而不是猜测。实测加上它：

| | 精确率 | 召回率 | F1 | 完全正确 |
|---|---|---|---|---|
| 不用 engine 规则 | 92% | 67% | 77% | 9/19 |
| **用 engine 规则** | **93%** | **76%** | **83%** | **11/19** |

#### 5.4.5 为什么只打领域标签，不打类型标签

类型标签（教程 / 工具推荐 / 经验分享 / 观点 / 官方文档 / 方案 / 问题排查 / 资料）**实测精确率 0%、召回率 0%**——一条都没打对过。误标实例：

| 内容 | 打的类型标签 | 为什么错 |
|---|---|---|
| sspai 119705 | 经验分享 | 是配置教程不是经验分享 |
| MDN Cheatsheet | 官方文档 | 是速查表不是文档 |
| MDN 日期格式 | 观点 | 是参考不是观点 |

**这不是调参能救的**——「教程」和「经验分享」的判别靠的是作者的语气和意图，不是关键词。类型标签**放弃**，只保留 11 个领域标签。

#### 5.4.6 兜底：URL 域名规则

正文太短（比如 50 字的 AI 对话）时，关键词可能一个都命中不了。用域名兜底，**尽量给出至少一个标签**（兜底也打不出来时允许为空，决策 18）：

| 域名 | 标签 |
|---|---|
| `developer.mozilla.org` | 前端 |
| `docs.python.org` / `pypi.org` | 编程 |
| `developer.apple.com` | 编程、操作系统 |
| `github.com` / `gitlab.com` | 开源、编程 |
| `sspai.com` | 效率工具 |
| `csdn.net` / `juejin.cn` | 职场 |
| `doubao.com` / `deepseek.com` / `yuanbao.tencent.com` / `yb.tencent.com` / `workbuddy.link` | AI |

> **表里的 7 行就是原型 `tagger_proto.py` 里 `HOST_RULES` 的全部 11 条规则**（一行里两个域名算两条）。**元宝的域名有两种写法**：`yb.tencent.com`（短链）和 `yuanbao.tencent.com`（完整路径），两个都得匹配，否则漏一条。

**只在关键词一个都没打出来时才用域名兜底**。实测去掉这条兜底后，有 1 条变成空标签（§18.8.1 策略 F）。

#### 5.4.7 实现要点

- **零新增依赖**：纯 `re` 字符串匹配，不用 jieba 之类的分词库（保护 §14.2「4 个依赖 + 离线安装」的承诺）。词表命中是子串匹配，对中文够用。
- **打标在写 md 时同步做**，不单独跑一遍。抓完正文 → 打标 → 拼 front-matter → 写文件，一步到位。
- **打标失败不能影响抓取**。整个打标过程包在 `try/except` 里，异常时 `tags` 写空数组，md 照常落盘。标签是锦上添花，正文才是主菜。
  > **空标签是允许的**（决策 18）。打标器没命中、抛异常、或你手动清空，都会得到空数组——这是正常状态，不触发任何告警、不需要补偿。
- **正文只取前 100 KB 做打标**。再长的文档，关键词命中数早就饱和了，多扫只是浪费 CPU。

#### 5.4.8 实测准确率

19 条真实语料（trafilatura 2.4.0 实际输出：AI 分享页 4 条 + 少数派 6 条 + MDN 中文 7 条 + Python 官方文档 1 条 + CSDN 1 条），逐条人工标注作基准：

| 指标 | 结果 |
|---|---|
| 精确率 | **93%** |
| 召回率 | **76%** |
| F1 | **83%** |
| 标签集完全正确的条目 | **11 / 19** |
| 打出 0 个标签的条目 | **0 / 19** |
| 平均每条标签数 | 1.4 |

**样本量的诚实声明**：19 条是**小样本**。它足以支撑"这个打标器能跑、方向对、不会疯狂过打"这三个结论，**不足以**证明"对所有内容都准"。语料里 MDN（7 条）和少数派（6 条）占比过半，样本分布不均衡。

**漏标比误标多**（6 条漏标 vs 2 条误标，共 11 条完全正确），这是**有意的取舍**：标签只作临时分类，漏一个标签只是分类不到，贴错一个标签是主动给用户错误信息。你的原话是"接受丢失"。

**已知失效场景**（照实说）：

| 场景 | 现象 |
|---|---|
| 长文档 | 「操作系统」类标签容易误触发——浏览器项目文章里会列举各平台名 |
| 短文档（< 200 字） | 关键词太少，退化成域名兜底 |
| 跨领域内容 | 一篇文章讲"用 AI 写前端"，只能取分数最高的 2 个，另一个领域丢了 |
| 词表没覆盖的新领域 | 直接不打这个标签（不会瞎猜） |

---

## 6. 转换引擎：两层结构

```
第一层  适配器（§6.6）      豆包 / DeepSeek / 元宝 / WorkBuddy —— 服务端直取
第二层  trafilatura（§6.1）   普通网页 / 博客 / 文档站 —— 通用兜底
```

**先说结论：通用引擎对 AI 分享页全部无效。** 实测见 §6.5。所以架构是「**4 个适配器 + 1 个通用引擎**」，不是「用 trafilatura 解决一切」。

### 6.1 trafilatura 仍然选中，但角色变了

| 特性 | trafilatura |
|---|---|
| 许可 | Apache-2.0 |
| 安装 | `pip install trafilatura`，**一个包** |
| 内存 | ~5 MB（含 lxml 峰值 ~80 MB） |
| 直接支持 URL | ✅ `-u/--URL` |
| 直接输出 markdown | ✅ `--markdown` / `output_format="markdown"` |
| 内置元数据 | ✅ title / author / date / tags / domain / language |
| 需要数据库 | ❌ 官方明确"no database is required" |
| 正文提取质量 | 开源最强梯队，HuggingFace / 微软研究院 / NVIDIA / Internet Archive 在用 |
| 兜底算法 | 内置 readability 和 jusText 作为 fallback |
| **对 AI 分享页** | ❌ **实测全部 0 字符**（§6.5） |

它对**普通网页**依然是最优选择，这部分诉求完全覆盖。

### 6.2 两种调用方式（**只用于普通网页兜底**）

> **注意适用范围**：本章的两种调用方式处理的是**普通网页/博客**。AI 分享页走 §6.6 的适配器，**不经过 trafilatura**（实测它在这些页面上返回 0 字符）。

**CLI（最简单，适合先验证）**：

```bash
trafilatura -u "https://example.com/post" --markdown -o out.md
```

**Python（嵌入服务用这个）**：

```python
from trafilatura import fetch_url, extract

html = fetch_url(url)                       # 内部带超时和 UA
md = extract(
    html,
    url=url,
    output_format="markdown",
    include_formatting=True,                # 保留粗体/斜体等
    include_links=True,                     # 保留链接
    include_images=True,                    # 保留远程图片
    include_tables=True,                    # 保留表格
    include_comments=False,                 # ← 必须！默认 True，会把评论区拼进正文
    with_metadata=False,                    # 元数据自己取（要放 front-matter）
    favor_precision=True,                   # 宁可少抓也不要噪声
)
if not md or len(md) < 100:
    raise ValueError("extraction_empty")
```

> **三个实测确认的要点**：
>
> 1. **`include_comments=False` 是硬要求**。该参数**默认 True**，不显式关掉会把网页评论区整段拼到正文末尾——你的 AI 对话正文会被塞进一堆无关评论。
> 2. **`favor_precision=True` 的实际行为（实测）**：它**不会**"剪掉所有 ol/ul"（阮一峰博客页 precision / balanced / recall 三种模式输出**逐字节相同**，14406 字符）。但它**会抓空**：少数站点（实测 sspai 某页）precision 输出 0 字符，balanced 输出 101 字符。所以精度参数的真正风险是"偶发抓空"，不是"丢列表"。
> 3. **抓空时的降级**：适配器已失败 + trafilatura 抓空 → 进 `failed/`，**不要**自动再跑一次 balanced（会引入重复抓取和噪声）。要保留 fallback 的站点，用 `favor_recall=True` 跑一次，作为 **Level 2**（见 §6.4）。

元数据单独取：

```python
from trafilatura.metadata import extract_metadata

meta = extract_metadata(html, default_url=url)   # ← 注意是 default_url，不是 url
# meta.title / meta.author / meta.date / meta.tags / meta.sitename / meta.url
```

> **`url=` 会抛 TypeError**。实测 `extract_metadata(html, url=url)` 直接报 `TypeError: extract_metadata() got an unexpected keyword argument 'url'`。正确参数名是 **`default_url`**，它的语义是"当 HTML 里没有 `<link rel=canonical>` 时用这个 URL 兜底"。

### 6.3 内存注意（官方文档明说，但容易误解）

trafilatura 用缓存加速，**大批量处理时可能内存不释放**。官方给了对策：

```python
from trafilatura.meta import reset_caches

# 每条处理完调用一次，把 RAM 还回去
reset_caches()
```

**我们必须每次转换后调一次**——2G 内存上没有余量赌它不涨。这一行是硬要求，不是优化。

> **准确的说法**：`reset_caches()` **只清 trafilatura 自己的 LRU 缓存 + 触发 GC**，**不会**回收已经解析出来的 lxml 树。lxml 树的释放靠函数作用域结束 + 引用计数归零。所以：
>
> - `reset_caches()` 是**必要**的（减少长跑后的常驻缓存增长）
> - 但它**不是充分**的（单次峰值仍在 lxml 解析那一刻）
> - **真正的兜底是 `MemoryMax=400M`**（§14.3）——超限就重启，代价是丢掉队列
>
> 因此 `MemoryMax` 不是"以防万一的装饰"，是**必要的安全阀**。好在你的量是每天 2 条，重启后队列里的 URL 还在（`queue/` 是文件），不会丢数据。

### 6.4 三级降级链

```
Level 1  适配器直取                    豆包 / DeepSeek / 元宝 / WorkBuddy
         └─ 失败则 ↓
Level 2  trafilatura 纯 HTTP           普通文章 / 博客 / 文档站
         └─ 抓到空则 ↓
Level 3  trafilatura favor_recall      少数站点 precision 会抓空（实测 sspai 页）
         └─ 仍为空则 ↓
         → 进 failed/，列表页显示原因和建议
```

**不引入无头浏览器**（+300MB 内存，且本机实测 headless Chrome 直接挂死）。

### 6.5 实测：为什么通用引擎对 AI 分享页无效

这一节是整个架构的依据。**全部用真实分享链接实测**，不是推断。

**测试方法**：对每个平台尝试三种策略
- **S1** trafilatura 通用提取
- **S2** 通用 JSON 数据岛（`__NEXT_DATA__` / `application/json` / `window.__X__`）
- **S3** HTML 属性里的 JSON（`data-fn-args` 之类）

| 平台 | S1 | S2 | S3 | 服务端直取结论 |
|---|---|---|---|---|
| 豆包 `doubao.com` | 0 | 0 | 0 | ❌ 通用全灭，**专用适配器可取 1460 字符**（S3 之外的自有格式） |
| DeepSeek `chat.deepseek.com/share/` | 0 | 0 | 0 | ❌ 通用全灭，**专用适配器可取 918 字符**（公开 JSON API） |
| 元宝 `yb.tencent.com/s/` | 0 | 0 | 0 | ❌ 通用全灭，**专用适配器可取 1225 字符**（`__NEXT_DATA__` 深层路径） |
| WorkBuddy `workbuddy.link/p/` | 0 | 0 | 0 | ❌ 通用全灭，**专用适配器可取 1492 字符**（3 步 API 链） |
| 千问 `qianwen.my.cn/share/chat/` | 0 | 0 | 0 | ❌ 通用全灭，**接口已定位**，样本已过期待验证 |
| opencode `opncd.ai/share/` | — | — | — | ❌ **HTTP 410 Gone，功能已废弃** |
| Kimi `kimi.com/share/` | 0 | 0 | 0 | ❌ 样本无效（返回官网首页） |
| ChatGPT `chatgpt.com/share/` | — | — | — | ⏸ 本机网络超时，未验证 |
| Claude `claude.ai/share/` | — | — | — | ⏸ 403 地区限制，未验证 |

**四条结论**：

1. **通用引擎对所有 AI 分享页全部 0 字符。** 这不是精度问题，是**页面里根本没有服务端渲染的正文节点**。
2. **没有通用解**——每个站的数据下发方式完全不同（见 §6.6 的四个路径）。所以"写一个通用的 AI 提取器"这条路不存在。
3. **但也没有"必须靠浏览器"的悲观结论**——4 个站的正文都能服务端拿到，只是要走各自的路径。
4. **opencode 已排除**：官方 changelog v1.19.1 明确 "Session sharing has been discontinued"，实测 `opncd.ai/share/<id>` 返回 **HTTP 410 Gone**，页面标题就是这句话。旧链接全部作废。

> **样本质量声明**：ChatGPT / Claude / Kimi 三行**没有实测结论**——分别是网络超时、地区限制、样本无效。上表按你的决定（只支持你实际在用的几个）标注为"未验证"，**不推广到全部 AI 站**。
>
> **千问这一行也说明一下**：接口路径是定位到了（`POST chat2-api.qianwen.com/api/v1/share/info`），但**样本已过期**，拿不到完整字段结构——所以**没法验证**。按你的决定（**千问 / ChatGPT / Claude 都不做**），这一行**只作为"试过、没做"的记录**留在表里，**不是待办**。表里其它三行（opencode / Kimi / ChatGPT / Claude）同理——它们的作用是**说明"为什么只做这 4 个"**，不是"接下来要做这 4 个"。

### 6.6 四个适配器的具体路径（实测确认）

每个站 20~40 行，共约 200 行。**不解析 DOM、不猜正文块，只读各家公开的 JSON 结构。**

#### 6.6.1 豆包 `doubao.com`

**正文在 HTML 属性里，不在 script 内容里**（这是最容易找错的地方）：

```html
<script data-fn-args="[[&quot;...&quot;],[{&quot;routerDataFnArgs&quot;:[&quot;{...双重转义的JSON...}&quot;]}]]"></script>
```

提取路径：

```
data-fn-args 属性
  → json.loads
  → arr[1][0]["routerDataFnArgs"][0]
  → 多层 peel（每层是字符串就再 json.loads 一次，最多 6 层）
  → data.message_snapshot.message_list[]
  → [].content_block[].content.text_block.text
```

**角色区分**：`message_list[].user_type` —— `1` = 我，`2` = AI。

**⚠️ 必须带重试**：豆包 SSR 是**概率性**的。同一组 header（Chrome UA + Accept-Language）连打 8 次：**成功 5 次、失败 3 次**。成功的响应 133845–133868 B，失败的 130881–130906 B（**差约 3KB**）——服务端在随机 A/B（或缓存命中与否）。

进一步测试确认**与 header 无关**：加 `Accept` 头 4/4 全失败、加 `Sec-Fetch-*` 仅 1/4 成功 → 是服务端行为，不是我们的请求头问题。

**重试策略实测**：模拟采集器（最多重试 4 次）跑 10 次采样，尝试次数分布 `{1次:7, 2次:1, 4次:2}`，**平均 1.70 次**，**9/10 拿到 1460 字符完整正文**（1 次重试 4 试仍失败）。

```python
for attempt in range(4):
    raw = http(url, headers={"Accept": "text/html,*/*;q=0.8"})
    msgs = parse_doubao(raw)
    if msgs:
        break
    time.sleep(0.8)
```

> 其它 UA（Edge / Safari / iPhone / Android / WeChat / python-requests）也能拿到正文；**Firefox 121 和 trafilatura 默认 UA 拿不到**。所以适配器要**固定用 Chrome UA**。
> `Accept-Language` 无影响。

#### 6.6.2 DeepSeek `chat.deepseek.com/share/<id>`

**最简单的一个——公开 JSON API，一次请求**：

```
GET https://chat.deepseek.com/api/v0/share/content?share_id=<id>
```

返回 `data.biz_data.messages[]`，每条含 `role`（`USER` / `ASSISTANT`）和 `fragments[]`，正文在 `fragments[].content`。

```python
st, body = http(f"https://chat.deepseek.com/api/v0/share/content?share_id={sid}",
                headers={"Referer": share_url, "Origin": "https://chat.deepseek.com"})
bd = json.loads(body)["data"]["biz_data"]
for m in bd["messages"]:
    role = "user" if m["role"] == "USER" else "assistant"
    text = "".join(f["content"] for f in m.get("fragments") or [])
```

> **参数名是 `share_id`（下划线）**，用 `shareId` 会返回 `400 missing field 'share_id'`。
> 标题在 `biz_data.title`（实测是 `"Shared Conversation"`，**不是真实标题**——DeepSeek 分享页不给好标题，列表页标题需要兜底）。

#### 6.6.3 元宝 `yb.tencent.com/s/<id>`

**注意 URL 格式**：`yb.tencent.com/s/<id>` 能拿到全文；`yuanbao.tencent.com/bot/app/share/chat/<id>` 是"原对话已被删除"。

走 `__NEXT_DATA__`：

```
<script id="__NEXT_DATA__" type="application/json">
  → props.pageProps.fullChatShareData.chat.convs[]
  → [].speaker            ("human" = 我，其余 = AI)
  → [].speech             或 [].speechesV2[].newPrompt / .text
```

**⚠️ 微信分享页需要伪装微信 iOS UA**：`yb.tencent.com/wx/ct/<id>` 用 Chrome UA 拿到的是"请在微信客户端中打开该链接"提示页（68 字符），**换成微信 iOS UA 才 SSR 出全文**（48293 B / 664 字符可见）。

#### 6.6.4 WorkBuddy `workbuddy.link/p/<nodeId>`

**3 步链**，但每步都是公开的：

```
① POST https://www.workbuddy.link/space/api/page/share/publish/artifact/list
   body: {"fileId": "<nodeId>"}
   → data.url          ← CDN 目录直链
   → data.artifacts[]  ← ["conversation-data.json", "index.html"]

② GET <data.url>conversation-data.json
   → messages[]        ← 完整对话数组
```

**⚠️ 两个坑（我第一次就是栽在这）**：

1. **host 是 `www.workbuddy.link`，不是 `www.workbuddy.cn`**。`.cn` 域的同名接口返回 **401 `invalid_token`「登录态已失效」**——那才是需要登录的。
2. **`fileId` 是 URL 路径里的 nodeId**（`/p/<nodeId>`），**不是 `?shareId=` 那个 UUID**。传错会返回 `code: 11510 "node not found"`。

其它接口：`/space/api/page/share/meta` 返回 `data.title`（实测 `"询问能否控制wsl"`）——**这个接口更省事，直接给标题**。

**角色区分**：`conversation-data.json` 的 `messages[]` **没有 role 字段**。实测结构是 `messageType` / `complete` / `content[].type`（`text` / `reasoning` / `tool-call`）。**靠顺序推断**：`messages[0]` 是用户，其余是 AI。

> ⚠️ **把 `reasoning` 块也当正文是不对的**——那是模型的思考过程（实测 1437 字符）。建议只取 `type == "text"` 的块，reasoning 单独标注。

#### 6.6.5 适配器的共同骨架

```python
# adapters/base.py
def fetch(url, timeout=25, extra_headers=None): ...

class Adapter:
    name = "doubao"
    def match(self, url) -> bool: ...          # 域名匹配
    def extract(self, url) -> ExtractResult: ...  # 返回 title / messages / engine_tag
```

统一返回结构：

```python
@dataclass
class ExtractResult:
    title: str | None
    messages: list[tuple[str, str]]   # [("user"|"assistant", text), ...]
    engine: str                        # "fetch:doubao"
```

所有适配器产出的正文都**转成同一套 md**：

```markdown
## 我

<用户原文>

## AI

<AI 回答>
```

这样列表页渲染、正文渲染、同步脚本全都只认一种格式。

> **`kind` 字段：暂不做**（决策 10）。适配器产出的是 `## 我` / `## AI` 分段，通用引擎（trafilatura）产出的是原始文章结构，**两种 md 的正文形状不同**。不统一（你的用法就是"AI 对话"和"文章"两类，各自看着顺眼就行）。如果以后想在列表页按段落类型筛选，再加 `kind` 字段（`"chat"` / `"article"`）也来得及——**但现在加就是过早设计**。

### 6.7 适配器的失效与维护成本（诚实说明）

| 风险 | 概率 | 后果 | 应对 |
|---|---|---|---|
| 某站改接口路径 | 中（每季度~每年） | 该站抓取失败 | 适配器失败 → 自动落到 Level 2 trafilatura → 抓空 → 进 `failed/`，列表页标红提示 |
| 某站加反爬 | 中 | 同上 | 同上 |
| 豆包 SSR 随机失败 | **高（约 40%）** | 单次抓取失败 | 重试循环（§6.6.1），实测平均 1.70 次成功 |

**维护成本实话**：4 个适配器合计约 200 行，每站改一次约 30 分钟。改适配器是"改代码"，改书签回传是"改习惯"——后者每次都要你手动操作一次。

**这个成本是值得的**，因为它把"每次用都要手工操作"变成了"改一次就用一年"。

---

## 7. 接口设计

没有数据库，所以接口就是**目录操作 + 文件读写的薄封装**。

### 7.1 提交

```
POST /api/links
Content-Type: application/json
Authorization: Basic <base64(user:pass)>     ← nginx 校验，应用层不参与

{ "urls": ["https://example.com/post"] }
```

```json
// 200
{
  "accepted": [{"id": "20261201-143022-a3f9", "url": "..."}],
  "duplicated": [{"id": "20261130-101500-b2c1", "status": "done"}],
  "rejected": [{"url": "ftp://...", "reason": "unsupported_scheme"}]
}
```

去重怎么做（无数据库）：

```python
# 1) 扫 done/*.md 的 front-matter，比对 source 字段
# 2) 扫 queue/*.url 的裸 URL 内容（queue 里没有 front-matter，只有 URL 原文）
# 300 条文件也就几十毫秒，不需要索引
```

> **注意 `queue/` 没有 front-matter 可读**：§4.1 的目录树写得很清楚——`queue/` 里存的是**裸 URL**（一个文件一行），所以要直接读文件内容比对，不能走 front-matter 解析器。
>
> **一次提交多个 URL = 多个 id = 多个 `.url` 文件**（§4.1）。所以上面第 2 步扫 `queue/` 时，**每个文件读一行**就好，不用担心一个文件里有多个 URL。

> **`failed/` 不参与去重**——这是有意的。失败条目的 `source` 字段里也有 URL，但**允许你重新提交同一个链接**（换一个 id，重新排队）。理由：**失败的定义是"这次没抓到"**，重试有两种方式（§7.5 的 `retry` 端点搬回队列，或直接重新提交），**两种都留着口子**更方便。
>
> **代价**：一个失败的链接被重新提交后，服务器上会有**两条记录**——旧的在 `failed/`，新的在 `queue/`。旧的由 `failed/` 的数量上限清掉（§11.7），新的成功后正常走生命周期。**不会出现同 id 重复**，因为每次提交都生成新 id。

**去重口径（URL / 上传分开，但正文哈希跨来源）**：

```python
# 提交 URL：按规范化 source 去重（done/ + queue/；failed/ 不参与）
url in seen_source_urls

# 上传 md：对 body（front-matter 之后）算 sha256，比对 done/ 所有条目的 sha256
body_sha256 in seen_sha256
```

- 上传去重是**跨来源**的：URL 抓取过的正文再上传 md，也返回 `duplicated`；**不是**按 `engine` 分流。
- 同批多文件也去重：第二个同正文返回 `duplicated`。
- 查重 + 分配 id + 两次写入由进程内 `threading.Lock` 保护；单进程 uvicorn 是支持范围，多 worker 不支持。

单次最多 20 条。超出直接拒绝，防止误粘贴整页正文。

**URL 规范化规则**（写死，否则同一个链接会因为尾斜杠/参数顺序重复入库）：

```
去掉 fragment（#xxx）
去掉末尾的 /
排序 query 参数
统一 scheme 与 host 小写
保留有语义的参数（如 ?lang=zh-CN）
```

### 7.2 列表（列表页的数据源）

```
GET /api/items?state=done|pulled|failed&limit=200&offset=0
       （state 可以不传 = 全部：done + pulled + failed 合并后统一排序分页）
→ {
    "items": [{
      "id": "20261201-143022-a3f9",
      "title": "关于产品冷启动的一些想法",
      "source": "https://www.doubao.com/thread/abc123",
      "domain": "doubao.com",
      "created": "2026-12-01T14:30:22+08:00",
      "tags": ["AI", "设计"],
      "words": 1830,
      "sha256": "9f2c1e8a4b7d3f60...",   // ← 正文哈希，列表阶段就能比对（§10.2）
      "state": "done",           // done | pulled | failed
      "error": null
    }],
    "total": 128,
    "limit": 200,
    "offset": 0
}
```

**默认 `limit=200`**（决策 4：列表每页最多 200 条），**排序是时间倒序**（最新在上，`sorted(reverse=True)`，零成本）。

实现：**"先切页、再打开"——只读当前页需要的那几条的 front-matter，不扫全量。**

```python
def list_items(state=None, limit=200, offset=0):
    names = sorted(os.listdir(DONE), reverse=True)        # 1.2 ms / 1000 文件；倒序 = 最新在上
    ids   = [n[:-3] for n in names if n.endswith(".md")]  # 文件名即 id，无需打开
    pulled_ids = {n[:-7] for n in names if n.endswith(".pulled")}   # 同一次 listdir 顺手拿到

    # state 的判定不靠打开文件，所以总数也能零成本算出来
    if state == "pulled":
        pool = [(i, DONE,   "pulled") for i in ids if i in pulled_ids]
    elif state == "done":
        pool = [(i, DONE,   "done")   for i in ids if i not in pulled_ids]   # ← 同步脚本用这个
    elif state == "failed":
        pool = [(i, FAILED, "failed") for i in failed_ids()]   # 同样只 listdir('failed/')
    else:
        # 网页列表：done（已拉走 + 未拉走）+ failed 都要显示（§9.2 的红色失败徽标）
        pool = ([(i, DONE, "pulled" if i in pulled_ids else "done") for i in ids]
                + [(i, FAILED, "failed") for i in failed_ids()])
    # ⚠️ 排序放在最后统一做：listdir 的返回顺序是不保证的，
    #    只有 done/pulled/done 三个分支恰好继承了 ids 的有序性，failed 分支没有。
    pool.sort(key=lambda t: t[0], reverse=True)             # id 前缀自带时间戳，倒序 = 最新在上
    total = len(pool)

    page = pool[offset:offset + limit]                   # 先切片 ← 关键

    out = []
    for i, d, st in page:                                # 只打开这一页的 ≤200 个文件
        fm = read_frontmatter(f"{d}/{i}.md")              # 只读文件头，见下
        out.append(project(fm, state=st))
    return {"items": out, "total": total, "limit": limit, "offset": offset}
```

> **`failed/` 也要进列表**——§9.2 写着失败项标红，§7.7 的 `/api/health` 也在数 `failed`。所以"不传 `state`"（网页列表）**必须把 `done/` 和 `failed/` 合起来**。
>
> **合并后要重新排序**：两个目录的 id 都是 `YYYYMMDD-HHMMSS-xxxx` 前缀，**拼在一起直接 `sort(reverse=True)` 就是正确的时间倒序**——不需要读文件，也不需要按目录分段。上面代码里的 `pool.sort(key=lambda t: t[0], reverse=True)` 就是干这个的。
>
> **同步脚本不受影响**：它第 1 趟固定传 `state=done`，走的是第一个分支，只看 `DONE/`；第 2 趟传 `state=pulled`（§10.2）。
>
> **`failed_ids()` 同样零成本**：一次 `os.listdir('failed/')`，取 `.md` 结尾的文件名主干。`failed/` 里没有 `.pulled`，也不需要。
>
> **排序必须放在 if/else 之后统一做**：`os.listdir` **不保证返回顺序**（多数文件系统上是创建顺序，不是字典序）。`done/pulled/done` 三个分支碰巧继承了 `ids` 的有序性（因为 `ids` 是从 `sorted()` 出来的），但 **`failed` 分支没有**——所以那个分支单独查 `failed/` 时，**列表顺序是乱的**。一行 `pool.sort(...)` 放在外面，四个分支就都对了。

**为什么这样切**（你提的"只要 tags 和 source 就行，不用全部扫"——我把它落实成两条）：

1. **`limit`/`offset` 在打开文件之前就用**。如果写成 `for f in os.listdir('done'): 读 front-matter 区解析`——那是**先全量打开再切页**。1000 条要打开 1000 个文件（实测 ≈185 ms），而实际只需要 200 个。切片前置后固定 200 次打开，**与库里总数无关**。
2. **`state` 的判定不靠打开文件**。"已拉取"就是 `done/` 里存在 `<id>.pulled`，而 `os.listdir` 一次性把 `.md` 和 `.pulled` 都返回了——**一次遍历同时得到列表、状态、总数、排序**，零次文件打开。

> **`read_frontmatter` 的实现要"读满再切"，而不是"逐行 readline"**。实测（§18.7）：固定开销在 `open()` 这个动作（185 ms / 1000 次），**多读几字节基本不要钱**（12 KB 正文的文件，整读 202 ms vs 只读 2 KB 前缀 170 ms，差 17%）。所以：
>
> ```python
> def read_frontmatter(path, size=4096):
>     with open(path, "rb") as f:
>         head = f.read(size).decode("utf-8", "replace")
>     # 从第 1 行的 --- 读到下一个单独成行的 ---；找不到就返回 {}（文件异常，列表标"格式异常"）
> ```
>
> 一次 `read(4096)` 比 `readline()` 循环 10 次更简单、也不会更慢，还顺带解决了 §1.2 说的"逐行读到 break"在 CRLF 下的坑。**4096 够用**：你的 front-matter 有 **10 个字段**、含中文标题，约 350~500 字节。
>
> **唯一需要担心截断的情况**：标题特别长（>3 KB）。加一条保护——**在 `head` 里找不到闭合的 `---` 就重读 64 KB 一次**，仍找不到就判"格式异常"。这条分支正常永远不会走。

**关于"只要 tags 和 source"**：这两个字段确实在 front-matter 里，逃不开打开文件。但 `title` / `created` / `id` / 排序 / 状态 **全都不需要打开**（来自文件名 + listdir）。所以每条列表项真正要读的只剩 `title`（要显示）、`tags`（要显示）、`domain`（要显示）三个字段——都在文件头 400 字节内。**这就是"不全部扫"的实际含义：不是少读字段，而是少打开文件。**


> **分页是必需的**：接口定义里必须有 `limit`（默认 **200**）/ `offset`，响应里带 `total`，脚本照此循环取完。少了这个参数，§10.6 边界表里"条目超过 200 条 → 分页循环取完"就无处落地，脚本会死循环。
>
> **为什么默认是 200 而不是 50**：环形上限就是 200 条（§11.5）——**一页装得下一整个服务器上的内容**。正常情况下根本用不到翻页，翻页只在"上限被调大"或"服务器上有 200 条以上"时才出现。
>
> **`state` 的三个值怎么用**（决策 2：列表**照常显示已拉走的条目**）：
>
> | `state` | 返回什么 | 谁用 |
> |---|---|---|
> | `done` | **没拉走**的条目 | **同步脚本第 1 趟**用这个（只拉还没收到的） |
> | `pulled` | **已拉走**的条目 | ① 人看列表时想筛"已经收过的"用 ② **同步脚本第 2 趟**用这个（把服务器上改过的标签带回来，§10.2） |
> | `failed` | 失败条目 | 看红标 |
> | 不传 | 全部（done + pulled + failed） | **网页列表默认用这个**——已拉走的也要显示（标灰），失败的也要显示（标红） |
>
> 也就是说：`done` 这个**名字**在接口里指的是"未拉走"，而网页列表不传 `state`，直接拿全量。**两个口径不要混**：脚本要"只拿没收到的"，页面要"全都看到"。
>
> **注意"不传"这一行含 failed**（§9.2 写着失败项标红）。**分页是在合并后的池子上切的**，所以一页 200 条是 done+pulled+failed 合计 200 条，不是每个目录各 200 条。

### 7.3 读正文

```
GET /api/items/<id>
→ 200 text/markdown; charset=utf-8
    （返回完整 md，含 front-matter）
```

页面上用一个极简 markdown 渲染（见 §9.4）。

**在线下载（约 10 行）**：

```
GET /api/items/<id>?dl=1
→ 200
  Content-Type: text/markdown; charset=utf-8
  Content-Disposition: attachment; filename="20261201-143022-a3f9.md"
```

后端只加两行：

```python
@app.get("/api/items/{id}")
def get_item(id: str, dl: int = 0):
    md = read_md(id)
    headers = {}
    if dl:
        headers["Content-Disposition"] = f'attachment; filename="{id}.md"'
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8", headers=headers)
```

前端正文区**右上角**加一个按钮（决策 5）：

```html
<!-- 正文区右上角 -->
<div class="view-head">
  <span class="src">doubao.com · 2026-12-01 14:30</span>
  <a class="dl" href="/api/items/ID?dl=1" download>下载 md</a>
</div>
```

**为什么放正文区右上角**：点开一篇正文，鼠标本来就在那一块——按钮放在那儿是"顺手点"；放在列表项上则要在密集的小卡片里找准位置（每行还多一个图标，挤）。**放右上角 = 零额外列表宽度。**

**为什么这么省**：**不新增接口、不新增状态、不新增存储**。`GET /api/items/<id>` 本来就返回完整 md（前端渲染正文用的就是它），下载只是让浏览器把同一份响应另存为文件。**占用 0**（响应还是那一份，不落盘）。

**它的定位：应急 / 即时通道，不是替代同步脚本。** 主路径仍然是 cron 自动拉——否则你每次都要手动点，违背了这个方案"自动化"的前提。

> **文件名用服务器 id**（`20261201-143022-a3f9.md`），和 §10.4 的落盘规则一致：一一对应、永不冲突、不用反查。想看标题就打开文件。
>
> **下载的 md 与同步脚本拉到的完全一样**（都是含 front-matter 的完整 md），所以两条路径拿到的文件不会有差异。

**和同步脚本的关系（重要）**：下载后你把文件放进 `ref-data/idea/`，下次脚本跑时按 sha256 命中 → **跳过重复下载，但仍会调 `/pulled`**（见 §10.2）。所以手动下载不会让服务器上的条目一直挂着。

### 7.4 改标签 / 改标题

标签和标题都是**人可改**的 front-matter 字段，各一个写接口：

```
PATCH /api/items/<id>/tags
{ "tags": ["产品", "冷启动", "渠道"] }      ← 也可以是 [] 清空
→ 200 {"ok": true}

PATCH /api/items/<id>/title
{ "title": "我改过的标题" }                 ← 也可以 "" 清空
→ 200 {"ok": true}
```

**改标签的实现**：读文件 → 替换 front-matter 里的 `tags:` 和 `tags_manual:` 两行 → 写回（先写 `.tmp` 再 `os.replace`，保证原子）。**同时把 `tags_manual` 置 `true`**——只要调了这个接口，就说明是人在改，自动重算从此跳过这条（§5.4 / §9.3）。

**清空标签 = 就是留空**（决策 18）：`{ "tags": [] }` → `tags: []`、`tags_manual: true`，**当场保持为空，不重跑打标器**。标签允许为空，不需要任何"回自动"补偿。

**改标题的实现**：读文件 → 替换 front-matter 里的 `title:` 一行（值用 `json.dumps` 转义，防引号/换行，见 §5.3.2）→ 原子写回。

> **标题只改 front-matter，不动正文**：正文里可能有一行 `# 原标题`（§5.1），它是抓取时的快照。列表和阅读区显示的是 **front-matter.title**，所以改 front-matter 立刻生效；正文 H1 保持原样，避免在正文里做字符串替换出错。
>
> **改标题不影响 `sha256`**：`sha256` 只算 front-matter 之后的正文（§5.2），改 title 不改正文，哈希不变——这正是"标题可随意改、不影响去重和人工修改判定"的原因。
>
> **标题可以为空**：清空后列表显示"(无标题)"，不影响其他功能。文件名用的是服务器 id（§10.4），**改标题永远不会动文件名**。

### 7.4.1 读 / 写标签词表（**已取消，决策 20**）

> **本节作废**：不再提供网页读写词表的接口。词表随代码发布（硬编码或只读 `app/tagwords.txt`），改词表 = 改代码/文件后重启。`GET/PUT /api/tagwords` 不实现。以下仅存档早期设计。

```
GET /api/tagwords
→ 200 text/plain; charset=utf-8
    （返回 tagwords.txt 的原文）

PUT /api/tagwords
Content-Type: text/plain
<新词表原文>
→ 200 {"ok": true}
→ 400 {"ok": false, "errors": ["第 3 行：应该恰好 3 段…"]}
```

**写入前必须过格式校验**（§9.7）——**校验不过就整份拒绝，一条都不写**。理由很硬：词表坏了，**打标器对所有条目都失效**（所有新条目都打不出标签）。标签虽允许为空，但"词表坏了导致本该有的标签全没了"是你很难立刻发现的静默故障，所以校验不能省。

**这是本方案唯一一个「写接口」**，所以它也是唯一需要考虑「写坏了怎么办」的地方。三道防线：**先校验 → 原子写 → 写后回读校验**（§9.7）。

> **权限不需要额外设计**：整个网站只有一个用户，nginx 的 Basic Auth 已经把门关上了（§12.2）。这个接口不会比"改标签"接口更危险。

### 7.5 标记与删除（关键接口）

```
POST /api/items/<id>/pulled      ← 脚本拉完调用，touch .pulled 标记 + 追加一行到 done/_index.tsv
POST /api/items/<id>/retry       ← failed 任务重试（移回 queue/）
DELETE /api/items/<id>           ← 移入回收站（trash/），30 天内可恢复
GET    /api/trash                ← 回收站列表（含剩余天数）
POST   /api/trash/<id>/restore   ← 从回收站恢复
DELETE /api/trash/<id>           ← 彻底删除（真的删正文，写 gone/ 日志）
DELETE /api/trash                ← 清空回收站
```

**没有"确认清理"接口**（决策 2）。拉走就只是标记，删除由**自动机制**触发。

**`done/` 里条目的删除规则**（§11.1 完整清单）：

| 触发 | 条件 | 删谁 |
|---|---|---|
| **环形上限** | 已拉走超过 200 条 | 最旧的**已拉走**条目 |
| 磁盘兜底 | 水位 > 85% | 先删最旧的**已拉走**条目，不够再删最旧的**未拉走**条目（§11.3） |

> **没有"超期兜底"这一行**（决策 12）——**删不删只看数量，不看时间**。一条你三个月前投进去、一直没拉走的链接，**会一直留着**。这不是 bug，是你的决定：宁可服务器上多留几条（一条几 KB），也不要"时间到了就悄悄把你没拉走的东西删掉"。

**`DELETE` 的语义**：手动删一条 = 移进 `trash/`，正文不删、可恢复。在回收站里再删才是彻底删除。

> **回收站保留 30 天**（`[limits] trash_keep_days`，默认 30）：`maintain.py` 每天把 `trash/` 里超过 30 天的条目彻底删掉。彻底删除时（无论手动还是超期）才写 gone 日志——§4.4 的保险针对的是"真的没了"的那一刻。
>
> `DELETE` 一个端点管两个目录：不用区分 `done/` 还是 `failed/`——**看 id 在哪个目录里就行**（`done/<id>.md` 还是 `failed/<id>.md`）。sidecar 记下 `original_state` 和 `pulled`，恢复时原样搬回去。
>
> **不再要求 `?force=1`**：待拉取 / 已拉走 / 失败全部都能直接删除，删错了从回收站恢复。
>
> **彻底删除的顺序和环形上限一样：先写 gone 日志，再删正文**（§11.5）。
>
> **`POST /api/items/<id>/retry` 不删文件**：它把 `failed/<id>.md` 移回 `queue/<id>.url`（URL 从失败说明的 `source` 字段读回）。**这一条别写错——retry 是"搬回去重试"，不是"删掉重来"。**
>
> **retry 保留原来的 id 和 `created`**（决策 15）——重试的是**同一条提交**，不是新的一条。所以：
>
> | | 重试前 | 点了【重试】后 | 抓取成功后 |
> |---|---|---|---|
> | id | `20261201-160033-c1d8` | **不变** | **不变** |
> | `created` | `2026-12-01T16:00:33+08:00` | **不变**（= 首次提交时间） | **不变** |
> | 所在目录 | `failed/` | **`queue/`**（等后台线程） | `done/` |
>
> **中间那一步是 `queue/` 不是 `done/`**——retry 只是把 URL 搬回队列，**实际抓取要等后台线程下一轮**（§8.1，3 秒轮询一次）。点完 retry 的瞬间不会马上变成 `done/`，别以为没生效。
>
> **为什么不发新 id**：id 的时间前缀是**排序键**（§7.2 的列表顺序靠它），`created` 是**首次提交时间**。两个都保持原样，这条在列表里就还排在它原来的位置——**语义一致**（"12 月 1 号交的那条，今天补抓成功了"）。发新 id 反而会让"提交时间"和"抓取成功时间"混成一件事。
>
> **顺带解决了一个坑**：id 不变 ⇒ `done/_index.tsv` 里的记录、`.pulled` 标记的语义都不用变；本地脚本那边也**不会看到重复 id**。

### 7.6 md 上传（已实现）

```
POST /api/uploads
Content-Type: multipart/form-data
字段: files（可重复，多文件）

→ {
    accepted:   [{index, id, title, filename, format, size}],
    duplicated: [{index, id, filename}],
    rejected:   [{index, filename, reason}]
  }
```

- 当前接受 `.md` / `.markdown` / `.zip`；rar/7z/tar 留扩展位但未开放。md 按扩展名 + 全文 UTF-8 解码 + NUL/控制字符嗅探判断，拒绝二进制。
- `reason` 稳定枚举：`unsupported_type`（扩展名）/ `too_large` / `empty` / `invalid_encoding` / `not_text` / `io_error`；zip 另有 `archive_invalid` / `archive_encrypted` / `archive_too_many_files` / `archive_too_large` / `archive_empty` / `archive_unsafe_path`。
- 请求级限制：`upload_max_bytes=10MiB`（单文件）、`upload_max_files=20`、`upload_max_total_bytes=40MiB`；`upload_max_items=500` 是保留上限（§11）。
- 原始文件：`data/uploads/<id>.<ext>`；处理稿：`done/<id>.md`；零字节状态标记：`done/<id>.upload`。
- ZIP 额外存 `data/archives/<id>/manifest.json` + `data/archives/<id>/files/<index>`；磁盘路径只用索引，展示名只进 manifest，物理上消除 zip-slip。`done/<id>.md` 记 `format=zip`、`entries`、`engine=upload:zip`，`sha256` 是整包原始字节哈希（整包去重）。
- ZIP 安全边界：加密拒绝；绝对路径/盘符/`..`/NUL/深度超限拒绝；目录、`__MACOSX`、`.DS_Store` 跳过；先看 `ZipInfo.file_size` 再流式解压二次计数；超限回滚。配置项 `archive_max_files=200`、`archive_max_uncompressed_bytes=100MiB`、`archive_max_entry_bytes=20MiB`、`archive_max_path_depth=20`。
- `done/<id>.upload` 只是内部识别标记（保留上限/回收站/清理用）；**对外状态与链接完全一致**：未拉走 `done`（待拉取），有 `.pulled` 则 `pulled`（已拉取）。上传 md/zip 正常参与 sync 拉取。
- 标题优先级：自带 front-matter `title` > 正文第一个 H1（ATX 或 Setext）> 文件名；标题截断 300 字符。自带 front-matter 只采纳 `title` / `tags`，`created` 用上传时间，其它自定义字段不保留；`engine="upload:md"`。
- 正文取自带 front-matter 之后的内容；但只有闭合块里至少出现一个已知字段才认作 front-matter，正文水平线块不会被吞掉。
- 去重：`body` 的 sha256 比对 `done/` 全部条目（跨 URL/上传），同批内也去重。
- 删除/恢复/彻底删除/清空回收站同步移动 md、raw、`.upload` 标记；不留孤儿。
- `GET /api/items/<id>/file` 返回原始字节；md 内联，非 md 只有白名单（pdf/图片）允许 inline，其余强制 attachment。PDF 尚未接受，放开顺序见 `deploy/idea.conf` 注释。
- ZIP 条目：`GET /api/items/<id>/entries` 返回 `{archive:{id,filename,size,entries}, items:[{index,name,size,is_md,mime}]}`；`GET /api/items/<id>/file?entry=<index>` 预览/下载单条目（非 md 未 dl → 415，前端显示“该格式不支持预览，可下载”）；不带 entry 的 `?dl=1` 下载整个原始 zip。
- 上传件也进入 sync：`state=done` 会包含上传 md/zip，脚本拉走后照常 `POST /pulled`；`origin/format` 只是元数据，脚本不依赖它们做分支。
- CSRF：应用层中间件拒绝 `Sec-Fetch-Site` 非 `same-origin/none` 或 `Origin` 与 Host 不一致的写请求（§12）。

### 7.7 运维

```
GET  /api/health
→ {"status":"ok","queue":0,"done":3,"pulled":2,"failed":1,
    "disk_pct":12,"mem_mb":143,
    "tls_days_left":42}          # ← 证书剩余天数，见 §16

GET  /api/stats
→ 各目录文件数、最早/最晚时间、总字数
```

因为**数据量小、目录即状态**，这两个接口实现都是几行 `os.listdir` 加计数。

---

## 8. 抓取与兜底

### 8.1 后台线程

单个后台线程，3 秒轮询一次 `queue/`：

```
loop:
    files = listdir('queue/')
    if not files:
        sleep(3); continue
    for f in files[:1]:              # 一轮只处理一条，串行
        url = read(f)                # queue 里是裸 URL
        try:
            result = extract(url)    # ← 适配器优先，失败降级 trafilatura（§6.4）
            md     = to_markdown(result)
            write_done(f, md)
        except Exception as e:
            move_to_failed(f, e)
        finally:
            reset_caches()           # ← 必须，释放 trafilatura 缓存

    sleep(2)
```

**为什么串行**：每天 2 条，串行反而是优点——内存峰值只有一份，2G 机器永远不会被并发打爆。而且失败重试天然不会雪崩。

**`extract(url)` 的内部逻辑**（对应 §6.4 的三级降级链）：

```python
def extract(url):
    # Level 1: 适配器
    for ad in ADAPTERS:
        if ad.match(url):
            r = ad.extract(url)          # 适配器自带重试（豆包要 4 次）
            if r.messages:
                return r
            break                        # 匹配了就只走这个适配器，不继续试别的站

    # Level 2/3: 通用引擎
    html = fetch_url(url)
    md = extract_md(html, url)           # favor_precision=True
    if not md or len(md) < 100:
        md = extract_md(html, url, favor_recall=True)   # Level 3
    if not md or len(md) < 100:
        raise ExtractionEmpty("trafilatura 返回 0 字符")
    return Result(title=..., messages=..., engine="fetch:trafilatura")
```

### 8.2 抓取健壮性

| 项 | 做法 |
|---|---|
| **SSRF 防护** | 抓之前 DNS 解析校验 IP，拒绝私有网段 / 127 / 169.254 / 云 metadata；重定向逐跳校验 |
| 协议 | 只允许 http/https |
| 超时 | 连接 5s，读取 15s，总 20s |
| 大小 | 响应体上限 5 MB |
| **UA** | **固定 Chrome UA**（Firefox 121 和 trafilatura 默认 UA 在豆包上拿不到正文，§6.6.1） |
| 重试 | 适配器自带（豆包最多 4 次，实测平均 1.70 次成功）；trafilatura 路径失败自动重试 1 次（换 UA） |
| 失败原因 | 写进 `failed/<id>.md` 的正文位置，列表页可读 |
| 日志 | `logs/app.log`，每任务一行 JSON |

> **SSRF 的版本要求**：trafilatura 的 `SSRF_PROTECTION` 参数是 **2.3.0 才引入**的。更早的版本**没有这个参数**，写了就抛 `TypeError`。所以 §14.2 钉的是 `>=2.3,<3`——**下界不是随手写的**，它就是 `SSRF_PROTECTION` 的引入版本。

```python
# 推荐钉死
trafilatura>=2.3,<3
```

### 8.3 失败的可读性

`failed/` 里的文件不是空文件，而是能读的说明：

```markdown
---
id: "20261201-160033-c1d8"
title: "抓取失败"
source: "https://www.doubao.com/thread/abc123"
domain: "doubao.com"
created: "2026-12-01T16:00:33+08:00"
error: "extraction_empty"
detail: "豆包适配器重试 4 次均未取到正文（服务端随机 A/B），且 trafilatura 兜底返回 0 字符"
---

# 抓取失败

**原因**：extraction_empty
**详情**：豆包适配器重试 4 次均未取到正文（服务端随机 A/B），且 trafilatura 兜底返回 0 字符
**原始地址**：https://www.doubao.com/thread/abc123

建议稍后点【重试】——豆包是概率性失败，重试通常能成功。
```

> **失败条目也要写 `title` 和 `domain`**：§7.2 的列表响应里每条都有 `title` / `domain`，§9.2 的列表项也显示它们——**失败条目在列表里同样要显示域名**（不然一排红条看不出是哪个站挂的）。写失败文件时**从 `source` 里取域名**（`urlparse().netloc`，标准库），零成本。`tags` 留空数组（没有正文，打不了标），`words` 留 0。

这样你在列表里点开失败项，能直接看到为什么失败、该怎么办。

> **失败文案要按失败原因分级**。不同原因的建议动作完全不同，文案必须区分，否则你只会看到一堆无用的"请重试"。本方案覆盖的 4 个站里，实际会遇到的是三种：
>
> | 原因 | 文案方向 | 出现在哪 |
> |---|---|---|
> | 豆包 SSR 随机失败 | "等会儿再试就好"（重试通常能成功） | 已实测（§6.6.1） |
> | 通用网页抓空 / 站点改版 | "该站需要更新适配器" | §6.7 |
> | 链接本身失效（404 / 已删除） | "这个链接已经没了，不用重试" | 需要适配器能识别 HTTP 状态码 |

---

## 9. 在线浏览页

> **前端原型已经写好了**：`static/` 目录下的 `index.html` / `app.css` / `app.js` / `marked.min.js` / `purify.min.js` 就是这一章的**完整实现**（约 47 KB，不含两个库）。
>
> - `demo.html` + `demo-data.js` = **本地演示版**（假数据，双击 `本地预览.bat` 就能看，不用起服务器）。**决策 16：这三个文件先不用管**——它们**不上服务器**、不进 bundle、不影响部署，只是本地看效果用的
> - `index.html` = **真版**（打真接口）
>
> **接口路径、状态徽标、分页参数、下载按钮、标签弹层、词表弹层、失败条目的【重试】【删除】——全部按 §7 的契约写**，实现时直接照抄原型即可。**本节下面写的是"为什么这么设计"，代码细节看原型更准。**

### 9.1 布局

```
┌────────────────────┬──────────────────────────────────────┐
│ 提交框              │                    [下载 md] ← 正文区右上角 │
│ ┌────────────────┐ │   关于产品冷启动的一些想法             │
│ │ 粘贴链接...     │ │   ─────────────────────────────────   │
│ │                │ │   doubao.com · 2026-12-01 14:30       │
│ └────────────────┘ │   AI  设计                             │
│ [ 提交 ]            │                                       │
│                    │   正文渲染区……                        │
│                    │                                       │
│ ┌────────────────┐ │   正文渲染区……                        │
│ │ 关于产品冷启动  │ │                                       │
│ │  doubao.com     │ │                                       │
│ │  12-01 14:30    │ │                                       │
│ │  AI 设计 ✎      │ │                                       │
│ │  [已拉走]       │ │                                       │
│ └────────────────┘ │                                       │
│ ┌────────────────┐ │                                       │
│ │ 某篇博客        │ │                                       │
│ │  example.com    │ │                                       │
│ │  11-30 10:15    │ │                                       │
│ │  编程 ✎         │ │                                       │
│ │  [待拉取]       │ │                                       │
│ └────────────────┘ │                                       │
│ ┌────────────────┐ │                                       │
│ │ 抓取失败        │ │                                       │
│ │  doubao.com     │ │                                       │
│ │  12-01 16:00    │ │                                       │
│ │  [重试] [删除]  │ │  ← 失败条目给动作按钮，不给铅笔（没标签可改）│
│ │  [失败]         │ │                                       │
│ └────────────────┘ │                                       │
│                    │                                       │
│  [第 1/2 页] ◀ ▶   │                                       │
└────────────────────┴──────────────────────────────────────┘
```

**三个要点**：

| 要点 | 说明 |
|---|---|
| **下载按钮在正文区右上角**（决策 5） | 不是在列表项上，也不是在顶部工具栏——你点开一篇正文，鼠标正好在右上角，按钮就在那里。**不占列表项的宽度** |
| **已拉走的条目照常显示**（决策 2） | 列表里能看到，标灰"已拉走"。服务器上留着正文，可回看、可改标签 |
| **分页在左下角** | 每页最多 200 条（决策 4），默认按时间倒序，最新在上 |

### 9.2 列表项显示什么

每一条显示五行信息，回答你"知道哪个链接是什么时候的什么东西"：

| 位置 | 内容 | 作用 |
|---|---|---|
| 第 1 行 | 标题（截断 48 字）+ 悬停出现小铅笔 ✎ | **知道是什么**；✎ 可改标题（§9.3.2） |
| 第 2 行 | 来源域名 | 知道从哪个站来的 |
| 第 3 行 | 提交时间 `MM-DD HH:MM` | **知道什么时候** |
| 第 4 行 | 标签 chips + 铅笔图标 | 分类，可点开编辑。**自动打标产出，可为空**（§5.4 / 决策 18） |
| 右侧 | 状态徽标 | `待拉取` 绿 / `已拉走` 深灰 / `失败` 红 |

**点标题** → 新标签页打开原始 URL（跳转）。
**点第 1 行的小铅笔 ✎** → 行内改标题（§9.3.2）。**点标题文字 ≠ 点铅笔**：前者跳原网页，后者编辑，互不冲突。
**点卡片其他区域** → 右侧渲染 md 正文

**失败条目多两个按钮**：**【重试】**（`POST /api/items/<id>/retry`，移回队列）和**【删除】**（`DELETE /api/items/<id>`，移入回收站）——§2.1 承诺的"可重试、可删除"。失败条目**没有正文**，所以**不给铅笔图标**（没标签可改）。

**批量删除**：工具栏点【批量】进入勾选模式，每条前面出现复选框；可【全选】或逐条勾选，点【移入回收站】→ **确认弹框** → 逐条 `DELETE /api/items/<id>` 移入回收站。点【取消】或切换筛选会退出勾选模式（翻页/刷新后只保留仍在当前页的勾选）。

**回收站里同样支持批量**：每条前有复选框 + 【全选】+ 已选计数，可【批量恢复】或【批量彻底删除】，操作前都弹框确认。

**排序**：**时间倒序，最新在上**（决策 4）。这正是文件名 `YYYYMMDD-HHMMSS-xxxx` 的自然顺序，`sorted(reverse=True)` 直接给出，**零成本**（§7.2）。

**分页**：**每页最多 200 条**（决策 4）。接口默认 `limit=200`，`offset` 翻页。

### 9.3 标签编辑 / 标题编辑

#### 9.3.1 标签

标签**默认是自动生成的草稿**（§5.4），不保证全对，**也允许为空**（决策 18）。

点标签行的铅笔 → **弹层**里变成输入框 → 逗号分隔 → 回车或点【保存】→ `PATCH /tags` → 立刻更新。

> **为什么用弹层而不是行内编辑**：§9.1 的布局图里标签是**一行 chips**，行内编辑要塞一个输入框进 flex 行里，宽度算不准、焦点还会把整行撑开。**弹层（一个 `<input>` + 【保存】【取消】两个按钮）是几十行代码的事**。单人使用，弹层完全够用。

**手改之后就不再被自动重算覆盖**。做法：front-matter 加一个 `tags_manual: true` 字段，改标签时置 true，打标器看到它就跳过这条。

> 这个字段是必需的——自动打标器产出的标签**可能和手改的相同**，所以不能靠"`tags` 非空 = 人工填过"来判断。多一个布尔字段，成本可忽略。

不做标签库、不做自动补全、不做标签过滤（量太小，用不上）。真要找东西，浏览器 `Ctrl+F` 比什么都快。

**清空 = 留空**（决策 18）：编辑框里删空并保存 → `tags: []`、`tags_manual: true`，**保持为空，不重跑打标器**。想恢复自动标签，手动重抓即可；不做"一键清空回自动"。

#### 9.3.2 标题

**左侧列表里那行名字是「标题（title）」，不是标签**——这两个容易混淆，明确一下：

| | 标题 title | 标签 tags |
|---|---|---|
| 是什么 | 这一条**叫什么**（名字） | 这一条**属于哪些领域**（分类） |
| 每条几个 | 恰好 1 个 | 0~多个（**可为空**） |
| 谁生成 | 抓取时按 §5.2.3 生成 | 自动打标（§5.4），草稿 |
| 怎么改 | 改标题（见下） | 改标签（§9.3.1） |
| 影响 | 列表/阅读区显示 | 分类/筛选 |

**标题编辑（决策 19）**：标题**必须可手动修改**。

- 位置：左侧列表项的标题行，悬停出现小铅笔（✎）；或阅读区大标题旁也放一个 ✎。**点标题文字仍是"打开原网页"**（§9.4.2），点铅笔才进入编辑——两者不冲突。
- 交互：点铅笔 → 标题行变成输入框（预填当前标题）→ 回车/失焦保存、Esc 取消 → `PATCH /title` → 列表立即更新。
- 规则：只改 front-matter 的 `title`，**不动正文**（§7.4）；标题可为空，空则显示"(无标题)"；**不影响 `sha256`、不影响文件名**（文件名永远是服务器 id，§10.4）。

### 9.4 markdown 渲染

用 **marked.js（实测 18.4.0 版 UMD 构建约 57 KB）**，一个 `<script>` 标签，不构建、不 npm：

```html
<script src="/marked.min.js"></script>
<script src="/purify.min.js"></script>
<script>
  document.getElementById('view').innerHTML = DOMPurify.sanitize(marked.parse(mdText));
</script>
```

**这两个文件必须落地为本地静态文件**：从 npm 的发布产物直接取

- `marked@18.4.0` → `lib/marked.umd.js`（UMD 构建，浏览器直接可用；包里**没有** `marked.min.js` 这个文件名——18.x 只发布 UMD/ESM 两种构建，取 `lib/marked.umd.js` 后按上面 `<script src>` 的名字改名存放）
- `dompurify@3.5.0` → `dist/purify.min.js`（实测 30 KB）

**禁止 CDN 引用**。理由：① 你明确要求支持离线，服务器不依赖外网——引用 CDN 意味着浏览器每次打开页面都要连 jsdelivr，**离线内网里页面直接白屏**；② CDN 被墙/被劫持时你的页面静默变砖或被注入。两个文件合计约 87 KB，放 `/srv/idea/static/` 一次性 vendored，之后**版本升级靠重新下载文件**，不自动。

> **文件名说明**：§14.1 的 `static/` 目录里是 `marked.min.js` / `purify.min.js`——这是**存盘名**（你自己定的 URL），不是下载时的原名。下载后校验 sha256 再改名（命令见 §14.7）。

> **路径说明**：静态文件挂在 nginx 的 `root /srv/idea/static` 下，所以**引用路径不带 `/static` 前缀**——`/marked.min.js` 直接对应 `/srv/idea/static/marked.min.js`。若写成 `/static/marked.min.js`，nginx 会去找 `/srv/idea/static/static/marked.min.js`（404）。

配一段极简 CSS（约 30 行）让正文可读即可。**不引入代码高亮**：你的内容以文字思路为主，代码块用等宽字体足够，highlight.js 又多 100KB。

**XSS 注意**：markdown 来自第三方网页，渲染进 `innerHTML` 有风险。用 `DOMPurify`（实测 30 KB）过一遍，或者只保留白名单标签。这是唯一必须做的安全处理。

#### 9.4.1 阅读模式 / 源码模式切换（已实现）

右侧阅读区顶部提供 **`阅读 | 源码`** 两档切换，外加一个 **复制** 按钮：

| 控件 | 行为 |
|---|---|
| 阅读 | `DOMPurify.sanitize(marked.parse(body))` 渲染成排版（默认） |
| 源码 | 把原始 markdown 塞进 `<pre class="md-source">`，等宽显示、原文不改 |
| 复制 | 复制**完整 md（含 front-matter）**，走 `navigator.clipboard` + `execCommand` 兜底 |

**为什么不做重型方案**：这是**只读浏览**，不是编辑。`markdown-it` 更重、Monaco/CodeMirror 是编辑器（数 MB），都不划算。真正的"稳定开源方案"就是现有的 **marked + DOMPurify（87 KB，离线）**，切换逻辑 0 新增依赖、约 30 行。

> 源码模式**不做语法高亮**（与 §9.4 一致）。要加的话 Prism 约 30 KB 可选，但非必需。

#### 9.4.2 左侧点击的两种跳转（§9.2 的具体化）

| 点哪里 | 发生什么 |
|---|---|
| **标题** | 新标签页打开**原始 URL**（`<a target="_blank" rel="noopener">`，标题旁有外链小图标） |
| **卡片其他区域** | 右侧渲染该条 md 正文 |
| 正文区「原文」按钮 | 同上，打开原始 URL（阅读时顺手点） |

> 标题做成外链的关键是**点击事件里 `closest(".item-link")` 直接 return**，把导航交给浏览器，不让它顺带触发"打开正文"。两者互不干扰。

#### 9.4.3 文档目录（TOC）

md 纸张**左侧常驻一列目录**（`列表 | 目录 | 纸张` 三栏），随滚动高亮当前章节。

| 项 | 做法 |
|---|---|
| 锚点 | marked 18 **不再自动给标题加 id**，自建 slug（去重），写到 `h1/h2/h3` 上 |
| 目录树 | 遍历正文 `h1/h2/h3`，按层级缩进生成列表；点击 `scrollTo` 到标题（留出吸顶头部高度） |
| 滚动高亮 | 监听 `.viewer` 滚动，取"顶部已滚过"的最后一个标题高亮 |
| 显隐 | 目录右侧一个小圆钮隐藏；隐藏后纸张头部出现「目录」按钮恢复；偏好存 `localStorage` |
| 显示条件 | 仅**阅读模式**、且标题 **≥2** 时显示；**源码模式隐藏**；视口 **< 1100px 隐藏**（窄屏不挤） |
| AI 对话 | **排除 `## 我` / `## AI` 角色标题**（那是对话轮次，不是章节） |

> **零依赖自实现**（约 70 行），不用 `tocbot`（~10KB）。理由同 §9.5：守住"离线、零新依赖、87KB 前端体积"。将来想换 tocbot 也只是替换 `buildToc()` 一个函数。

### 9.5 前端技术选型

**纯静态 HTML + 原生 JS，不构建、不装 npm。** 理由：

- 单人使用，不装 npm、不构建、没有 node_modules
- 改一行刷新就生效，不用 `npm run dev`
- 两个 JS 库合计约 87 KB（marked 57 KB + DOMPurify 30 KB，实测 18.4.0 / 3.5.0），**本地文件、不走 CDN，离线可用**（§14.7）
- 与 §13 的"不给服务器加负担"一致

**实际是三个文件**（原型已成型，`static/` 里就是这三个）：

| 文件 | 大小 | 作用 |
|---|---|---|
| `index.html` | 9 KB | 页面骨架 + SVG 图标库（内联，无外链） |
| `app.css` | 20 KB | 全部样式（含深色模式、标签配色、拖拽条） |
| `app.js` | 18 KB | 全部逻辑（提交 / 列表 / 分页 / 渲染 / 标签弹层 / 词表弹层） |

> **为什么拆三个而不是"一个文件"**：`app.css` 20 KB + `app.js` 18 KB 全塞进 HTML 会让骨架文件变成 47 KB，改一行 CSS 要在满屏 minified 样式里找位置。**三个文件、零构建、零依赖**——这已经是最省事的形态了（"一个文件"是早期设想，实际落地时按可维护性拆开了）。
>
> **静态目录最终放这 5 个文件**（§14.1）：`index.html` / `app.css` / `app.js` / `marked.min.js` / `purify.min.js`，外加 `vendor.txt` 记录第三方库来源。**原型目录里的 `demo.html` / `demo-data.js` / `本地预览.bat` 只用于本地演示，不上服务器**。

不选 Vue/React 的原因不是不会，而是**这种规模用框架是净亏损**：构建链、依赖更新、内存占用，换来的只是 200 行模板代码的便利。

### 9.6 词表网页编辑（**已取消，决策 20**）

> **本节作废**：网页上不再有「编辑词表」入口。词表随代码发布（`tagwords.txt` 只读 / 代码内写死），**改词表 = 改文件或改代码后重启**。下面内容仅存档。

**词表文件在服务器上**：`/srv/idea/app/tagwords.txt`，格式 `标签|强词1,强词2|弱词1,弱词2`，一行一个标签（§5.4.3）。

**两条修改路径，写的是同一个文件**：

| 路径 | 怎么做 | 适合 |
|---|---|---|
| **本地直接改文件** | ssh 上去 `vi /srv/idea/app/tagwords.txt`，改完重启 | 改得多、要仔细看 |
| ~~网页编辑~~ | ~~列表页「编辑词表」按钮~~ | **已取消（决策 20）** |

**不冲突**——它们写的是同一个文件，不是两份拷贝。**网页保存 = 覆盖写文件**，所以网页保存后本地再改，本地改完网页刷新就能看到；反之亦然。

**改完立刻生效，不用重启服务**：打标器**每次打标时读文件**（§5.4.3），不缓存到内存。

**已经有的内容不自动重算**：改词表只影响**之后新抓的条目**。已有的 md 里的 tags 不动——要重算得手动删掉重抓，或者加个"按当前词表重算全部"的接口（**本阶段不做**，收益低）。

> **这两件事不矛盾，分清**：词表改完**立刻生效**（下一次打标就用新词表）；但**已经打过标的条目不会回头重算**（没有触发器）。
>
> **没有"一键清空回自动"**（决策 18 取消了这个）：清空标签就是留空。要恢复自动标签，手动重抓该条即可。这样最简单，也不会出现"清空了却又被填回来"的意外。
>
> **为什么不做全量重算**：200 条 × 每条一次打分 = 200 次词表读取 + 打分，几百毫秒的事——**技术上很简单**。但它会**静默改掉你已经手改过的标签**（`tags_manual: true` 的要跳过），一旦跳过逻辑有 bug，你精心调过的标签就全被冲掉了。**收益低、风险不对称，所以不做。**

### 9.7 词表写入的格式校验（**已取消，决策 20**）

> **本节作废**：既然不再有网页写入，就没有"写入前校验"这个环节。词表随代码发布，改错了是开发者的锅（改完重启即可）。下面仅存档。

**这是整个网页编辑功能里唯一不能省的地方。**

词表一坏，**打标器会整体挂掉**——不是打错，是**每一条都打不出标签**（因为词表解析不出来）。标签虽然允许为空（决策 18），但"本该有标签的新内容全部静默变空"仍然是很难立刻发现的故障：列表上标签都空了，第一反应会是"打标器坏了"。

**所以写入前必须校验，校验不过就拒绝写入**：

| 检查项 | 规则 | 拒绝的原因 |
|---|---|---|
| **词表非空** | 至少 1 个非空行 | 空词表 → 所有条目都打不出标签 |
| **每行必须有 3 段** | 按竖线切成恰好 3 段（标签 / 强词 / 弱词） | 段数不对 → 解析器会抛异常 |
| **标签名非空** | 第 1 段不能是空字符串 | 否则会多出一个空标签 |
| **标签名不重复** | 同名标签只允许出现一次 | 重复标签会让打分时被合并两次，等于悄悄改权重 |
| **标签下至少 1 个词** | 强词 + 弱词加起来不能是 0 个 | 一个词都没有的标签**永远打不出来**，等于死行 |

**校验函数 22 行，零新增依赖**（只用 `str.split` 和 `set`）：

```python
def validate_tagwords(text: str) -> list[str]:
    """返回错误信息列表；空列表 = 校验通过"""
    errs = []
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return ["词表为空：所有条目都会打不出标签"]
    seen = set()
    for n, line in enumerate(lines, 1):
        parts = line.split("|")
        if len(parts) != 3:
            errs.append(f"第 {n} 行：应该恰好 3 段（标签|强词|弱词），实际 {len(parts)} 段")
            continue
        label, strong, weak = parts
        label = label.strip()
        if not label:
            errs.append(f"第 {n} 行：标签名为空")
            continue
        if label in seen:
            errs.append(f"第 {n} 行：标签『{label}』重复")
        seen.add(label)
        words = [w for g in (strong, weak) for w in g.split(",") if w.strip()]
        if not words:
            errs.append(f"第 {n} 行：标签『{label}』一个词都没有，永远打不出来")
    return errs
```

> **一条"查非法字符"的规则被去掉了，因为它根本拦不住东西**。原来的写法是"词里不能含 `|` `,` 换行"——但代码是**先 `split("|")` 再 `split(",")`**，所以词里**不可能**还留着 `|` 或 `,`：竖线会让那一行变成 4 段（**被"段数不对"那条规则抓到**），逗号会被当成词的分隔符（**变成两个词，不是错误**）。**实测确认：那条检查是死代码，一行都不会触发。**
>
> 删掉它不是偷懒，是**去掉一条假的安全感**——留着它会让人以为"非法字符已经防住了"。
>
> **换行根本不用查**：`text.splitlines()` 已经把行拆开了，词里不可能有换行。

**这个校验函数跑过了**（本机实测，逐条负例都真的被拦下）：

| 测试 | 输入 | 结果 |
|---|---|---|
| 当前词表 | 真实的 11 个标签、1283 字符 | **0 个错误** ✅ |
| 段数不足 | `AI\|大模型` | 报错：应该恰好 3 段，实际 2 段 ✅ |
| 段数过多 | `AI\|大模型\|LLM\|多` | 报错：实际 4 段 ✅ |
| 空词表 | 空字符串 | 报错：词表为空 ✅ |
| 全空行 | 只有空行和空格 | 报错：词表为空 ✅ |
| 空标签名 | `\|大模型\|LLM` | 报错：标签名为空 ✅ |
| 标签重复 | `AI\|…` 写两遍 | 报错：标签『AI』重复 ✅ |
| 标签无词 | `AI\|\|` | 报错：标签『AI』一个词都没有 ✅ |
| 词含逗号 | `AI\|大模型,含逗号的词\|LLM` | **通过** ✅（逗号就是分隔符，切成两个词是对的） |
| 词含竖线 | `AI\|大模型,含\|竖线\|LLM` | 报错：实际 4 段 ✅（被"段数不对"抓到） |

> **每一行负例都实测跑过，不是推演**。前 8 行证明"五条规则每条都拦得住东西"，最后两行证明"没有误伤"——**合法输入必须通过**，否则校验函数会变成拦路虎。

**写入用"先校验、后原子替换"**：

```python
errs = validate_tagwords(new_text)
if errs:
    return {"ok": False, "errors": errs}      # 400，一条都不写

write_atomic(TAGWORDS, new_text)               # tmp + os.replace（同 §4.3）
```

**`write_atomic` 的原子性很关键**：词表是打标器每次都要读的文件，**不能读到半份**。写一半被读到，打标器会解析失败——和"词表写坏了"是同一个后果。

**再加一道保险：写完自己读回来校验一次**（约 3 行）。如果读回来的内容解析失败（磁盘故障、编码问题），立刻把旧词表换回去并报错。多花 3 行，换掉一个"标签全空但不知道为什么"的夜晚。

> **为什么不做"自动备份 + 一键回滚"**：多一个文件、多一个按钮、多一套状态。**校验 + 原子写 + 写后回读**三道关已经覆盖了实际会发生的故障（手滑写错格式、写到一半被 kill）。真要更安全，服务器上有 `git`——`tagwords.txt` 跟着代码一起 commit，回滚就是 `git checkout`。**这比另做一套备份机制更简单。**

> **校验用 `.strip()`，读词表不用——两件事，别混**。这个校验函数里的 `x.strip()` 只用于**判空**和**查标签名重复**，不影响词表内容。但**真正读词表喂给打标器的那段代码，不要对单个词 `.strip()`**——原型里 `AI` 的强词是 `"AI "` 和 `" AI"`（带空格的变体），strip 掉就变成 `"AI"`，命中范围会变（§14.1 有实测对比表）。校验通过 ≠ 可以放心 strip。

---

## 10. 本地同步脚本

### 10.1 你要的行为

| 需求 | 实现 |
|---|---|
| 脚本拉取，不点下载 | 走 API，跑在 cron / 任务计划 |
| 拉完不自动 git | **只写文件**，git 你手动 push |
| 拉完打标记 | 脚本调 `/pulled`，服务器标灰"已拉走" |
| **服务器上改的标签要能回来** | 第 2 趟比对 `tags`，不一致就覆盖本地（§10.2）——**不新增接口**，用已有的 `state=pulled` |
| **拉下来的进 `ref-data/`** | 作为 **C 类源**（脚本从远端拉下来的 Markdown），按仓库规则入库（§10.3） |
| 鉴权 | Basic Auth：`curl -u "$IDEA_USER:$IDEA_PASS"`（决策 1，§12.2） |
| 落盘文件名 | **服务器 id**（决策 9，§10.4）：`20261201-143022-a3f9.md` |

### 10.2 流程

**两趟**：第 1 趟拉没收到过的，第 2 趟把服务器上改过的标签带回来。

#### 第 1 趟：拉没收到过的

```
GET /api/items?state=done&limit=200&offset=0   ← 只取还没拉走的（分页循环）
  ↓
列表里已带 sha256（§5.2）
  ↓
本地 ref-data/idea/ 里算一遍各文件的 sha256（正文哈希，同一口径）
  ├─ 命中相同 sha256 → 不重下，但仍然调 pulled（见下方"跳过下载 ≠ 跳过报告"）
  └─ 未命中 / 不同  ↓
逐条 GET /api/items/<id>           ← 拿 md 全文
  ↓
写入 ref-data/pull/.tmp-idea/<id>.md
  ↓
比对服务器返回的 sha256 与正文实际哈希（防传输截断）
  ├─ 一致 → 继续
  └─ 不一致 → 记为失败，不调 pulled
  ↓
os.replace 移进 ref-data/idea/<id>.md    ← ① 先落盘
  ↓
POST /api/items/<id>/pulled              ← ② 后报告
  ↓
写日志 ref-data/pull/idea-<时间戳>.log
  ↓
打印汇总：本次新增 N 条，跳过 M 条
```

> #### ⚠️ 顺序不能反：**先落盘，再报告**
>
> `POST /pulled` **必须放在 `os.replace` 之后**。反过来写会开一个**永久丢数据的窗口**：
>
> | 顺序 | 脚本在这两步之间被 kill | 后果 |
> |---|---|---|
> | ❌ 先报告、后落盘 | 服务器已标 `pulled`，本地文件还在 tmp 里 | **这条永久丢了**——服务器认为你收到了（`state=done` 不再返回它），本地 tmp 下次就被清掉，两边都没有 |
> | ✅ 先落盘、后报告 | 服务器没标 `pulled`，本地文件已在 `ref-data/idea/` | **不丢**。下次跑会命中 sha256 → 跳过下载 → 补一次 `pulled`（幂等） |
>
> **一句话**：**报告"我收到了"必须在文件真的到手之后。** 这和"跳过下载 ≠ 跳过报告"是同一个原则的两面——**没拿到文件不报告，拿到了就必须报告**。
>
> **tmp 目录的作用不变**：每条先写进 `pull/.tmp-idea/`，校验通过才 `os.replace` 进正式目录——**正式目录里永远只有完整的文件**，不会有半截残留。

#### 第 2 趟：把服务器上改过的标签带回来

**为什么需要这一趟**：第 1 趟只拉 `state=done`（**没拉走**的）。而"拉走后留在服务器上、可以回看、可以改标签"（决策 2）是本方案的核心价值之一——**但标签改了不同步回来，这个价值就是空的**：本地 `ref-data/idea/` 里还是旧标签，AI 入库时读到的是旧标签。

**根因**：`sha256` 只覆盖**正文**（§5.2），改标签**不改正文**，所以哈希不变 → 脚本以为"本地已经是最新版" → 跳过下载。**标签的变更没有任何信号能传到本地。**

**修法**：不新增字段、不新增接口——**列表接口本来就返回 `tags`**（§7.2 的响应里就有）。第 2 趟拿服务器当前的 `tags` 和本地 md 的 front-matter 比，**不一样就重下覆盖**。

```
GET /api/items?state=pulled&limit=200&offset=0   ← 已拉走但还在服务器上的
  ↓
列表里已带 tags（§7.2 响应字段）
  ↓
逐条读本地 ref-data/idea/<id>.md 的 front-matter，比对 tags
  ├─ 相同（或本地没有这个文件）→ 看本地有没有文件
  │    ├─ 有且标签相同 → 跳过（绝大多数情况）
  │    └─ 本地缺文件 → **补下载**（修复：本地误删 / 拉走时本地写失败）
  └─ 不同 → GET /api/items/<id> → 校验 sha256 → os.replace 覆盖本地
  ↓
⚠️ 这一趟**不调 /pulled**（它已经是 pulled 状态了）
```

**三个要点**：

| 点 | 做法 | 为什么 |
|---|---|---|
| **比对的是 `tags`，不是 `sha256`** | 正文哈希对标签变更**不敏感**（§5.2：哈希只算 front-matter 之后的正文） | 所以必须单独比 `tags`。**但正文永远不会被改**（§2.2：只改标签，不改正文），所以比 `tags` 就**够了**，不需要给整文件再加一个哈希 |
| **覆盖后不调 `/pulled`** | 只 `os.replace` 覆盖本地文件 | 再调一次会在 `done/_index.tsv` 里**多出一行重复记录**（那本清单记的是"拉走"事件，不是"更新"事件） |
| **本地缺文件也补下载** | 本地没有 `ref-data/idea/<id>.md` → 下下来 | 这是**免费的修复机制**：§11.6 说的"服务器说拉走过、本地却没有"，第 2 趟顺手就查了——补回来 |

**比对的实现细节**：两边都是**数组**，要**按集合比**（`set(a) == set(b)`），不能按顺序比。

```python
def same_tags(a, b):
    return set(a or []) == set(b or [])
```

> **为什么要按集合比**：标签的**顺序不代表任何含义**（`["AI","设计"]` 和 `["设计","AI"]` 是同一组标签）。如果按顺序比，会出现"顺序不同 → 误判为变了 → 白白重下一遍"的情况。**标签多打一个少打一个才是真的变了。**

**成本**：第 2 趟只读本地文件的头部（front-matter，400 字节）。**200 个文件 × 0.19 ms ≈ 38 ms**（§18.7 的 open() 实测），可以忽略。它也**不需要新开接口**，只是把 `state=pulled` 这个已经在 §7.2 定义好的参数用起来。

> **第 2 趟通常只有一页**：服务器上的已拉走条目**不会超过 200 条**（环形上限 §11.5 管的就是它们），所以 `limit=200` 一页装得下，**不用翻页**。

> **一条边界**：如果本地文件被**人工改过**（仓库规则本来就不允许手改 `ref-data/` 里的源文件——"源目录只覆盖、不手改"），第 2 趟会用服务器版本**覆盖掉**你的手工改动。这是"服务器是真相源"的正常结果，和第 1 趟的"本地已存在同 id 但 sha256 不同 → 直接覆盖"是同一条规则。

> #### 整批替换的陷阱（**这条和仓库规则有冲突，必须说清楚**）
>
> 仓库 `ref-data/README.md` 要求拉取脚本「**整批原子替换**：先拉到 `ref-data/pull/.tmp-<源名>/`，校验完整体换掉 `<源名>/`」。**这条规则是为了防"半截残留"**——拉取中途失败时，`ref-data/idea/` 里会留下半套文件，看起来和"服务端删了几篇"一模一样。
>
> **但这条规则不能原样照搬到采集站**，原因是本脚本**只拉"还没拉走的"**（`state=done`）：
>
> | 如果照搬"整体换掉 `ref-data/idea/`" | 后果 |
> |---|---|
> | tmp 里只有**本批新拉的** N 条 | 上一批拉走、已标记 pulled 的文件**全部被删掉**——每一轮同步都在清空历史 |
> | 服务器环形上限删掉旧条目后 | 本地对应的文件也**跟着没了**（因为整批替换把"服务器没有的"当成"该删的"） |
>
> **服务器和本地不是"全量镜像"关系**：服务器只保留最近 200 条（§11.5），本地保留全部历史。**用全量镜像的语义去处理，必然出错。**
>
> **本脚本的做法**（同时满足"不产生半截残留"和"不删历史"）：
>
> 1. 新文件**全部**写进 `pull/.tmp-idea/`，一个都不直接落 `ref-data/idea/`——**半截残留只可能出现在 tmp 里**，正式目录始终是完整的
> 2. **每条校验通过后立刻 `os.replace` 移进** `ref-data/idea/`（同分区时是原子操作），**移进去之后才调 `/pulled`**（顺序理由见上方"先落盘，再报告"）
> 3. **本地已有的文件一律不删**——包括"服务器上已经没有了"的（环形上限删掉的、磁盘兜底删掉的）
> 4. **本地已有的文件可以被覆盖**——服务器版本是真相源。第 2 趟（§10.2）发现标签变了，或服务器重抓了同一个 id，都会**覆盖**本地文件。**这和仓库"源目录只覆盖、不手改"的规则同向**
>
> **代价**：本地目录里会**留着**服务器上已删的条目。**这是有意的**——本地是历史档案，服务器只是中转站。
>
> > **和仓库规则的偏差要记账**：仓库 README 那句「删除行要单独看一眼」（`ref-data/README.md`「清单：生成与比对」节）说的是——**服务端故障、拉取半途失败都表现为文件缺失，别当"内容确实下架了"去删 `notes/` 里的条目**。本脚本的"不删"策略和它是**同一个方向**：**文件缺失不作为删除依据**。这一条要在 `LEDGER.md` 的「已知源的情况」里写明：**`idea` 源的"删除"行永远不作为删除依据**。
>
> > **同步记录里也要写清楚**：每批的日志要记「本次新增 N 条 / 跳过 M 条 / 本地目录现有 K 条」，**K 通常远大于 N**（因为历史都在）。看到这个数字就不会以为拉漏了。

> **一个会真的坏掉的坑**：如果"命中相同 sha256 → 整篇跳过，连 GET 都不用发"**之后连 `/pulled` 也一起跳过**，服务器会**永远以为你没收到这条**，条目一直挂在"待拉取"里——直到环形上限或磁盘兜底被清掉，而你其实早就把文件放好了。**服务器上的正文和本地不一致，且你没有任何察觉。**
>
> **正确语义：跳过下载 ≠ 跳过报告。**
>
> ```python
> if local_sha.get(item["id"]) == item["sha256"]:
>     post_pulled(item["id"])      # 不重下，但必须告诉服务器"我已经已经有了"
>     skipped += 1
>     continue
> ```
>
> 这条修正还让 §7.3 的"在线下载"功能自洽：你手动下载后扔进 `ref-data/idea/`，下次脚本跑命中 sha256 → 跳重下、标 pulled。**两条路径不会打架。**
>
> （顺带：落盘文件名必须是 `<id>.md`，和 §10.4「直接用服务器 id」的规则一致。）

> **先在本地比对哈希，再决定要不要下载**：如果流程是「先 GET 全文 → 再比对本地 sha256」，**每条都要完整下载一遍才能决定跳过**，网络白跑。而服务器其实已经存了 `sha256`（§5.2），**列表接口直接带出来**，脚本可以先在本地比对哈希，命中就跳过下载。
>
> 同时补了**下载后的哈希复核**：服务器返回的 `sha256` 与正文实际哈希不符，说明传输被截断或文件损坏，**此时不调 `pulled`**，否则服务器会以为你已收到。
>
> **本地怎么算这个 sha256**：和服务器同一口径——**去掉 front-matter，取剩下的全部正文**再哈希。
>
> ```python
> def body_of(md: str) -> str:
>     # 首个 --- 之后，到下一个单独成行的 --- 之间的全部内容
>     parts = md.split("\n---\n", 1)
>     return parts[1] if len(parts) == 2 else md
>
> sha = hashlib.sha256(body_of(local_md).encode("utf-8")).hexdigest()
> ```
>
> 注意**必须用 `\n`**——Windows 上如果你用 `splitlines()` 再 `join("\n")`，行尾统一成 `\n` 是对的，但**不要用 `split("\n---\n")` 去处理 CRLF 文件**（`\r\n---\r\n` 匹配不上）。最稳的做法：**本地文件统一以 `\n` 写盘**（§5.3 的行尾规则已经保证了这一点）。

### 10.3 拉下来的东西进 `ref-data/`（C 类源）

**最终落点：`M:\idea_center-master`**（决策 3）。**你的最终工作流**：

```
采集站服务器
   ↓  拉取脚本（ref-data/pull/）
M:\idea_center-master\ref-data\<源名>\      ← C 类源：脚本从远端拉下来的 Markdown
   ↓  按仓库规则消化（ref-data/README.md 的五步流程）
M:\idea_center-master\notes\<分类>\         ← 入库成品
   ↓  你手动 git push
GitHub
```

**为什么必须是 C 类源，不能直接扔进 `notes/`**：`ref-data/README.md` 明确把源分成三类，采集站产出的东西**完全符合 C 类的定义**——「脚本从远端拉下来的 Markdown」，增量算法是**清单比对 + 拉取日志**。硬塞进 `notes/` 反而绕过了仓库已有的台账、清单、去重机制。

**这个方案复用了仓库已有的机制，等于白捡**：

| 仓库已有机制 | 采集站怎么用 |
|---|---|
| **C 类清单** `.ledger/<源名>.tsv`（路径+sha256+大小） | 采集站的 md 落盘后**直接生成这份清单**，增量比对白送 |
| **原子替换**（先 `.tmp-` 目录，校验完整体换） | **借它的"先写 tmp"这一半**：新文件全落 `pull/.tmp-idea/`，校验完再移进 `ref-data/idea/`（§10.2「整批替换的陷阱」）。**不借它的"整体换掉"那一半**——本脚本只拉未拉走的条目，整体换会清空本地历史 |
| **拉取日志** `pull/<源名>-<时间戳>.log` | 脚本记录批次号、成功/失败数、每个失败 URL 和状态码 |
| **批次号** = 时间戳 | 服务器返回的 `id` 排序后天然有序，可辅助定位批次 |
| **LEDGER.md 台账** | 加一行源登记：C 类，靠内容指纹+清单，批次号规则 = 拉取日志时间戳 |

**采集站特有的三个对接点**：

1. **源目录名**：建议 `idea/`（对应采集站）。目录名一旦定下**就不改名**（仓库硬约定）。
2. **清单基线**：服务器返回的 `sha256`（正文哈希，§5.2）和仓库清单的 `sha256`（**整个文件字节**的哈希）**口径不同**，不能直接复用。脚本要**自己算一遍文件级 sha256** 生成 `.ledger/idea.tsv`，走仓库给的那段标准脚本（`ref-data/README.md`「清单：生成与比对」）。
3. **日志里要记服务器的 id**（仓库规则明确要求「保留服务端给的标识」）：每条 md 的 front-matter 里有 `id`，日志里也记一份，方便回溯某条是服务器哪一批的。
4. **"修改"行的来源有两个**（不是只有"内容变了"）：① 标签改了（§10.2 第 2 趟覆盖本地文件）；② 服务器上重抓了同一个 id。正文**永远不会被改**（§2.2 只改标签不改正文），所以第 2 趟只需要比对 `tags`。
   > 仓库规则说"源目录只覆盖、不手改"——**第 2 趟正是"覆盖"**，方向一致。本地手改 `ref-data/idea/` 里的文件会在下一次同步时被服务器版本覆盖，**这正是规则想要的结果**（仓库 README 明确说手改源目录会导致"下次清单对不上，白折腾"）。

> **一个必须注意的冲突**：采集站产出的 md **带 front-matter**（`id`/`title`/`source`/`tags`/`engine`/`sha256`），而仓库规则说「从 `ref-data/` 拷进来的原始材料一律不加 front matter」——**但那条规则针对的是"从 ref-data 拷进 notes 的副本"**。采集站的 md 是**源本身**，它就在 `ref-data/idea/` 里，不是被拷进 `notes/` 的材料，所以**保持 front-matter 原样是对的**。
>
> 真正入库时（AI 消化阶段），按仓库规则**原件不加 front matter**——但采集站的 md 是"已转成 md 的源"，按「原文已全部转成 md 的源，只读 md，不读原始格式」处理即可。

### 10.4 落盘位置

```
M:\idea_center-master\
├── notes/              ← 你的成品，脚本永不触碰
│   ├── ideas/  debug/  research/  open-source/  misc/
├── ref-data/           ← 外部同步源
│   ├── README.md       ← 同步规则（已有）
│   ├── LEDGER.md       ← 台账（要新建，加一行 idea 源）
│   ├── .ledger/        ← 清单基线（脚本生成）
│   ├── pull/           ← 拉取脚本、日志、临时目录（脚本放这）
│   └── idea/           ← ←← 采集站拉下来的东西放这里（C 类源）
└── README.md  SYNC.md  .gitignore
```

**采集站产物的最终落点**：`ref-data/idea/`。

**文件名直接用服务器 id**（决策 9）：`20261201-143022-a3f9.md`（= `YYYYMMDD-HHMMSS-<4位hex>`）。

> **为什么不用标题 slug 做文件名**：`<slug>` 是标题生成的，**标题会变**（你在网页上改标题、或者源站改了标题），一旦重名就要加 `.1` 后缀，还要靠文件名反查服务器 id，纯属自找麻烦。
>
> 直接用服务器 id：文件名 = id + `.md`，**一一对应，永不冲突，不用反查**。想看标题就打开文件，标题在 front-matter 第一行。
>
> 如果你想要人类可读的文件名，**在 `notes/` 整理时再改名**——那是你手工做的，不受本脚本约束。

> **入库时仍然要"按仓库规则拆解重写"**，不是原样搬：仓库规则第 4 步是「重写、合并、归类」——新内容按根 README 的规则拆进 `notes/` 对应模块，**不原样搬目录**。采集站给的是**原材料**，AI 消化后进 `notes/<分类>/<条目>/`。
>
> **这也是采集站打标签的价值的落点**：采集站给的 `tags`（自动打的草稿标签）会进 md 的 front-matter，AI 消化时可以直接参考它做分类——但**不照抄**，最终 `notes/` 的 front-matter 规则是「只写 `tags`、`aliases` 两个字段，`tags` 用小写英文」（根 README「front matter」节）。

### 10.5 运行方式

| 系统 | 方式 |
|---|---|
| Windows | 任务计划程序，每天 09:00 / 21:00 |
| Linux / WSL | `0 9,21 * * * M:/idea_center-master/ref-data/pull/idea-pull.sh` |

**脚本放 `ref-data/pull/`**（仓库硬约定：脚本放 `pull/` 不放 `ref-data/` 顶层，避免"哪个目录是数据"变得要靠记）。脚本本身在 `.gitignore` 范围内，**不进仓库、没有版本历史**——改动前自己留备份。

**脚本名用服务器 id 前缀**（决策 9）：`idea-pull.sh`——`idea` 就是这个源的代号（对应 `ref-data/idea/`）。将来有第二个源就叫 `other-pull.sh`，一眼知道拉的是哪个源。

依赖：`curl` + `python3`（Git Bash 自带 curl；用 Python 解析 JSON，不装 jq）。

**鉴权用 Basic Auth**（决策 1）：`curl -u "$IDEA_USER:$IDEA_PASS"`。**用户名密码从本地 `config.ini` 读**（决策 11，§3.1）——脚本不硬编码、不读环境变量、不读 `~/.netrc`，**只有一个配置源**：

```bash
# 本地 ref-data/pull/config.ini（和服务器上的是同一个格式，本地副本）
[site]
base_url = https://idea.flexpal.com.cn
[auth]
username = yourname
password = 换成20位随机串
```

```bash
# 脚本里读它
CFG="$(dirname "$0")/config.ini"
IDEA_USER=$(sed -n 's/^username[[:space:]]*=[[:space:]]*//p' "$CFG" | head -1)
IDEA_PASS=$(sed -n 's/^password[[:space:]]*=[[:space:]]*//p' "$CFG" | head -1)
```

> **`config.ini` 绝对不能进 git**——它里面有明文密码。仓库的 `.gitignore` 必须包含 `ref-data/pull/config.ini`。**Windows 上没有 `chmod`**，靠 `.gitignore` 就够了（这个文件本来就不该进仓库）。
>
> **`sed` 读值有个小坑**：值里含 `#` 或空格时 `sed` 会原样保留（INI 里 `#` 只有在行首才是注释）。**密码建议只用字母数字**，省掉一整类转义问题（§3.1 同一条建议）。

```bash
# ~/.netrc（Linux/WSL）
machine idea.flexpal.com.cn login 你的用户名 password 你的密码
```

> **为什么脚本在 Windows 和 Linux 都能跑**：脚本本身只用 `curl` + `python3`，两个平台都有。但**路径写法不同**（Windows 用 `M:\`，WSL 用 `/mnt/m/`）——所以脚本里**不要硬编码绝对路径**，用**相对路径 + `cd` 到脚本所在目录**：
>
> ```bash
> cd "$(dirname "$0")"          # 永远从脚本自己所在的目录算
> SRC="idea"                    # 源目录名，对应 ref-data/idea/
> ```
>
> 这样同一份脚本在 Windows Git Bash 和 WSL 里都能跑，不用改。

### 10.6 边界情况

| 情况 | 处理 |
|---|---|
| 网络不通 | 立即退出，不调任何写接口 |
| 某条 404（已被删） | 跳过并记录 |
| 本地已存在同 sha256 | 列表阶段就跳过（不 GET 全文），**但仍调 `/pulled`**（§10.2）——否则服务器以为你没收到 |
| sha256 不匹配（下载后复核） | 重下 1 次，仍失败则记录跳过，**不调 pulled** |
| 本地已存在同 id，但 sha256 不同 | 服务器上是更新过的版本 → **直接覆盖**。**不能加 `.1` 后缀**——文件名 = id 是硬约定，加了后缀就破坏与服务器的一一对应，下次 sha256 比对也失效 |
| **本地已存在同 id，且 sha256 相同** | 跳过下载，但**仍要调 `/pulled`**（§10.2「跳过下载 ≠ 跳过报告」） |
| **服务器上标签改了，本地还是旧的** | 第 2 趟比对 `tags` 发现不一致 → **重下覆盖**（§10.2 第 2 趟）。**不调 `/pulled`** |
| **服务器说拉走过，本地却没有这个文件** | 第 2 趟**补下载**（本地误删 / 上次拉走时写失败）——**免费的自愈** |
| **服务器上已经没有这条了**（环形上限 / 磁盘兜底删掉了） | **本地文件保留，不删**。本地是历史档案，不是服务器的镜像（§10.2「整批替换的陷阱」） |
| 条目超过 200 条 | 用 `limit`/`offset` 分页循环取完（§7.2） |
| 服务器 429 / 503 | 指数退避重试（1s / 2s / 4s），仍失败则本次退出，下次 cron 接着来 |
| TLS 证书校验失败 | 脚本用 `curl --cacert` 或系统证书库；**不要**用 `-k` 跳过校验 |

---

## 11. 清理与磁盘

### 11.1 你的要求 vs 实现

你要"极大减轻服务器负担"，所以：

| 时机 | 动作 | 谁做 |
|---|---|---|
| 脚本拉完 | `touch done/<id>.pulled` + 追加一行到 `done/_index.tsv` | 脚本自动 |
| **拉走之后** | **不删**。正文留在服务器上，可回看、可改标签 | — |
| **环形上限触发** | 删最旧的已拉走条目（md + .pulled），写 gone 日志 | 每日 cron |
| `failed/` | 超过**数量上限**（§11.7）时删最旧的 | 每日 cron |
| **磁盘水位 > 85%** | 强制清理：先删最旧的**已拉走**条目，不够再删最旧的**未拉走**条目（唯一会删未拉走正文的场景，§11.3） | 每日 cron |
| **回收站超期** | `trash/` 里删除超过 **30 天**的条目彻底删除（写 gone 日志） | 每日 cron |
| `gone/` 日志 | 按**月**轮转 | 每月 cron |

**没有"你点确认清理"这一步**（决策 2）。删除只由**三个自动机制**触发，全部**按数量、不按时间**：**环形上限 200 条**（主闸门，管 `done/`）、**`failed/` 上限 50 条**（§11.7）、**磁盘水位 > 85%**（紧急兜底）。

> #### ⚠️ **没有"超期 N 天"这条规则**（决策 12）
>
> 原方案里还有两条按时间删的规则："未拉走超过 30 天删正文"和"`failed/` 超过 30 天删"。**它们已被删掉**——**删除只由数量上限控制，不按时间控制**。
>
> | | 按时间删（已废弃） | **按数量删（现在）** |
> |---|---|---|
> | 触发条件 | 放够 N 天 | 数量超过上限 |
> | 删的是谁 | **时间最老的**（不管你收没收） | **数量超出的那部分**（按上限口径挑） |
> | 后果 | 你 3 月投了一条、一直没拉走，4 月它**自己没了**——而你根本不知道它存在过 | 条目留着，直到数量上限把它顶掉 |
> | 数据风险 | **静默丢失**（本地没有、服务器也没了） | 不丢，只是"多留几条" |
> | 配置项 | 两个天数阈值 | 一个数量上限 |
>
> **为什么删掉这条规则**：时间阈值是个**看不见的倒计时**——你投进去的东西在某个你不知道的时刻消失，而"消失"这件事本身没有任何提示（只有 `gone/` 日志里多一行，要主动去翻才看得到）。**数量上限是可见的**：服务器上就是最多 200 条，多了顶掉最旧的，规则一次就记住了。
>
> **代价（诚实说）**：服务器上可能长期留着**一些你从没拉走过的老条目**。它们占空间（一条几 KB，几十条也就几百 KB——见 §11.2）但**不删**。真嫌多，**在网页上点【删除】**（§7.5）或等磁盘兜底，都比"时间到了自动消失"可控。
>
> **磁盘兜底是唯一会删未拉走正文的自动机制**，而它只在**水位 > 85%** 时才触发——那是"机器快满了"的紧急情况，不是日常清理。

### 11.2 稳态占用

**先看单条多大**（实测，见 §18.7）：

| 内容类型 | 单条 md 大小 |
|---|---|
| DeepSeek 分享页 | 2.7 KB |
| 元宝 分享页 | 3.4 KB |
| 豆包 分享页 | 3.9 KB |
| WorkBuddy 分享页 | 4.0 KB |
| 普通网页 | 34.8 KB |
| 长文 | 72 KB |

**再乘以 200 条上限**：

| 场景 | 磁盘占用 |
|---|---|
| 空队列 | < 1 MB（代码 + 静态页） |
| 200 条 AI 分享页（最常见） | **约 0.7 MB** |
| 200 条普通网页 | **约 7 MB** |
| 200 条长文（最坏） | **约 14 MB** |
| `done/_index.tsv`（5000 行实测） | 194 KB |
| `gone/` 日志（一年 730 条） | 约 110 KB |
| **稳态合计** | **< 20 MB** |

**极端情况**：一年 730 条、**一条都不清理**，实测正文总量 **2.5 ~ 24.8 MB**（下限全是 AI 分享页，上限含长文）。40 G 硬盘的 0.06%，毫无压力。

> **别按"平均 200 KB/条"估**——那是没实测时拍的数字，比实测大了 **30 倍**。实测单条正文 **2.7 ~ 72 KB**。这条量级判断直接决定"要不要为省硬盘做清理"，答案是不要（见下一段）。

**结论：清理机制的意义不是省硬盘，而是让服务器"干净"**——你后面要在这台机器上跑别的网站，一个不积累垃圾的服务才好共存。

### 11.3 磁盘保护

即使清理失效，也不能把盘写满（会影响同机其他网站）：

```
水位 < 70%   正常
水位 70-85%  worker 暂停抓取，/health 告警
水位 > 85%   强制清理：先删最旧的已拉走条目，不够再删最旧的未拉走条目
```

**两处检查，共约 15 行代码。**

> **为什么"每日 cron"不够**：每天 2 条的写入量撑不满一整天的水位差，**70-85% 这个窗口如果只有 cron 一个执行点，等于没有拦截**——等 cron 跑的时候早就超过 85% 了。
>
> 修法（两个都做，成本都极低）：
> 1. **worker 每处理一条任务前查一次水位**（`os.statvfs('/srv/idea')`，3 行）。这是最关键的一档——**写入前拦截**，而不是写入后清理。
> 2. **每日 cron 保留**，负责 85% 以上的强制清理和月度轮转。
>
> 顺便：`os.statvfs` 是标准库，不需要额外依赖。

### 11.4 gone/ 日志轮转

```python
# 追加写 gone/2026-12.log
# 每月最后一天检查，保留最近 12 个
```

### 11.5 环形上限 200 条

**规则一句话**：`done/` 里**已拉走**的条目超过 **200 条**时，删掉其中**创建时间最早**的那些，删到 200 条为止。

**判定不要靠数文件**：一次 `os.listdir('done/')` 就能同时拿到全部 `.md` 和 `.pulled`，两个后缀一比对就知道哪些是已拉走的（§7.2 同款做法）。

```python
def enforce_ring_limit(limit=200):
    names = os.listdir(DONE)
    ids   = [n[:-3] for n in names if n.endswith(".md")]
    pulled= {n[:-7] for n in names if n.endswith(".pulled")}

    # 顺手清掉孤儿标记：.pulled 存在但 .md 已经没了（上次删除崩在中间）
    for i in pulled - set(ids):
        os.remove(f"{DONE}/{i}.pulled")

    old   = sorted(i for i in ids if i in pulled)      # id 以 YYYYMMDD-HHMMSS 开头
    for i in old[:max(0, len(old) - limit)]:            # 多出来的从最旧的开始删
        log_gone(f"{GONE}/{YYYY-MM}.log",
                 {"id": i, "title": ..., "source": ..., "goned_at": now_iso()})   # 先记
        os.remove(f"{DONE}/{i}.md")
        os.remove(f"{DONE}/{i}.pulled")
```

**四个设计点，逐个说清为什么**：

| 点 | 决定 | 理由 |
|---|---|---|
| **只删已拉走的** | 未拉走的条目**永不因上限被删** | 没拉走 = 你还没收到，删了就是丢数据。宁可超限也不删它 |
| **顺序按"创建时间"** | 删**最早创建**的，不是最早拉走的 | id 前缀 `YYYYMMDD-HHMMSS` 自带排序键，`sorted()` 直接给出，**零额外成本**。语义也更好："服务器上留着最近创建的 200 条" |
| **不动的部分** | `gone/`、`queue/` 都不参与这个上限；`failed/` 有**自己独立的上限**（§11.7） | 各自有各的清理规则（§11.1） |
| **触发时机** | 每日 cron 检查一次 | 加满 200 条要很久，一天一次足够。上限是兜底，不是实时机制 |

**原子性**：删除是"先写 gone 日志、再删 md、再删 .pulled"三步，不是原子的。**但这没关系**——被删的条目**已经拉走了**，正文在你的 `ref-data/` 里，服务器这边少一条只是少一个副本。中途崩了留下半删状态（md 没了、.pulled 还在）也**无害**：下一轮 `enforce_ring_limit` 会发现 `.pulled` 没有对应 `.md`，顺手清掉即可（代码里那 3 行）。

> **本地那份不会跟着消失**——服务器删条目，**不通知本地**。本地的 `ref-data/idea/<id>.md` 一直在（§10.2「整批替换的陷阱」）。这是有意的：本地是历史档案。

**唯一要保证的是：先写 gone 日志，再删文件。** 顺序反过来的话，崩在中间就会"正文没了、日志也没记"——那才是真的信息丢失。

**实测占用**：200 条上限 × 单条 2.7~72 KB = **0.7 ~ 14 MB**（§11.2）。

### 11.6 `done/_index.tsv`：已拉走清单

**一行一条已拉走条目，追加写**：

```
20261201-143022-a3f9	9f2c1e8a4b7d3f60...	2026-12-02T09:00:00+08:00
```

三列：`id` / `sha256` / `拉走时间`。**制表符分隔**，一行一个。

**它回答两个问题**：

1. **"我到底拉走过什么"**——`.pulled` 空文件只说"这条拉走了"，**清单还记着 sha256 和时间**。就算 md 后来被环形上限删了（gone 日志只留 title/source），**这份清单还在**，能回答"那条 sspai 的文章我到底收没收到"。
2. **"服务器上还有哪些已拉走的条目"**——环形上限删掉 md 之后，`.pulled` 标记也跟着删了，**但清单里的行还在**。所以清单是"已拉走"的**唯一长期记录**。

> **脚本不直接读这个文件**——它在服务器上，同步脚本够不着（除非专门加一个下载端点，**本阶段不做**）。脚本判断"服务器说拉走过、本地却没有"用的是 **`GET /api/items?state=pulled`**（§10.2 第 2 趟）——**同样的信息，走 API 拿**。`_index.tsv` 是**给你自己翻的**（想查历史时 ssh 上去 `cat`），以及给未来可能的端点用。

**为什么不用 `gone/` 日志代替**：两者记的是**不同的事件**——`_index.tsv` 记"**拉走**"，`gone/` 记"**删除**"。一条被拉走但还在服务器上的条目，只在前者里。

**格式的实测数据**（本机 Windows/NTFS 实测）：

| 项 | 实测值 |
|---|---|
| 读 5000 行 | **1.4 ms** |
| 重写 5000 行 | 475 ms |
| 5000 行的文件大小 | **194 KB** |

> **这组数字是"余量证明"，不是"实际用量"**。本方案的清单**没有上限**，理论上会一直追加；但按"每天 2 条"算，一年才 730 行 ≈ 28 KB、读一次不到 0.3 ms。**实测 5000 行都只占 1.4 ms，说明这个格式的读取开销远低于列表页本身的开销**（列表页光一次 listdir + 50 次 open 就要 10 ms 以上，§18.7）。
>
> **重写 475 ms** 说明它是**追加写**而不是频繁重写——只有需要压缩时才重写，而压缩这件事在 §11.5 的环形上限里才发生（每天一次，且清单量小）。

**追加写要防"半行"**：进程在写一半时被 kill，文件末尾会留一行残缺内容。**解析时按制表符数判断，列数不对就跳过这一行**——清单是辅助信息，坏一行不影响主流程（`.pulled` 标记才是状态的真相源）。

### 11.7 `failed/` 的数量上限

`failed/` 里的失败条目**同样不按时间删**（决策 12）——改用**数量上限**：默认 **50 条**（`config.ini` 的 `[limits] failed_limit`）。

```python
def enforce_failed_limit(limit=50):
    ids = sorted(n[:-3] for n in os.listdir(FAILED) if n.endswith(".md"))
    for i in ids[:max(0, len(ids) - limit)]:
        os.remove(f"{FAILED}/{i}.md")          # 失败条目不写 gone 日志：它没正文可索引
```

**三条设计点**：

| 点 | 决定 | 理由 |
|---|---|---|
| **上限 50 条** | 远小于 `done/` 的 200 | 失败条目是**临时状态**，正常情况下很快就被你 retry 或 delete。留 50 条足够你回看 |
| **删最旧的** | 按 id 前缀排序，从头删 | 和环形上限同一套逻辑（`sorted()` 直接给出，零成本） |
| **不写 gone 日志** | 失败条目删除不记索引 | `gone/` 记的是"**扔掉了一条正文**"。失败条目**本来就没有正文**，记它没有信息量，还白占 gone 日志 |

> **为什么 `failed/` 要有上限而不是"永远留着"**：失败条目是**每次提交都可能产生**的。一个总失败的链接（比如对方站点改版了）每提交一次就多一条失败记录，不封顶的话 `failed/` 会慢慢堆成第二个 `done/`。**50 条的数量上限**足够你发现"最近老是有东西抓不到"，又不至于让它无限长。

---

## 12. 访问控制

### 12.1 为什么没有 IP 白名单

你家里是**动态拨号 IP**，白名单会周期性失效，导致自己进不去还要爬服务器改配置。**明确放弃。**

> MAC 地址也不可行：它只在局域网二层可见，请求经公网到达服务器后只剩出口 IP，MAC 早已被剥离。**跨互联网无法按 MAC 做白名单**，这是协议限制。

### 12.2 采用：纯 Basic Auth（决策 1）

```
一层  Nginx Basic Auth      用户名 + 20 位随机密码，挡扫描器
                              页面和 API 都走它（auth_basic 会继承，§13）
```

**应用层一行鉴权代码都不写**——nginx 全部搞定。

> **常见误解：为什么 `static/` 里没有登录页？**
> 因为**登录在 nginx 层，不在前端**。部署后首次访问任何页面/API，浏览器会弹出**原生"需要用户名和密码"对话框**——那个弹窗就是登录页，样式由浏览器决定、不可自定义。本地用 `file://` 或 `python http.server` 直接打开 demo 时**没有 nginx，所以完全不弹**，这是正常的。账号密码来自 `config.ini` 的 `[auth]`（§3.1），由 `deploy.sh` 生成 `/etc/nginx/.htpasswd`。

**Basic Auth 本身就是"用户名 + 密码"登录**：它是 HTTP 标准自带的弹窗机制，浏览器能存密码。所以"用不用用户名密码"和"用不用 Basic Auth"是同一件事。

**为什么不再叠一层 `X-Token`**：当初加它是两个理由，上了 TLS 之后**两个都不成立**：

1. ~~"HTTP 下 Basic 密码明文"~~ → 上了 TLS 就不是明文了。
2. ~~"想让 API 只走脚本、页面只走浏览器，两条路径互不可见"~~ → **单人自用场景，这条没有价值**。你用哪个浏览器访问、用哪个脚本拉取，都是你自己的机器，区分不出"敌我"。

| | 双层（Basic + X-Token） | **纯 Basic Auth（已定）** |
|---|---|---|
| 应用层鉴权代码 | 约 20 行（读 `tokens.txt`、比对 `X-Token`） | **0 行**，全交给 nginx |
| 同步脚本 | `curl -H "X-Token: $(cat ~/.config/idea/token)"` | **`curl -u user:pass`** |
| 吊销"某台设备" | 删 `tokens.txt` 一行 + reload | 删 `.htpasswd` 一行（改密码踢全部） |
| 浏览器存密码 | 存 | 存（HTTPS 之后都行） |
| 需要记住的概念数 | **2**（Basic + Token） | **1** |
| 应用层要读的配置文件 | `tokens.txt` | 无（密码只在 `config.ini`，且**应用层不读**，§3.1） |

**代价（诚实列出）**：

1. **Basic Auth 没有真·登出**。浏览器记住凭据后，关标签页不算登出——要关掉整个浏览器进程才清除。单人场景：**无所谓**。
2. **没有"会话 N 分钟后失效"**。同上。
3. **要强制踢掉所有人**：改 `.htpasswd` 里的密码 + `systemctl reload nginx`。反正你是唯一用户，这等于"改密码"，没有额外成本。

**改动清单**（决策已拍板，以下是落地方式）：

| 改哪 | 怎么改 |
|---|---|
| nginx | `auth_basic` 从 `location /` **移到 server 层**——两个 location 自动继承，不用重复写 |
| 应用代码 | 删掉读 `tokens.txt` + 比对 `X-Token` 的那 20 行 |
| `data/tokens.txt` | **删掉这个文件** |
| 同步脚本 | `curl -H "X-Token: ..."` → `curl -u 'user:pass'`（用户名密码从 `config.ini` 读，§3.1） |
| §7.1 的示例 | 请求头 `X-Token: <device-token>` → `Authorization: Basic ...`（curl 自动加，不用手写） |
| **密码从哪来** | **`config.ini` 的 `[auth]` 段**（决策 11）——`deploy.sh` 读它生成 `.htpasswd`。**应用层不读密码** |

> **`auth_basic` 是会继承的（官方文档确认）**——这一点和 `add_header` **正好相反**，容易记混：
>
> | 指令 | 继承规则 | 出处 |
> |---|---|---|
> | `auth_basic` / `auth_basic_user_file` | ✅ **继承**。context 是 `http, server, location, limit_except`，写在 server 层会**自动传给所有 location** | nginx 官方文档 ngx_http_auth_basic_module |
> | `add_header` | ❌ **不继承**。子层级一旦出现任何一个 `add_header`，父级的**全部**失效 | nginx 官方文档 ngx_http_headers_filter "Inheritance" 节 |
>
> 所以**纯 Basic Auth 方案下，`auth_basic` 写在 server 层就够了，两个 location 都不用重复写**——我一开始想当然以为要重复写，查了官方文档才发现是错的。
>
> **取消继承的显式写法是 `auth_basic off;`**（本方案里不需要用）。

### 12.3 HTTPS 决策（上 TLS）

单人自用、域名不公开、数据敏感度不高——按这三条本来可以不上 TLS。但漏算了一件事：**Basic Auth 的密码在 HTTP 下是明文**。

#### 12.3.1 两种方案对比

| | A. 纯 HTTP | B. **HTTPS（选定）** |
|---|---|---|
| 额外配置量 | 0 | **约 25 行 nginx + certbot** |
| 额外内存 | 0 | **≈ 0.3 MB**（nginx + TLS 库，已在常驻里） |
| 额外磁盘 | 0 | **< 1 MB**（证书） |
| 凭证传输 | **明文** | 加密 |
| 手机访问 | 浏览器会警告"非安全连接" | 无警告，可直接存密码 |
| 浏览器存密码 | Chrome 对 http **不保存**密码 | 存 |
| 证书维护 | 无 | **certbot 自动续期（systemd `certbot.timer`，每天两次，到期前 30 天续）** |
| 依赖 | 无 | 需 80 端口可达 + DNS 解析正确 |

#### 12.3.2 结论：选 B

理由，按权重排：

1. **你提的"天然用户名密码登录很方便"——这正是 HTTP 做不到的**。Chrome 对 http:// 站点**不保存密码**，每次访问都要重输。HTTPS 下浏览器能存、能自动填，手机上尤其明显。这不是安全洁癖，是**每天的实际使用体验**。
2. **成本比想象的低**。Let's Encrypt 证书免费，certbot 续期是它自己管的定时任务（apt 包自带 `certbot.timer`，一行 systemd 配置 + 一个 `certbot.service`）。nginx 加 TLS 不需要额外进程。**总成本 ≈ 25 行配置 + 0.3 MB 内存 + 1 MB 磁盘。**
3. **HTTPS 从"功能必需"变成"凭证保护"**。本来唯一的硬性代价是跨源 POST 必须走 https（跨源 POST 是被浏览器强制要求 https 的），而方案里**没有任何合法场景需要跨源**。现在它是纯收益。
4. **消除一整类风险**：以前有一条"不在公共 WiFi 提交"的规矩——这是要靠你每次自觉遵守的规则。上了 TLS，这条规则直接消失，变成"随便在哪都能用"。

#### 12.3.3 上 TLS 后仍然要做的四件事

HTTPS 保护的是**传输过程**，不保护**服务端本身**。以下照旧：

1. 密码是**长随机串**，不用有意义单词
2. **域名不公开**，不在任何社交平台提及（TLS 不能防扫描器枚举域名）
3. 只开 80（用于证书验证和跳转）/ 443 / 22，**22 改端口 + 密钥登录 + 禁密码**——**本阶段不做**（决策 14：SSH 先不管），但这是上 TLS 后仍要记住的事
4. **改密码就能踢掉所有人**（改 `.htpasswd` + `systemctl reload nginx`）——这是纯 Basic Auth 唯一的"吊销"手段

> **一个诚实的保留**：TLS 挡不住"服务器被入侵后数据被读"。但那本来就不是本方案的防线——你的防线是"**数据不长期停留**"（拉走后只留 200 条）和"**目录里只有你自己**"。

### 12.4 证书签发与自动续期

```bash
# 1) 安装
apt install -y certbot python3-certbot-nginx

# 2) 签发（需 80 端口可达，DNS 已解析到本机）
certbot --nginx -d idea.flexpal.com.cn \
        --agree-tos -m your@mail.com --non-interactive

# 3) 验证自动续期
certbot renew --dry-run
```

> **续期是谁在跑（实测核实过，别搞混）**：Ubuntu 22.04 apt 的 certbot 是 **1.21.0**，这个包**同时**装了两样东西——
>
> - `/lib/systemd/system/certbot.timer`（`OnCalendar=*-*-* 00,12:00:00`，即**每天两次**）→ **真正干活的是它**
> - `/etc/cron.d/certbot` → **在 systemd 系统上是空操作**：那一行开头是 `test -x /usr/bin/certbot -a ! -d /run/systemd/system`，`/run/systemd/system` 存在就直接退出，交给 timer
>
> **所以你要做的只有第 2 步一次。** 验证定时器在跑：
>
> ```bash
> systemctl list-timers certbot.timer     # 应该能看到 NEXT / LAST 两行
> ```
>
> **到期前 30 天自动续**（certbot 1.x 的固定阈值）。**不需要你自己配 cron，也不需要 systemd timer 另装一份**——apt 包装好了。

续期后 nginx 需要 reload——certbot 的 nginx 插件会自动加 `--deploy-hook "systemctl reload nginx"`。若没生效，手动加：

```bash
# /etc/letsencrypt/renewal/idea.flexpal.com.cn.ini 的 [renewal] 段加上
renew_hook = systemctl reload nginx
```

**排查**：如果签发失败，先确认 `sudo ufw allow 80/tcp` 已开、且 DNS 已生效（`dig idea.flexpal.com.cn` 指向本机 IP）。Let's Encrypt 的 HTTP-01 验证**必须**从公网访问 80 端口。

### 12.5 应用层零改动

HTTPS 是**纯 nginx 层的事**，FastAPI 应用**一行都不用改**——它继续监听 `127.0.0.1:8000`，由 nginx 终结 TLS 后转发。

理由：鉴权全部由 nginx 的 `auth_basic` 完成（§12.2），应用层根本没有鉴权逻辑可改；`proxy_set_header X-Real-IP $remote_addr` 依然正确。

> **唯一要注意的**：nginx 要把 Basic 凭据透传给后端的话，需要加 `proxy_set_header Authorization $http_authorization;`（默认 nginx 会把这个头传给后端，但**显式写出来更保险**，尤其是将来某个 location 漏写时会立刻暴露问题）。应用层**不用读它**——它只是被透传，不参与任何判断。

---

## 13. Nginx 配置

```nginx
# /etc/nginx/conf.d/idea.conf
limit_req_zone  $binary_remote_addr zone=api:5m  rate=10r/s;
limit_conn_zone $binary_remote_addr zone=perip:5m;

server {
    listen 80;
    server_name idea.flexpal.com.cn;
    # 只做 ACME 验证 + 跳转
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl http2;
    # ↑ 必须写成 listen 参数形式。独立指令 `http2 on;` 是 nginx 1.25.1 才引入的
    #   （官方文档 ngx_http_v2_module），Ubuntu 22.04 apt 装的是 **1.18.0**，
    #   写 `http2 on;` 会直接 `nginx -t` 报未知指令。
    server_name idea.flexpal.com.cn;

    ssl_certificate     /etc/letsencrypt/live/idea.flexpal.com.cn/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/idea.flexpal.com.cn/privkey.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;

    client_max_body_size 2m;

    limit_conn perip 10;

    # --- 鉴权：纯 Basic Auth，页面和 API 都继承（auth_basic 会继承，§12.2） ---
    auth_basic           "idea";
    auth_basic_user_file /etc/nginx/.htpasswd;

    # --- 页面 ---
    location / {
        root  /srv/idea/static;
        index index.html;

        # ⚠️ 安全头在每个 location 里写全（add_header 不继承，见下方说明）
        add_header Cache-Control            "no-store" always;
        add_header X-Content-Type-Options   nosniff            always;
        add_header X-Frame-Options          DENY               always;
        add_header Referrer-Policy          no-referrer        always;
    }

    # --- API ---
    location /api/ {
        limit_req zone=api burst=30 nodelay;
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_set_header   Authorization     $http_authorization;   # 透传 Basic 凭据
        proxy_read_timeout 30s;

        # ⚠️ 安全头也要在这里重复写一遍
        add_header X-Content-Type-Options   nosniff            always;
        add_header X-Frame-Options          DENY               always;
        add_header Referrer-Policy          no-referrer        always;
    }

    server_tokens off;
}
```

#### 四个必须避开的 nginx 坑

| # | 容易踩的写法 | 实际问题 | 正确做法 |
|---|---|---|---|
| 1 | `auth_basic` 只写在 **`location /`** | **API 侧完全没有鉴权**——脚本不带头也能调 `/api/items`，扫到就能读你的全部正文 | **放在 server 层**，两个 location 自动继承（§12.2 实测过：`auth_basic` 会继承，`add_header` 不会） |
| 2 | `location /` 里有 `add_header Cache-Control`，server 块里也有 `add_header X-Content-Type-Options` | **nginx 的 `add_header` 不继承**：`location /` 一旦自己写了 `add_header`，**父级的所有 `add_header` 全部失效** → 安全头在页面请求上一个都没有 | **每个 location 里把安全头写全**（约 3 行 × 2 处） |
| 3 | `limit_req zone=api burst=10`，且 `rate=3r/s` | **两个问题**：① 同步脚本一次拉 200 条 + 每条一次 GET，**突发量 10 不够**（会返回 503）；② `rate=3r/s` 的**持续速率**也不行——200 条要发 201 个请求，按 3/s 得跑 67 秒，而脚本"每条之间 `sleep 0.2`"意味着**每秒发 5 个请求**，本身就超了 | `rate` 提到 **10r/s**，`burst` 提到 **30**；脚本里每条之间 `sleep 0.2`（5/s）留足余量 |
| 4 | 独立一行 `http2 on;` | **nginx 报未知指令**——`http2` 作为独立指令是 **1.25.1** 才引入的（官方文档 ngx_http_v2_module），Ubuntu 22.04 apt 装的是 **1.18.0** | 写成 listen 参数：`listen 443 ssl http2;`。**1.18.0 的 http2 模块是编进去的**（Debian 的构建参数含 `--with-http_v2_module`），所以 `listen ... http2` 正常工作 |

> **`rate` 和 `burst` 的区别**（常被混为一谈）：`rate` 是**持续速率**（每秒允许几个），`burst` 是**允许的突发排队数**。nginx 的限流是**漏桶**——`rate` 决定桶的出水速度，`burst` 决定桶的容量。请求来得比 `rate` 快就进桶排队，桶满（超过 `burst`）就直接返回 **503**。
>
> 脚本的实际速率是 5/s（`sleep 0.2`），所以 `rate` 必须 ≥ 5。取 10 留一倍余量，`burst=30` 应对开头的集中请求。

> **`add_header` 不继承**这条是 nginx 最常见的坑之一，官方文档专门有"Inheritance"一节。规则很简单：**只要子层级出现任何一个 `add_header`，父层级的就全被丢弃**。所以要么全写，要么用 `include` 片段复用。
>
> ⚠️ **但 `auth_basic` 恰好相反——它是继承的**（官方文档 ngx_http_auth_basic_module：context 为 `http, server, location, limit_except`）。所以本配置里 `auth_basic` **写在 server 层**，两个 location 都自动继承。**如果哪天有人"顺手"把它挪进某个 location，API 侧会静默失去鉴权**——这是本方案里最需要小心的一处。

```bash
htpasswd -c /etc/nginx/.htpasswd 你的用户名
certbot --nginx -d idea.flexpal.com.cn --agree-tos -m your@mail.com --non-interactive
nginx -t && systemctl reload nginx
```

> **用户名密码的唯一源头是 `config.ini`**（决策 11，§3.1）。上面这行 `htpasswd` 是**部署脚本替你敲的**——`deploy.sh` 从 `config.ini` 的 `[auth]` 读出用户名和密码，用 `htpasswd -b`（非交互）生成 `/etc/nginx/.htpasswd`。`.htpasswd` 是 nginx 要求的**哈希格式**，不是第二份配置。

> 同步脚本一次拉多条会连续请求，`rate=10r/s` + `burst=30` 已留余量；脚本里每条之间 `sleep 0.2`（约 5 请求/秒）更稳。
>
> **同步脚本的调用方式**（纯 Basic Auth，决策 1）：`curl -u '你的用户名:密码' ...`。**用户名密码从 `config.ini` 读**（决策 11，§3.1），不硬编码进脚本。也可以用 `~/.netrc`（`chmod 600`），但那样又多一份配置源——**统一放 `config.ini` 更省事**。

#### API 的 CSRF 与 CORS

因为 API **也走 Basic Auth**，且**不返回 CORS 头**：

- **CORS**：nginx **不**加 `Access-Control-Allow-Origin`。浏览器的跨源请求会被拦（预检失败）。**这正是我们要的**——没有任何合法场景需要跨源。
- **CSRF**：除了 Basic Auth + 不返回 CORS 头之外，应用层 `app/main.py` 还有一道中间件：
  - 非 `GET/HEAD/OPTIONS` 请求，若 `Sec-Fetch-Site` 存在且不是 `same-origin` / `none` → 403；
  - 若 `Origin` 存在且其 netloc 与 `Host` 不一致 → 403；
  - 两个头都缺失（curl / TestClient / 旧客户端）时放行，保持命令行可用。
  - 403 返回 `{"detail":"跨站请求被拒绝"}`。应用层仍然零鉴权，鉴权只归 nginx。
- **X-Frame-Options**：普通页面/API 仍是 `DENY`；`/api/items/<id>/file` 单独用 `SAMEORIGIN`，否则同源 iframe 预览 PDF/图片会白屏。

> **一句话**：方案里没有任何合法场景需要跨源，**CORS 这块整个消失了**——这是相对"浏览器回传渲染后 DOM"那套做法最实在的一处减法。
>
> **如果将来真要加跨源功能，CSRF 中间件和 X-Frame-Options 都必须重新评估。**

---

## 14. 部署清单

### 14.1 目录结构

```
/srv/idea/
├── app/
│   ├── main.py          # FastAPI 入口
│   ├── routes.py        # 接口
│   ├── store.py         # 目录读写：queue/done/failed/gone
│   ├── worker.py        # 后台线程
│   ├── maintain.py      # 每日维护（§14.6）
│   ├── convert.py       # 统一 extract()：适配器优先 → trafilatura 兜底
│   ├── frontmatter.py   # front-matter 拼装与解析
│   ├── tagger.py        # 自动打标（§5.4）：词典 + 打分 + 相对筛选
│   ├── tagwords.txt     #   标签词表：标签|强词,强词|弱词,弱词（一行一个）← 也可在网页上改（§9.6）
│   ├── config.ini       #   唯一配置文件（决策 11）：用户名密码、路径、上限值…… chmod 600
│   └── adapters/        # 按站适配器（§6.6）
│       ├── base.py      #   统一骨架 + ExtractResult
│       ├── doubao.py    #   豆包（含重试）
│       ├── deepseek.py  #   DeepSeek
│       ├── yuanbao.py   #   元宝
│       └── workbuddy.py #   WorkBuddy
├── static/
│   ├── index.html         # 单页，左侧列表 + 右侧正文（含内联 SVG 图标库）
│   ├── app.css            # 全部样式（深色模式 / 标签配色 / 拖拽条）
│   ├── app.js             # 全部逻辑（提交 / 列表 / 分页 / 渲染 / 标签弹层 / 词表弹层）
│   ├── marked.min.js      # 57 KB  ← 实为 marked@18.4.0 的 lib/marked.umd.js，改名存盘
│   ├── purify.min.js      # 30 KB   ← dompurify@3.5.0 的 dist/purify.min.js
│   └── vendor.txt         # ← 第三方文件的来源 URL + 版本 + sha256（离线可复核）
├── data/
│   ├── queue/  done/  failed/  gone/
│   └── done/_index.tsv     # 已拉走清单（§11.6）
├── logs/
└── venv/
```

**没有 database 文件，没有 migrations，没有 backup 脚本，没有 `tokens.txt`**（鉴权全交给 nginx 的 Basic Auth，§12.2）。

**只有一个配置文件**：`app/config.ini`（决策 11，§3.1）。所有可调项——用户名、密码、数据目录、环形上限、每页条数、磁盘水位线——**全在里面**。**应用代码里不出现任何硬编码的路径和阈值**；改配置 = 改这一个文件 + `systemctl restart idea`。

**离线部署包里多几个文件**（在你本地，打包时带上服务器）：

```
bundle/
├── deploy.sh            # 一键部署 + 系统加固（§14.4.1）
├── requirements.txt     # 4 个直接依赖（§14.2）——服务器安装时用 -r 指定它
├── config.ini           # 唯一配置（决策 11）——部署时拷到 /srv/idea/app/
├── wheels/              # 35 个 Linux wheel（34 应用 + 1 个 pip，§14.7.1）
├── marked.umd.js        # → 改名成 marked.min.js
├── purify.min.js
└── app/  static/        # 你的代码和页面
```

> **bundle 里的 `wheels/` 和服务器上的 `/srv/idea/offline/wheels/` 是同一份东西的两个位置**：`deploy.sh` 把 bundle 里的 `wheels/` 拷到服务器 `/srv/idea/offline/wheels/`，§14.7.1 / §14.7.2 里所有 `--find-links=/srv/idea/offline/wheels` 指的是**服务器上那个**。`requirements.txt` 同理，拷到 `/srv/idea/offline/requirements.txt`。

`adapters/` 目录**总计约 200 行**（每站 20~40 行）。每加一个新站 = 新增一个文件 + 在 `base.py` 注册，**不改动其他任何代码**。

`tagger.py` 约 **185 行**（原型实测 261 行：两个词表字典 `DOMAIN` + `TYPE` 占 **89 行**，搬进 `tagwords.txt` 后剩 172 行，再加一个约 12 行的读词表函数），**零新增依赖**（只用标准库 `re`，实测原型只有 `import re` 一行）。改词表直接编辑 `tagwords.txt`，**不用改代码、不用重启服务**（每次打标时读文件）。
> **已有可跑原型**：`tagger_proto.py`（打标器完整实现）+ `tagwords.txt`（11 个标签的词表，与本节表格一致）在方案同目录下。原型是**实测用的那份**，不是从零重写的——上面所有准确率数字都由它跑出来。正式实现时把词表部分拆到 `tagwords.txt`、把 `DOMAIN` 硬编码改成读文件即可。
>
> **原型与词表的实测一致性**（本机逐词比对，11 个标签 × 强词/弱词）：**完全一致，零差异**——包括 `AI` 强词里的 `"AI "`（尾随空格）和 `" AI"`（前导空格）这两个变体。
>
> **但这里有个必须照做的实现细节**：读词表时**不要对单个词 `.strip()`**。原型里 `"AI "`（AI 后跟一个空格）匹配的是"AI 后面有空格"，`" AI"`（前导空格）是纯子串匹配；如果读词表时把空格去掉，两个变体都变成 `"AI"`，那么 `"AI编程"`（AI 后直接跟中文）**会突然开始命中**——原型里它**不命中**。实测对比：
>
> | 正文片段 | 原型（保留空格） | 误改成 strip 后 |
> |---|---|---|
> | `这是AI工具` | **0 命中** | 2 命中 |
> | `AI编程` | **0 命中** | 2 命中 |
> | `这个 AI` | 1 命中 | 2 命中 |
> | `用 AI 编程` | 2 命中 | 2 命中 |
>
> 也就是说：**strip 一下，打标结果就变了**，§18.8 的所有指标都不能直接套用。读词表只 `line.split("|")` 和 `group.split(",")`，**整行 trim 一下去掉首尾空白就行，单个词别动**。
>
> §9.7 的校验函数里那个 `.strip()` **只用于判空和查重复**，不影响读词表——这是两件事。

### 14.2 依赖（只有 4 个）

```
# requirements.txt
fastapi==0.115.*
uvicorn[standard]==0.32.*
trafilatura>=2.3,<3
python-multipart==0.0.*
```

> **`trafilatura` 的版本下界不能随手写**：必须 `>=2.3,<3`。两个原因：
> 1. **2.3.0 以下没有 SSRF 防护参数**——`SSRF_PROTECTION` 是 2.3.0 才引入的，在更早的版本上调用会抛 `TypeError`，§8.2 写的防护直接失效。
> 2. 把版本锁死在一个 2023 年的老版本上，后续的解析质量改进全部拿不到。
>
> 所以下界保证 SSRF 参数可用，上界防止 3.x 的破坏性变更。当前实测版本是 **2.4.0**。

`trafilatura` 自带 lxml、httpx、charset-normalizer 等依赖，不用单独列。

> **注意 `httpx` 这条**：trafilatura 自带 lxml、httpx、charset-normalizer 等依赖。但适配器要直接发 HTTP 请求（豆包 / DeepSeek / 元宝 / WorkBuddy 都绕过 trafilatura），所以**你需要一个自己可控的 HTTP 客户端**：
>
> - **推荐**：用 Python 标准库 `urllib.request`（**零新增依赖**）。适配器的请求都很简单（GET/POST + JSON + 自定义 UA），标准库完全够用。
> - 如果想要更顺手的 API（连接池、超时分级、重试钩子），再加 `httpx`——但它已经被 trafilatura 装上了，**加进 requirements.txt 只是把它变成显式依赖**，不增加实际安装量。
>
> **本方案选标准库**，保持"4 个依赖"这个承诺不变。

**离线安装要求**：这 4 个包 + 它们的传递依赖 + `uvicorn[standard]` 的 Linux 侧可选件，实测打成 **34 个 wheel（16.62 MB）**，再加引导用的 `pip` wheel 共 **35 个 / 18.48 MB**，一次性拷上服务器，用 `pip install --no-index` 安装。服务器**不访问 PyPI**。完整命令见 §14.7.1。

> **为什么不干脆去掉 FastAPI**（这是"离线"话题下最省事的减法）：FastAPI + pydantic + starlette 占了 34 个包里的 6 个，但它们**不引入任何编译依赖**（全是 `py3-none-any` 或预编译 wheel）。真正占体积的是 `lxml`（4.94 MB）和 `pydantic_core`（2.16 MB），而 `lxml` 是 `trafilatura` 拉进来的，**去不掉**。所以去掉 FastAPI 只能省约 1 MB，换来的是自己写路由和校验的代码——**不划算，不做**。

**适配器需要的额外能力（标准库即可）**：

| 需求 | 标准库方案 |
|---|---|
| 带自定义 UA 的 GET/POST | `urllib.request.Request` + `urlopen` |
| 超时 | `urlopen(..., timeout=25)` |
| JSON 编解码 | `json` |
| 哈希 | `hashlib` |
| 解析 HTML 属性里的 JSON | `json` + 正则（豆包的 `data-fn-args`）或 `lxml`（已随 trafilatura 装） |
| 磁盘水位 | `os.statvfs` |
| 原子写 | `os.replace` |

**没有新增依赖。**

### 14.3 systemd

```ini
# /etc/systemd/system/idea.service
[Unit]
Description=idea md collector
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=idea
WorkingDirectory=/srv/idea/app
Environment="PYTHONUNBUFFERED=1"
Environment="TZ=Asia/Shanghai"
ExecStart=/srv/idea/venv/bin/uvicorn main:app \
          --host 127.0.0.1 --port 8000 --workers 1 --log-level warning
Restart=always
RestartSec=3

# 资源护栏 —— 后面还要跑别的站，必须限死
MemoryMax=400M
MemoryHigh=300M
CPUQuota=120%
TasksMax=64
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

`MemoryMax=400M` 压得比较紧，因为**这机器你要复用**。就算 trafilatura 泄漏，也只会被重启，不会波及其他站点。

### 14.4 系统初始化

```bash
useradd -r -s /usr/sbin/nologin idea
mkdir -p /srv/idea/{app,static,logs,venv,offline}
mkdir -p /srv/idea/data/{queue,done,failed,gone}
chown -R idea:idea /srv/idea

# Swap（2G 内存必做）
fallocate -l 2G /swapfile && chmod 600 /swapfile
mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
sysctl -w vm.swappiness=10 && echo 'vm.swappiness=10' >> /etc/sysctl.conf

# 防火墙
ufw default deny incoming
ufw allow 80/tcp              # ACME 验证 + 跳转
ufw allow 443/tcp             # HTTPS
ufw allow OpenSSH
ufw enable

timedatectl set-timezone Asia/Shanghai
```

> **`/srv/idea/offline/` 是离线包在服务器上的落点**（§14.1）：`offline/wheels/`（35 个 wheel）、`offline/requirements.txt`。`deploy.sh` 负责把 bundle 里的 `wheels/` 和 `requirements.txt` 拷到这里——**这是 §14.7.1 / §14.7.2 里那些 `--find-links=/srv/idea/offline/wheels` 路径的来源**。
>
> > **这个目录拷完之后就可以删**（占 18.5 MB）。删了不影响运行——`pip install` 已经装完了。留着只是为了"换机重装时不用再拷一遍"，属于可选。
>
> **swap 那三行只在第一次跑时有效**——重复执行会得到 "swapfile already exists" 之类的报错。`deploy.sh` 里要加 `[ -f /swapfile ] || ...` 的判断（幂等性，§14.4.1 末尾）。

### 14.4.1 一键部署脚本（决策 7：连系统加固一起打包）

**决定**：把上面这些初始化步骤**和系统加固一起打包成一个 `deploy.sh`**，而不是每次手工敲。

**打包的范围**（一条不多，一条不少）：

| # | 做什么 | 对应章节 |
|---|---|---|
| 1 | 建 `idea` 用户 + 目录骨架 + 权限 | 本节 |
| 2 | 建 venv + `--no-index` 离线装依赖 | §14.7.1 / §14.7.2 |
| 3 | 拷前端 JS + 校验 sha256 + 写 `vendor.txt` | §14.7.3 |
| 4 | 装 systemd unit + `systemctl enable` | §14.3 |
| 5 | 装 nginx 配置 + `nginx -t` + reload | §13 |
| 6 | **certbot 签发 + 自动续期** | §12.4 |
| 7 | **从 `config.ini` 生成 `.htpasswd`**（`htpasswd -b`，非交互） | §12.2、§3.1 |
| 8 | 装 cron（`maintain.py`） | §14.6 |
| 9 | **系统加固**：ufw 放行 / swap / 时区 | §14.4 |
| 10 | `systemctl restart idea` + `curl /api/health` 自检 | §7.7 |

> **注意第 9 步的范围**：只打包**不会把你锁在门外**的那部分（ufw 放行、swap、时区）。**改 SSH 端口、禁密码登录、禁 root 这三项是手工的**——理由见下方"不打包进去的"。
>
> **而且第 9 步默认不执行**：脚本要显式带 `--harden` 才跑加固段。默认只做"安装"（第 1~8、10 步），你可以先跑一次、确认网站能起来，再单独跑 `./deploy.sh --harden` 做加固——这样万一装依赖失败，**你的防火墙还没被动过**。

**脚本大致长这样**：

```bash
#!/usr/bin/env bash
set -euo pipefail            # 出错即停，绝不带着半成品往下跑
SRC="$(cd "$(dirname "$0")" && pwd)"   # 脚本所在目录（假设脚本和 wheels/ 同级）
OFFLINE=/srv/idea/offline

# ⚠️ 默认只做「安装」段（第 1~8、10 步）。
# 「加固」段（第 9 步：ufw / swap / 时区）**必须显式加 --harden 才跑**，
# 这样你可以先跑一次纯安装、确认网站能起来，再单独跑加固（§14.4.1 的坑 1）。
HARDEN=0
[ "${1:-}" = "--harden" ] && HARDEN=1

# --- 0. 前置检查 ---
[ "$(id -u)" -eq 0 ] || { echo "用 root 跑"; exit 1; }
command -v nginx >/dev/null || { echo "先装 nginx"; exit 1; }
[ -d "$SRC/wheels" ]        || { echo "bundle 里缺 wheels/"; exit 1; }
[ -f "$SRC/requirements.txt" ] || { echo "bundle 里缺 requirements.txt"; exit 1; }
[ -f "$SRC/config.ini" ]     || { echo "bundle 里缺 config.ini"; exit 1; }

# --- 1. 用户 + 目录 ---
echo "==> [1/10] 建用户和目录"
id -u idea >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin idea
mkdir -p /srv/idea/{app,static,logs,venv} "$OFFLINE/wheels"
mkdir -p /srv/idea/data/{queue,done,failed,gone}
chown -R idea:idea /srv/idea

# --- 1b. 唯一配置文件（决策 11）---
install -m 600 -o idea -g idea "$SRC/config.ini" /srv/idea/app/config.ini
echo "    已写入 /srv/idea/app/config.ini（权限 600）"

# --- 1c. 用 config.ini 里的凭据生成 .htpasswd（非交互）---
#      决策 17：用户名密码只写在 config.ini 里，.htpasswd 是它生成出来的哈希文件，不是第二个配置源
CFG_USER=$(sed -n 's/^username[[:space:]]*=[[:space:]]*//p' "$SRC/config.ini" | head -1)
CFG_PASS=$(sed -n 's/^password[[:space:]]*=[[:space:]]*//p' "$SRC/config.ini" | head -1)
[ -n "$CFG_USER" ] && [ -n "$CFG_PASS" ] || { echo "config.ini 里缺 [auth] username/password"; exit 1; }
[ -f /etc/nginx/.htpasswd ] || htpasswd -b /etc/nginx/.htpasswd "$CFG_USER" "$CFG_PASS"
chmod 640 /etc/nginx/.htpasswd && chown root:www-data /etc/nginx/.htpasswd

# --- 2. 离线包落位 + 离线装依赖（§14.7.1 / §14.7.2）---
echo "==> [2/10] 离线安装依赖"
cp -r "$SRC/wheels/." "$OFFLINE/wheels/"   # ⚠️ 带 /. —— 见下方"cp -r 的细节"
cp "$SRC/requirements.txt" "$OFFLINE/"

# 引导：解出 pip 的 wheel，建不带 pip 的 venv，再把 pip 装进去
mkdir -p /tmp/pipkit
python3 -c "import glob,sys,zipfile; zipfile.ZipFile(glob.glob(sys.argv[1])[0]).extractall('/tmp/pipkit')" \
         "$OFFLINE"/wheels/pip-*.whl
python3 -m venv --without-pip /srv/idea/venv
PYTHONPATH=/tmp/pipkit /srv/idea/venv/bin/python -m pip install \
  --no-index --ignore-installed --find-links="$OFFLINE/wheels" pip
/srv/idea/venv/bin/python -m pip install \
  --no-index --find-links="$OFFLINE/wheels" -r "$OFFLINE/requirements.txt"

# --- 3~8 见上表 ---
# 每一步之间 echo "==> [n/10] 正在做什么"，失败会停在那一步

# --- 9. 系统加固（默认不跑，加 --harden 才跑）---
if [ "$HARDEN" -eq 1 ]; then
echo "==> [9/10] 配置 ufw / swap / 时区"
[ -f /swapfile ] || { fallocate -l 2G /swapfile && chmod 600 /swapfile \
                      && mkswap /swapfile && swapon /swapfile \
                      && echo '/swapfile none swap sw 0 0' >> /etc/fstab; }
timedatectl set-timezone Asia/Shanghai
ufw default deny incoming
ufw allow 80/tcp; ufw allow 443/tcp
ufw allow 22/tcp                   # ⚠️ 还没改 SSH 端口时，先放行默认端口
ufw --force enable
# SSH 的 PasswordAuthentication / PermitRootLogin / 端口号 —— 手工改（见下方"不打包进去的"）
else
echo "==> [9/10] 跳过系统加固（加 --harden 才跑）"
fi

# --- 10. 自检 ---
systemctl restart idea
sleep 2
curl -fsS http://127.0.0.1:8000/api/health && echo "部署成功"
```

> **第 2 步里的 `--ignore-installed` 不能省**——少了它，pip 会把 `PYTHONPATH` 里那份当成"已装好"，venv 里实际是空的（§14.7.2 实测）。
>
> **第 2 步用 `-r requirements.txt`**——不能用裸包名。裸包名让 pip 现场解析依赖，离线时它会去找索引（§14.7.1 末）。
>
> **`config.ini` 里的密码是明文**，所以 `install -m 600`（属主 `idea`，其他用户读不到）。`.htpasswd` 是 nginx 要读的，`640 root:www-data` 足够——**不设 644**（那等于把哈希公开给同机任何人）。
>
> **`sed` 读密码那一行有坑**：值里如果含 `#` 或空格，`sed -n 's/^password[[:space:]]*=[[:space:]]*//p'` 会原样保留（INI 里 `#` 只有在行首才是注释，§3.1）——但**建议密码只用字母数字**，省掉一整类转义问题。
>
> **`cp -r` 有个细节**：`cp -r "$SRC/wheels"` 拷到已存在的 `$OFFLINE/wheels/` 会拷成 `wheels/wheels/`。上面脚本里用的是 `cp -r "$SRC/wheels/." "$OFFLINE/wheels/"`（**带 `/.`**）——这是这类脚本最常见的低级 bug。

**三个必须防的坑**：

| # | 坑 | 后果 | 防法 |
|---|---|---|---|
| 1 | **`set -e` 之后某步失败了，但前面已经改了一半系统** | 服务器处于半配置状态 | 脚本**默认只做"安装"段**（可重复执行、幂等）；"加固"段（ufw / swap / 时区）**要显式加 `--harden` 才跑**。改 SSH 端口前必须先开新端口 |
| 2 | **改 SSH 端口时自己把自己锁在外面** | 只能重装系统 | **改端口不写进脚本**，手工做，且**同时保留旧端口**，你确认新端口能连上再关旧的 |
| 3 | **ufw 开了 443 但 certbot 还没签发** | 签发要靠 80 端口做 HTTP-01 验证 | 顺序必须是：**先签证书（80 通）→ 再收紧 ufw**。脚本里 certbot 在 ufw 之前 |
| 4 | **`cp -r` 拷进已存在的目录会多一层** | 变成 `offline/wheels/wheels/`，pip 找不到 wheel | 用 `cp -r "$SRC/wheels/." "$OFFLINE/wheels/"`（**带 `/.`**），且先 `mkdir -p "$OFFLINE/wheels"` |

**不打包进去的**（保持手工，避免误伤）：

- **改 SSH 端口**——这是**唯一可能让你永久失去访问权**的操作，必须手工、必须自己确认新端口能连上
- **禁用 root 登录**——如果你平时用 root 登录，会把自己锁在外面
- **SSH 禁密码登录**——必须先确认密钥登录真的能用（`ssh -i ~/.ssh/id_ed25519 user@host` 试一次）
- **任何删东西的步骤**——部署脚本应该只做加法

> **决策 14：SSH 加固本阶段完全不管**——不写进脚本、也不排进后续计划清单。上面这三项**保持手工**是决策 7 的要求，**"以后也不做"是决策 14 的要求**。**后果要说清楚**：SSH 端口保持默认 22、密码登录保持开启，**这是这台机器上唯一的已知弱点**——TLS 保护了网页和 API，但 SSH 走的是另一套。**如果哪天你开始担心，把这三项捡起来做就行**（做之前务必先确认新端口能连上）。

> **为什么这三项要留手工**：它们有一个共同点——**做错了你就没有第二次机会**。ufw 漏了一条最多是网站打不开，重启就恢复；改错 SSH 端口是**当场失联**，只能重装系统。**部署脚本可以自动化"会留疤"的操作，不能自动化"会致命"的。**

**幂等性**：重复跑一遍应该安全（`mkdir -p`、`install -m`、`systemctl enable` 都可以重复执行）。**只有"签证书"和"建 `.htpasswd`"两步不能重复**（certbot 会问要不要续期、htpasswd 会问要不要覆盖）——脚本里用 `[ -f ]` 先判断再决定跳不跳过。

> **为什么 ufw / SSH 加固要一起打包**：这些是一次性的、容易漏的步骤。手敲漏一条（最常见的是 `ufw allow OpenSSH` 忘了），结果是**重启后连不上服务器**。打包成脚本后，加固和安装一起被测试过，一起被复用。**这是"连系统加固一起打包"这个决定的真正理由**——不是省敲键盘的功夫，是**避免漏**。

### 14.5 内存预算（复用机器的前提）

| 组件 | 常驻 | 峰值 |
|---|---|---|
| Nginx（含 TLS） | 15 MB | 20 MB |
| uvicorn + FastAPI | 85 MB | 100 MB |
| trafilatura + lxml | 5 MB | +80 MB |
| 系统基础 | 180 MB | — |
| **合计** | **285 MB** | **~385 MB** |

**剩下 1.6 GB 给别的网站。** 这是把 `MemoryMax` 压到 400M 的底气。

> **HTTPS 的内存成本**：TLS 终结在 nginx 进程内，**不新增进程**。实测 TLS 握手与连接的额外内存约 **0.3 MB**（会话缓存 + 证书），相对 285 MB 的基数是 0.1%。证书文件本身 < 1 MB 磁盘。**这是 §12.3 选 HTTPS 的成本依据之一。**
>
> 另外提醒：适配器（§6.6）**不加载 trafilatura**，纯标准库，内存占用可忽略。豆包适配器的重试循环最多 4 次，每次响应约 130 KB——**响应体别全留在内存里**，用完就释放（`del raw` 或用完即出作用域）。

### 14.6 定时任务

```bash
# crontab -e（idea 用户）
0 4 * * *  /srv/idea/venv/bin/python /srv/idea/app/maintain.py
```

`maintain.py` 约 60 行，做五件事：

1. **环形上限 200 条** → 删最旧的已拉走条目，写 gone 日志（§11.5）
2. `failed/` **数量上限 50 条** → 删最旧的失败条目（§11.7）
3. 磁盘水位 > 85% → 强制清理（先删最旧的已拉走条目，不够再删最旧的未拉走条目）
4. `gone/` 日志按月轮转，保留 12 个；清理残留的 `done/*.tmp` / `failed/*.tmp`（超过 1 天的才删，§4.3）
5. 检查 TLS 证书剩余天数，**少于 15 天就告警**。certbot 理论上会自动续，但续期失败（DNS 改了、80 端口被占）时你不会知道——直到某天网站突然打不开。`/api/health` 里带的 `tls_days_left` 就是这个用途（§7.7）。

> **第 1、2 条都是"数量上限"，没有一条是"超期 N 天"**（决策 12）。原方案里的"未拉走超 30 天删"和"`failed/` 超 30 天删"**已被删除**——维护脚本现在**不看文件的年龄**，只看**数量**。

**不需要备份**：服务器上没有任何不可重建的东西（md 你本地 `ref-data/idea/` 和 GitHub 都有）。

### 14.7 离线安装（你的要求：不能一直连网）

**先说结论：完全可行——服务器上「装」这一步，一个字节都不用从网上下。**

"支持离线"不是"运行时断网也能用"（你的服务器要抓豆包/DeepSeek，**必须**能出网去拿那些分享页）。**能离线的是「装」这一步**：

> **目标：服务器装好之后，永远不需要再访问 PyPI / npm / CDN。**
> 需要联网的只有两处，且都在**你的电脑上**、一次性完成：① 打包依赖 ② 取前端 JS 库。

#### 14.7.1 Python 依赖：wheel 离线安装（实测通过）

> #### ⚠️ **Python 版本不预设：本地是什么环境，服务器就装什么环境**（决策 13）
>
> **这条取代了原方案里"服务器 Python 版本需要你确认"那一项**。做法很简单：
>
> | | 原方案 | **现在** |
> |---|---|---|
> | 服务器 Python 版本 | **需要你确认**（3.10 / 3.11 / 3.12 都说得通） | **不预设**——先在服务器上看 `python3 -V`，然后按那个版本打包 |
> | 打包时怎么定 | 固定 `--python-version 3.10` | `--python-version <服务器上的版本>` |
> | 什么时候改 | 换服务器版本就要重打一遍 | 每次部署前查一次 |
>
> **实测数据保留**：下面所有数字（34 / 35 个 wheel、18.48 MB、零 sdist）是在**目标 Python 3.10** 下打出来的。**换成别的版本，闭包基本一致**（同一个 `requirements.txt` 解析出的依赖版本一样），只有**含 C 扩展的那几个包**（`lxml` / `pydantic_core` / `uvloop` / `httptools`）的 wheel 文件名不同（`cp310` → `cp311`/`cp312`…）。**体积差在 ±0.5 MB 以内。**
>
> **落地动作**（部署前做一次）：
>
> ```bash
> ssh user@server 'python3 -V'      # 例：Python 3.10.12
> # → 把 3.10 填进下面命令的 --python-version / --abi
> ```
>
> **为什么这么定**：因为**服务器上装什么 Python 是部署时才知道的事**，把它当成"方案里写死的一个数"就会变成一个**必须提前确认、还可能记错**的前置条件。**反过来做，方案里就一个数字都不用记**——本地跑 `python3 -V` 看到什么就打包什么，服务器上跑的就是同一个版本。
>
> **本方案的代码不挑版本**：只用了标准库 + 4 个依赖，**没有用到 3.11+ 才有的语法或 API**（所以配置用 INI 而不是 TOML，见 §3.1）。**Python 3.8 ~ 3.13 都能跑。**

**关键前提**：pip 要装的是**和目标服务器匹配的 wheel**。你要在 Windows 上打包 Linux 的包，必须显式指定平台，否则 pip 会给你下载 Windows 版。

> ⚠️ **两条实测踩出来的硬规矩**，任何一条错了，服务器上 `pip install --no-index` 都会当场失败：
>
> 1. **不能用 `--no-deps`**。它的字面意思就是"不要传递依赖"——离线包里没有依赖，装的时候 pip 又找不到索引，直接报 `No matching distribution found`。
> 2. **跨平台下载时，环境标记（environment marker）是按"你当前这台机器"求值的，不是按目标平台**。实测：`-r requirements.txt` 里写 `uvicorn[standard]`，在 Windows 上跑，`httptools / uvloop / websockets / pyyaml`（它们都带 `sys_platform != "win32"` 之类的标记）**一个都不会被下载**，而且 pip **不报错、不提示**——你以为打包成功了，到了服务器才发现少东西。

**正确做法**：用 `-r requirements.txt` 拿到真正的传递依赖闭包，**同时把那 4 个"只在 Linux 上才装"的可选件显式点名**。

```powershell
# ❌ 错误一：拿到的是 cp314-win_amd64.whl，拷到服务器装不上
pip download lxml

# ❌ 错误二：--no-deps 导致只拿到 10 个 wheel（实测 5.97 MB），
#            而服务器上装这批包实际需要 34 个（实测 16.62 MB）——缺 24 个必装依赖
pip download --no-deps --only-binary=:all: ... -d wheels fastapi uvicorn trafilatura python-multipart

# ✅ 正确：显式指定 Linux + x86_64，且不加 --no-deps
#    PYVER 填服务器上的 Python 版本（决策 13：本地什么环境，服务器就装什么环境）
#    下例以 3.10 为例——实测数字（34/35 个 wheel、18.48 MB）就是这个版本的
$PYVER = "3.10"
pip download --only-binary=:all: `
  --python-version $PYVER --implementation cp `
  --abi cp310 --abi abi3 --abi none `
  --platform manylinux2014_x86_64 `
  --platform manylinux_2_17_x86_64 `
  --platform manylinux_2_28_x86_64 `
  --platform any `
  -d wheels `
  -r requirements.txt `
  uvloop httptools websockets pyyaml

# 第 2 步：再补一个 pip 的 wheel（引导 venv 用，见 §14.7.2）
#   pip 本身零依赖，是纯 py3-none-any，单独加不会带出别的东西
pip download --no-deps --only-binary=:all: `
  --python-version $PYVER --implementation cp `
  --abi cp310 --abi abi3 --abi none `
  --platform any `
  -d wheels pip
```

> **`--abi cp310` 也要跟着改**。`--python-version 3.10` 和 `--abi cp310` 是**一对**，改成 3.11 就得同时改成 `--abi cp311`。**忘了改 `--abi` 是最常见的坑**——pip 会照旧去下 `cp310` 的 wheel，服务器上装不上。

> **最后那四个包名就是给标记类可选件"点名"用的**——正常解析时它们会被 `sys_platform != "win32"` 挡掉，显式写出来才会进包。多打四个字，换一次部署不返工。
>
> **第 2 步为什么单独一条命令**：它用的是 `--no-deps`——**这一处是对的**，因为 `pip` 本身确实零依赖，而我们只要 pip 那一个 wheel。`--no-deps` 在这里是"只要这一个"，不是"不要依赖链"。
>
> **打包完把 `requirements.txt` 也一起放进 bundle**（和 `wheels/` 同级）——服务器安装时要用 `-r` 指定它（§14.7.1 末）。

**实测结果（在 Windows 上真跑了一遍，本机 Python 3.14 交叉打 3.10 的包）**：

| 项 | 结果 |
|---|---|
| `-r requirements.txt` 解析出的应用依赖闭包 | **34 个 wheel**（含 `uvicorn[standard]` 的 Linux 侧可选件） |
| 应用闭包体积 | **16.62 MB** |
| 再加 `pip`（引导用，见 §14.7.2） | **35 个 wheel / 18.48 MB** |
| **是否全部有 Linux wheel** | ✅ **35/35 全部命中，零个 sdist** |
| 是否混进 Windows wheel | ✅ 零个（`any win wheel: []`） |
| 体积前三 | `lxml` 4.94 MB、`uvloop` 3.67 MB、`pydantic_core` 2.16 MB |

> **"零个 sdist" 是这套方案能离线成立的技术前提**。如果某个包只有源码分发（sdist），服务器上就得有 gcc 和编译工具链才能装——离线机器上往往没有，那一步就会卡死。实测确认全部包都提供预编译的 manylinux wheel，**服务器上零编译**。
>
> **闭包里会带一个 `colorama`（25 KB）**。它是 `click` 的 Windows-only 依赖，被上面那条 marker 规则带进来的——**在 Linux 上装了也无害**（它自己判断平台，不生效）。25 KB，不值得为它加过滤逻辑。
>
> 另外 `lxml` 有个坑：**不要用 `lxml==4.x`**，老版本的 manylinux wheel 覆盖不全；实测 `6.2.1` 有干净的 `cp310-cp310-manylinux2014_x86_64` wheel。
>
> **为什么本机 Python 是 3.14 也能打 3.10 的包**：`--python-version 3.10 --abi cp310` 会让 pip 按目标版本挑 wheel，与打包机的 Python 版本无关。实测用 3.14 打出来的闭包在服务器上按 3.10 装是完整的——**不需要为了打包专门装一个 Python 3.10**。


**服务器上安装**（断网状态下，完整步骤见 §14.7.2 的"路 A"）：

```bash
# 建虚拟环境（离线且没有 python3-venv 时，用 --without-pip，见 §14.7.2）
python3 -m venv --without-pip /srv/idea/venv

# 引导：把 pip 装进 venv（wheels/ 里已有 pip 的 wheel）
PYTHONPATH=/tmp/pipkit /srv/idea/venv/bin/python -m pip install \
  --no-index --ignore-installed \
  --find-links=/srv/idea/offline/wheels pip

# 离线装应用依赖，--no-index 是关键：禁止 pip 访问任何索引
/srv/idea/venv/bin/pip install \
  --no-index --find-links=/srv/idea/offline/wheels \
  -r /srv/idea/offline/requirements.txt

# 验证
/srv/idea/venv/bin/python -c "import fastapi, uvicorn, trafilatura; print('ok', trafilatura.__version__)"
```

`--no-index` **必须加**——不加的话 pip 会先去 PyPI 查版本，即使本地有也会尝试联网，**离线时直接卡住**。

> **`requirements.txt` 也要一起拷上去**（就放在 bundle 根目录，和 `wheels/` 同级）。服务器上装的时候用 `-r` 指定它——这样服务器装的版本和你本地打包时算的闭包**严格一致**，不会因为"服务器上 pip 自己解析出一个不同的版本"而缺包。
>
> **`pip install -r requirements.txt` 和 `pip install fastapi uvicorn ...` 的区别**：前者会把**整条传递依赖链**一起算出来并逐个校验；后者只装你点名的 4 个包，**依赖由 pip 现场解析**——离线时 pip 会去 PyPI 找，**直接失败**。所以离线场景**必须用 `-r`**。
>
> **`-r` 指向的文件要写全版本约束**（`fastapi==0.115.*` 这种），不要写裸包名——裸包名在 `-r` 里 pip 照样解析，但**你本地打包和服务器安装是两次独立解析**，版本可能不一致。

#### 14.7.2 两个真实的坑（实测踩到）

**坑 1：`python3 -m venv` 在精简 Ubuntu 上建不出带 pip 的环境**

`python3-venv` 没装时，`python3 -m venv` 会报 `ensurepip is not available`。**而 `venv` 本身**（stdlib 部分）不依赖 `ensurepip`——所以有一条完全不联网、不多装任何东西的路。

**路 A（推荐）：`--without-pip` + 用 wheel 里的 pip 自己装自己**（实测通过）：

```bash
# 0) 前提：wheels/ 里有 pip-*.whl（§14.7.1 第 2 步已经打进包里了）
mkdir -p /tmp/pipkit && cd /tmp/pipkit
python3 -c "import glob,sys,zipfile; zipfile.ZipFile(glob.glob(sys.argv[1])[0]).extractall('.')" \
         '/srv/idea/offline/wheels/pip-*.whl'      # 用 glob 而不是 shell 展开：多个 pip 版本时不会炸

python3 -m venv --without-pip /srv/idea/venv       # stdlib，不需要 ensurepip
cd -

# 关键一步：PYTHONPATH 让 venv 里的 python 能"借用"解出来的 pip，
# 然后把它正式装进 venv，之后就不再需要 PYTHONPATH 了
PYTHONPATH=/tmp/pipkit /srv/idea/venv/bin/python -m pip install \
  --no-index --ignore-installed \
  --find-links=/srv/idea/offline/wheels pip

# 验证 pip 已经在 venv 内部（不带 PYTHONPATH 也能跑）
/srv/idea/venv/bin/python -m pip --version
```

> **`--ignore-installed` 不能省**。实测：不带它时 pip 会说 `Requirement already satisfied: pip in /tmp/pipkit`——因为它把 `PYTHONPATH` 里那份当成"已装好"，结果 venv 里**实际上什么都没有**，下一步就 `No module named pip`。这是这个套路唯一的坑。
>
> **`python3 -m zipfile -e` 是标准库**，不需要 `unzip`，不需要 pip，任何 python3 都能跑。整条路径**零外部工具**。

**路 B（备选，联网时最省事）**：

```bash
sudo apt install -y python3-venv python3-pip      # 需要能访问 Ubuntu 源
```

> **原方案里"完全离线用 `virtualenv` wheel"这条被实测推翻了**：
>
> 1. **`virtualenv` 不是单文件**。直接 `python3 -m virtualenv` 报 `ModuleNotFoundError: No module named 'filelock'`——它还需要 `filelock`、`distlib`、`platformdirs` 三个依赖（实测合计 6.1 MB），要全部预打包并在 `PYTHONPATH` 里拼齐，比路 A 麻烦得多。
> 2. **原来那行命令本身是死循环**：`/srv/idea/venv/bin/pip install ... virtualenv` 需要先有一个**已经装好 pip 的 venv**才能跑——而"建出带 pip 的 venv"正是它要解决的问题。**没装成 venv 之前，这条命令执行不了。**
>
> 路 A 用 `--without-pip` 绕开了这个循环。**如果坚持走路 B**，把 `virtualenv`、`filelock`、`distlib`、`platformdirs` 四个 wheel 一起打包，解到同一个目录再 `PYTHONPATH` 进去。

**坑 2：`pip` 自己也要能离线装新包**

`pip install --no-index` 能装包，但**给 pip 装新 pip / setuptools** 需要单独的 wheel。**打包时就把 `pip` 的 wheel 放进去**（实测 `pip-26.3` 1.86 MB，`py3-none-any`，闭包无依赖），路 A 的引导就靠它。`setuptools` / `wheel` 视需要再放——上面实测的 35 个包里已含 `pip`，**没有** `setuptools`/`wheel`/`virtualenv`（那是原方案按"4 个额外包"算的口径，已被实测的引导路径取代）。


#### 14.7.3 前端 JS 库：vendored 到 static/

```powershell
# 在你的电脑上执行（一次性）
$ProgressPreference='SilentlyContinue'
Invoke-WebRequest "https://cdn.jsdelivr.net/npm/marked@18.4.0/lib/marked.umd.js" -OutFile marked.umd.js
Invoke-WebRequest "https://cdn.jsdelivr.net/npm/dompurify@3.5.0/dist/purify.min.js" -OutFile purify.min.js
```

然后**校验哈希再改名**（实测哈希值，可直接用作基线）：

```powershell
# 实测 sha256（2026 年当前版本）
# marked.umd.js   ab94b9fb8f0be18b3f0e3e25982653014149e36edde6a16367e327f10e273bdc
# purify.min.js   f69a46022ab1f53e969c8ebbca98172c8995785a9b3be72ea4a12d25b1a1bf67

Get-FileHash marked.umd.js  -Algorithm SHA256
Get-FileHash purify.min.js  -Algorithm SHA256
```

拷到服务器后改名 + 记录来源：

```bash
cp marked.umd.js  /srv/idea/static/marked.min.js
cp purify.min.js  /srv/idea/static/purify.min.js

cat > /srv/idea/static/vendor.txt <<'EOF'
# 第三方前端库 vendored 记录
# 格式：本地文件名 | 来源 URL | 版本 | sha256
marked.min.js | https://cdn.jsdelivr.net/npm/marked@18.4.0/lib/marked.umd.js | 18.4.0 | ab94b9fb8f0be18b3f0e3e25982653014149e36edde6a16367e327f10e273bdc
purify.min.js | https://cdn.jsdelivr.net/npm/dompurify@3.5.0/dist/purify.min.js | 3.5.0 | f69a46022ab1f53e969c8ebbca98172c8995785a9b3be72ea4a12d25b1a1bf67
EOF
```

> **实测确认的两个版本坑**：
> 1. **marked 18.x 的包里没有 `marked.min.js`**——文件清单只有 `lib/marked.umd.js` 和 `lib/marked.esm.js`。按老教程去取 `marked.min.js` 会 **404**（实测）。
> 2. **`marked.umd.js` 里有 `?.` / `??` 等现代语法**（实测确认）。这意味着**浏览器必须是 2020 年以后的版本**。你的 Chrome/Edge/Safari 都没问题，但如果你要在很老的机器上用，得换 `marked@4.x` 的老构建。

#### 14.7.4 离线后，服务器还需要连网吗？

**需要，而且必须**——这是要分清的地方：

| 场景 | 需要外网吗 | 说明 |
|---|---|---|
| **安装**（pip / 前端库） | ❌ **不需要** | 打包在本地电脑做，服务器断网安装 |
| **日常运行**（抓豆包/DeepSeek/元宝） | ✅ **需要** | 必须去访问那些站的接口拿正文 |
| **抓普通网页**（trafilatura 路径） | ✅ **需要** | 要去访问目标网页 |
| **看自己的页面** | ❌ **不需要** | 前端库是本地文件，不连 CDN |
| **certbot 续期** | ✅ **需要** | Let's Encrypt 验证要访问 80 端口（这个必须留） |
| **访问自己的网站** | ❌ **不需要** | 都是本机 |

> **一句话**：**"离线"指的是「不依赖公共包仓库 / CDN 这类第三方服务」，不是「服务器断网也能工作」**。真正必须外网的地方只剩两类：① 抓取目标内容（业务本质决定）② 证书自动续期（Let's Encrypt 的验证模型决定）。
>
> **这才是"不能一直连网"的正解**：不是让服务器完全断网（那它啥也抓不了），而是**让它不被外部仓库的可用性绑架**——PyPI 挂了、jsdelivr 被墙、某个包被撤版，都**不会**让你的网站挂掉。

#### 14.7.5 离线部署检查清单

```
□ 先查过服务器 Python 版本：ssh user@server 'python3 -V'（决策 13：按这个版本打包）
□ wheels/ 目录里有 35 个 .whl（全部是 manylinux / 对应 cp3xx / py3-none-any，零个 win_amd64）
□ wheels/ 里的 cp 版本和服务器一致（3.10 → cp310；3.11 → cp311……）
□ wheels/ 里含 pip-*.whl（引导用，§14.7.2 路 A 靠它）
□ bundle 根目录有 requirements.txt（服务器安装时用 -r 指定它）
□ bundle 根目录有 config.ini（唯一配置文件，§3.1），且 [auth] 段填好了用户名密码
□ 服务器 python3 -m venv --without-pip 能成功
□ PYTHONPATH=/tmp/pipkit ... pip install --no-index --ignore-installed pip 成功
□ 之后的 /srv/idea/venv/bin/python -m pip --version 不带 PYTHONPATH 也能跑
□ pip install --no-index --find-links=... -r requirements.txt 成功，无一条 "Downloading"
□ python -c "import fastapi, uvicorn, trafilatura" 通过
□ /srv/idea/static/marked.min.js 与 purify.min.js 存在，sha256 对得上
□ /srv/idea/static/vendor.txt 记录了来源和哈希
□ index.html 里没有 http:// 或 https:// 的外链（除了你贴的原文链接）
□ /srv/idea/app/config.ini 权限是 600，属主 idea:idea
□ /etc/nginx/.htpasswd 已由 config.ini 生成，nginx 能读（nginx -t 通过）
```

**最后一条可以这样验**：

```bash
grep -oE 'src="[^"]*"|href="[^"]*"' /srv/idea/static/index.html | grep -E 'https?://'
# 应无输出（外链只应出现在渲染出来的正文内容里，不在 HTML 骨架里）
```

> **清单第 6、7 条是这次实测踩出来的**——`--ignore-installed` 少写了，pip 会以为 `PYTHONPATH` 里那份 pip 已经装好，**venv 里实际是空的**，后面每一步都报 `No module named pip`。这两条不能省。

#### 14.7.6 什么时候需要联网升级

只有两件事需要联网，都在**你的电脑**上做，然后重新部署：

1. **升级 Python 依赖** → 重新 `pip download` 打包，覆盖 `wheels/`，服务器 `pip install --upgrade`
2. **升级前端库** → 重新下载两个 JS，更新 `vendor.txt` 的哈希

服务器本身**从不**主动访问包仓库。

---

## 15. 分阶段落地

| 阶段 | 内容 | 验收 |
|---|---|---|
| **P1** | 目录队列 + 提交接口 + 后台线程 + **通用引擎（trafilatura）** | 命令行投 3 条普通文章，`done/` 里出现 3 个 md，内容正确 |
| **P2** | **4 个适配器**（豆包/DeepSeek/元宝/WorkBuddy）+ 重试 | 投 4 条 AI 分享链接，4 条全部抓到正文；豆包重试后成功率 100% |
| **P3** | 列表页 + 正文渲染 + 标签编辑 + **sha256 字段** | 左侧能看到条目，点开读正文，改标签能保存，`sha256` 与正文一致 |
| **P4** | 同步脚本（**第 1 趟 + 第 2 趟**）+ pulled 标记 + `done/_index.tsv` + 环形上限 200 条 + 分页 | 脚本拉走 → 页面标灰"已拉走" → 正文仍在；**在网页上改标签 → 下次同步本地文件标签跟着变**；超过 200 条时最旧的被顶掉；列表能翻页 |
| **P5** | **在线点击下载**（§7.3 加 `?dl=1` + 正文区右上角一个 `<a download>`，约 10 行） | 浏览器直接另存 md，不用等 cron |
| **P6** | **HTTPS + certbot** + maintain.py + 磁盘水位 + **`config.ini` 统一配置** | `https://` 能访问、密码能存；水位居中时 worker 暂停抓取；**改 `config.ini` 里的路径/上限值后重启即生效** |
| **P7** | **离线部署**（§14.7）+ **一键部署脚本**（§14.4.1） | 断网状态下 `pip install --no-index` 成功；页面无任何 CDN 外链；`deploy.sh` 跑完能自检通过 |
| **P8** | ~~词表网页编辑~~ **已取消（决策 20）** | 不实现；词表随代码发布 |
| **P9**（可选） | 通知（抓取失败提醒 webhook） | 你经常忘记检查失败项时再加 |

**建议 P1~P4 打通就日常用起来**，P6 一次性做完（TLS 是配置活儿，不做也没功能缺失，只是密码不能存）。**P7 建议在正式上线前做**——它不改变任何功能，只是把"装依赖"从依赖外网变成一次性拷文件。

> **顺序为什么这样排**：P2（适配器）必须在 P3 之前，因为**适配器是数据来源的核心**——如果适配器抓不到正文，后面所有页面和脚本都只是空壳。
>
> **P7 放最后**：它是"部署方式"的优化，不是功能。**但必须在正式上线前做完**——否则服务器每次重启或换机器都要连 PyPI，那就谈不上离线了。
>
> **P8 已取消**（决策 20）：不给网页编辑词表。要改词表就改 `tagwords.txt` 后重启，或直接把词表写进代码。

---

## 16. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| **某 AI 站改接口** | 该站抓不到正文 | 适配器失败 → 自动降级 trafilatura → 抓空 → 进 `failed/`，列表页标红提示"该站需更新适配器" |
| **豆包 SSR 随机失败** | 约 40% 单次失败 | 适配器内重试 4 次（实测平均 1.70 次成功，9/10 最终成功） |
| 链接本身失效（404 / 已删除） | 永久失败 | 适配器识别 HTTP 状态码 → 失败文案直接说"这个链接已经没了"，不给无用的"请重试" |
| trafilatura 内存缓存增长 | 长跑后内存上涨 | 每次转换后调 `reset_caches()`；`MemoryMax=400M` 兜底重启（队列是文件，重启不丢数据） |
| 无数据库导致列表变慢 | 列表加载慢 | 每天 2 条，一年 730 条，上限 200 条。**列表用"先切片再打开"**（§7.2），打开次数固定在 ≤200 次，与库里总数无关：实测 1000 文件时 `listdir` 1.2 ms + 200 次打开约 40 ms。若真到万级或正文普遍上百 KB，再考虑加索引文件 |
| front-matter 手拼出错 | 字段解析失败 | 值一律 `json.dumps` 转义（§5.3.2）；解析失败的文件列表页显示"格式异常"而不是崩溃 |
| **清理误删正文** | 数据丢失 | **只删已拉走的**（环形上限，§11.5）；未拉走条目**没有时间到期自动删**这条规则（决策 12），只有磁盘水位 > 85% 的兜底会删它。**删除前必先写 gone 日志**，崩在中间也不丢索引 |
| **自动删除把没拉走的内容清掉** | 静默丢数据 | **删除只由数量上限触发，不按时间**（§11.1）。留着的老条目在网页上点【删除】可控，服务器上最多多留几十 KB（§11.2） |
| **服务器上改了标签，本地标签不更新** | AI 入库时读到旧标签，分类错 | 同步脚本**第 2 趟**比对 `tags`，不一致就重下覆盖（§10.2）。**不新增接口**，用已有的 `state=pulled`；不调 `/pulled`（避免 `_index.tsv` 多出重复行） |
| **本地文件被误删 / 上次拉走时写失败** | 本地少一条 | 第 2 趟发现"服务器说拉走过、本地没有" → **自动补下载**（免费自愈，§10.2） |
| **词表被改坏** | 所有条目打不出标签 | 词表随代码发布、**不提供网页写入**（决策 20），改词表=改文件/代码并重启；词表跟代码一起 git commit，回滚就是 `git checkout`。打标解析按行容错，单行坏不崩全局 |
| **部署脚本把自己锁在门外** | 连不上服务器 | 脚本**不自动改 SSH 端口、不自动禁 root、不自动禁密码登录**（这三项手工做，§14.4.1）；ufw 放行 22/80/443；`set -euo pipefail` 保证出错即停 |
| 磁盘写满影响同机网站 | 波及其他服务 | worker 写入前查水位（70% 暂停）+ 85% 自动清理 + 单文件上限 |
| 动态 IP 白名单失效 | — | 已放弃，用 Basic Auth（§12.2） |
| **TLS 证书过期** | 网站打不开 | certbot 自动续期（systemd `certbot.timer` 每天两次检查，到期前 30 天续）；`maintain.py` 检查剩余天数，< 15 天告警（§14.6） |
| **nginx 限流误伤同步脚本** | 脚本拉取失败 | `rate=10r/s` + `burst=30`，脚本每条间隔 0.2s（约 5/s），余量一倍；遇 503 指数退避重试 |
| **DNS 指向变了** | 证书签发/续期失败 | 证书 90 天有效期，失败会提前 30 天暴露在 `tls_days_left` 里；签发前先 `dig` 确认 |
| 同机部署其他网站争内存 | 互相影响 | `MemoryMax=400M` 硬限制 + 2G swap |
| **PyPI / npm / CDN 不可用** | 装不上依赖、页面变砖 | **离线部署**（§14.7）：依赖打成 **35 个 Linux wheel / 18.48 MB** 一次性拷上，`--no-index` 安装；前端库 vendored 到 `static/`，页面不引用任何 CDN。**装好后服务器不再访问任何包仓库** |
| **在 Windows 上打包依赖装到 Linux 上失败** | 装不上 | `pip download` 必须显式给 `--platform manylinux*_x86_64 --python-version 3.10 --abi cp310`，否则拿到 win_amd64 wheel（实测踩到，§18.7.2） |
| **某个包只有 sdist** | 服务器需要 gcc 才能装，离线装不上 | 打包时用 `--only-binary=:all:`，有 sdist 会**直接报错**——这正是要在本地发现的失败，而不是在服务器上 |
| **服务器 `python3 -m venv` 缺 ensurepip** | 建不了带 pip 的虚拟环境 | 用 `python3 -m venv --without-pip`，再把 `wheels/` 里的 `pip` wheel 解出来自举（实测通过，§14.7.2 路 A）。联网时也可 `apt install python3-venv` |
| **离线打包漏了传递依赖** | 服务器上 `pip install --no-index` 报 `No matching distribution found` | 打包**不能加 `--no-deps`**（实测只拿到 10 个 / 服务器实需 34 个）；且跨平台时 Linux-only 可选件要显式点名（§14.7.1） |
| **`pip install` 用了裸包名而不是 `-r`** | 离线时 pip 去 PyPI 解析依赖 → 卡死 | 服务器上**必须** `-r requirements.txt`，且 `requirements.txt` 要一起打进 bundle（§14.7.1 末） |
| **打包时的 Python 版本和服务器对不上** | 装不上（`cp310` 的 wheel 装到 3.11 上） | 部署前 `ssh user@server 'python3 -V'`，把版本填进 `--python-version` **和** `--abi`（决策 13，§14.7.1） |
| **`config.ini` 权限太松** | 同机其它用户读到密码 | `install -m 600`（属主 `idea`）；部署脚本里写死这一步（§14.4.1） |

---

## 17. 后续规划

### 17.1 md 直接上传（已实现）

`POST /api/uploads` 已实现（契约见 §7.6），本轮决定：

| 决策 | 内容 |
|---|---|
| 去重 | 跨来源正文 sha256：URL 抓取过的正文再上传也算 `duplicated`，不按 engine 分流 |
| 自带 front-matter | 只采纳 `title` / `tags`；`created` 用上传时间；其它自定义字段不保留，避免双层 front-matter 和不可控字段污染 |
| `engine` | 实际值 `upload:md`（不是裸 `upload`） |
| 并发 | 查重 + 分配 id + 两次写由单进程 `threading.Lock` 保护；**多 worker 不在支持范围** |
| 状态 | 对外只用 `done`/`pulled`（与链接一致）；`done/<id>.upload` 是内部标记，仅用于上传保留/回收站识别，不参与 UI 状态 |
| 保留 | `upload_max_items=500`，按 id 从旧到新删除（写 gone + 删 raw/md/标记）；与 ring_limit 只删 pulled 解耦 |
| 回收站 | md、raw、`.upload` 标记一起移动/恢复/删除 |
| 预览 | `/api/items/<id>/file` 返回原始字节；仅 md/pdf/图片白名单 inline，其余 attachment |

**已实现 zip**：`.zip` 走 `data/archives/<id>/`（manifest + 按索引的文件），顶层列表显示压缩包，箭头展开子条目；md 条目复用阅读器，非 md 只显示信息页 + 下载。安全边界见 §7.6。

**还没有实现**：PDF、rar、7z、tar 的接收。前端 iframe/树形分支和 `/file` 端点已预留；放开 rar/7z/tar 需要先补对应安全解析器，不能直接把扩展名加入白名单。

**一个需要澄清的场景**（你提的"换服务器"）：

> **换服务器其实用不上上传接口。** "目录即数据结构"的直接推论是：**迁移 = 拷目录**。
>
> ```bash
> rsync -a /srv/idea/data/done/ newserver:/srv/idea/data/done/
> ```
>
> 新服务器不用装解析依赖、不用调 API，ID 和 `.pulled` 标记原样保留。
>
> **上传接口真正的价值场景是另一个**：把散落在别处的成品 md 灌进采集管道（别人发你的、本地随手写的想法、GitHub 上的旧笔记）。这两个场景成本差别很大，所以分开处理——**迁移走 rsync，上传走 API**。

### 17.2 其它可能的扩展（按需再说）

| 项 | 触发条件 | 预估成本 |
|---|---|---|
| 通知（抓取失败提醒） | 你经常忘记检查 | 一个 webhook + 5 行 |
| 全文检索 | 条目过千 | 现在用浏览器 `Ctrl+F` 就够 |

> **千问 / ChatGPT / Claude 适配器都不做**（已拍板）。表里不再列它们，是因为**没有实测依据**——千问样本过期、ChatGPT 本机超时、Claude 403 地区限制（§18.5）。**没验证过的东西不写进方案**（§18.6 的原则）。将来你真要用某一家，**先拿一条有效链接跑一遍 `verify_extractors.py`**，再决定要不要写适配器。

---

## 18. 实测验证附录

本方案的架构结论不是推断出来的，是**用真实分享链接实测**的。验证脚本已保存为 `verify_extractors.py`（与本方案同目录）。

### 18.1 各平台实测数据

| 平台 | 通用引擎 | 适配器 | 提取路径 | 角色字段 | 正文长度 |
|---|---|---|---|---|---|
| 豆包 | 0 字符 | ✅ | `<script data-fn-args>` HTML 属性里的双重转义 JSON | `user_type` 1/2 | 1460 字符 / 2 条消息 |
| DeepSeek | 0 字符 | ✅ | `GET /api/v0/share/content?share_id=<id>` | `role` USER/ASSISTANT | 918 字符 / 2 条 |
| 元宝 | 0 字符 | ✅ | `__NEXT_DATA__` → `fullChatShareData.chat.convs[]` | `speaker` human | 1225 字符 / 2 条 |
| WorkBuddy | 0 字符 | ✅ | 3 步：API → CDN 直链 → `conversation-data.json` | 靠消息顺序 | 1492 字符 / 2 条 |
| 千问 | 0 字符 | ❌ **不做** | `POST chat2-api.qianwen.com/api/v1/share/info`（接口定位到了，但字段结构未验证） | 待验证 | 样本已过期 |
| opencode | — | ❌ | HTTP **410 Gone**，功能已废弃 | — | — |

> **这张表里有 6 行不是"要做"**：千问 / opencode / Kimi / ChatGPT / Claude 都是**"试过、结论是不做"**的记录。**本方案只实现前 4 行（豆包 / DeepSeek / 元宝 / WorkBuddy）**——后 2 行是"已做"，前 4 行是"已排除，理由各不相同"。

> **「0 字符」这一列的准确含义**：用 trafilatura 2.4.0 默认参数（`favor_precision=True`、`include_comments` 缺省）提取分享页 HTML，**返回空字符串**。这说明页面里**没有服务端渲染的正文节点**（不是"提取不准"，是"根本没有"）。
>
> **样本量声明**：每个平台**各 1 个有效分享链接**（豆包的随机性另做了 8 次重复测试，见 §18.2）。这足以支撑"通用引擎不可用"和"该站有可取数的服务端路径"两个结论，但**不足以证明"该站任何链接都能取到"**——比如登录后才可见的对话、已删除的对话、分享权限被关的链接，都可能取不到。

### 18.2 豆包 SSR 随机性实测

```
同一组 header（Chrome UA + Accept-Language）连续 8 次：
  成功 5 次 / 失败 3 次
  成功响应 133845–133868 B
  失败响应 130881–130906 B     ← 差约 3 KB

加 Accept 头：4/4 全失败
加 Sec-Fetch-*：1/4 成功
→ 与请求头无关，是服务端随机 A/B

模拟采集器（最多重试 4 次）10 次采样：
  尝试次数分布 {1次:7, 2次:1, 4次:2}
  平均 1.70 次
  9/10 拿到 1460 字符完整正文
```

### 18.3 UA 敏感性实测（豆包）

| UA | 能否取到正文 |
|---|---|
| Chrome (Mac / Win) | ✅ |
| Chrome 100 / Edge / Safari | ✅ |
| iPhone / Android / WeChat | ✅ |
| python-requests | ✅ |
| **Firefox 121** | ❌ |
| **trafilatura 默认 UA** | ❌ |

`Accept-Language` 无影响。→ **适配器固定用 Chrome UA。**

### 18.4 其他关键实测

| 项 | 结论 |
|---|---|
| `extract_metadata(html, url=...)` | **抛 TypeError**，正确参数是 `default_url=` |
| `include_comments` 默认值 | **True**，会把评论区拼进正文，必须显式 `False` |
| `favor_precision` 是否剪掉所有 ol/ul | **不会**——阮一峰页 precision/balanced/recall 输出**逐字节相同**（14406 字符） |
| `favor_precision` 会不会抓空 | **会**——sspai 某页 precision→0 字符，balanced→101 字符 |
| trafilatura `Document` 有无 `word_count` | **没有**，`words` 必须自己算 |
| `reset_caches()` 能否回收 lxml 树 | **不能**，只清 LRU 缓存 + GC |
| `SSRF_PROTECTION` 何时引入 | **2.3.0**（2.0 装不上） |
| nginx `add_header` 是否继承 | **不继承**——子层级一旦有 `add_header`，父级全部失效 |
| nginx `auth_basic` 是否继承 | **继承**——context 是 `http, server, location, limit_except`，server 层自动传给所有 location（**与 `add_header` 相反**，官方文档 ngx_http_auth_basic_module） |
| nginx 取消 `auth_basic` 继承的办法 | 显式写 `auth_basic off;` |
| nginx `http2` 独立指令从哪个版本才有 | **1.25.1**（官方文档 ngx_http_v2_module 的 `http2` 指令）——Ubuntu 22.04 apt 的 **1.18.0** 没有它，必须写 `listen 443 ssl http2;` |
| Ubuntu 22.04 apt 的 nginx 版本 | **1.18.0**（packages.ubuntu.com/jammy）——其构建参数含 `--with-http_v2_module`，所以 http2 功能本身可用 |
| certbot apt 包的续期机制 | 22.04 的 certbot 是 **1.21.0**，包内**同时**有 `/etc/cron.d/certbot` 和 `certbot.timer`；**systemd 系统上跑的是 `certbot.timer`**（每天两次），cron 那行因 `/run/systemd/system` 存在而空操作 |
| WorkBuddy `fileId` 传什么 | **URL 路径里的 nodeId**，不是 `?shareId=` 的 UUID |
| opencode 分享功能 | **已废弃**（changelog v1.19.1 + 实测 410 Gone） |
| 单条 md 实测大小 | 豆包 3.9 KB / DeepSeek 2.7 KB / 元宝 3.4 KB / WorkBuddy 4.0 KB / 普通网页 34.8 KB / 长文 72 KB |
| `_index.tsv` 读写开销 | 读 5000 行 **1.4 ms**；重写 5000 行 475 ms；5000 行文件 **194 KB** |
| `os.listdir` 开销 | 1000 文件 **1.2 ms** |

### 18.5 未验证项（诚实标注）

以下**没有实测结论**，不推广到全部 AI 站：

| 平台 | 原因 |
|---|---|
| ChatGPT `chatgpt.com/share/` | 本机网络超时（WinError 10060） |
| Claude `claude.ai/share/` | 403 地区限制（"App unavailable in region"） |
| Kimi `kimi.com/share/` | 样本无效，返回官网首页 |
| 千问完整字段结构 | 样本已过期（`expired: true`） |

### 18.6 环境限制（影响到哪些结论）

| 限制 | 影响了什么 |
|---|---|
| **本机 headless 浏览器完全不可用**（启动即挂死） | 所有"依赖渲染后 DOM"的方案**无法验证**——这也是不引入无头浏览器的实测依据之一（但注意：**不能**因此断言无头浏览器在服务器上一定不行，只能说本机无法验证） |
| 单机单线程串行测试 | 适配器的**并发行为未测**。本方案串行处理（每天 2 条），不涉及并发，风险低 |
| 样本各 1 条 | 见 §18.1 的样本量声明 |
| Windows 环境 | `os.statvfs`、`os.replace`、cron 的行为在 Ubuntu 上**未实测**（都是标准 POSIX 行为，风险低）。**决策 13（本地什么环境，服务器就装什么环境）之后，这条影响面缩小**——服务器上的 Python 版本不再需要预先假设，但 **Windows 与 Linux 的行为差异本身仍在**（打包 wheel 时按 Linux 平台参数走，§14.7.1） |

### 18.7 性能与离线实测数据

本节数据全部由本机脚本实测产生（Windows 11 / Python 3.14 / NTFS），**方法与原始脚本见下方说明**。

#### 18.7.1 列表页扫描开销（回答"要不要全扫"）

| 做法 | 1000 文件耗时 |
|---|---|
| `sorted(os.listdir())` | **1.2 ms** |
| 只 `os.stat()` | 106 ms |
| 只 `open()` 不读 | **185 ms** ← **真正的瓶颈** |
| `open()` + 读满 12 KB | 202 ms |
| `open()` + 读满 600 KB | **6467 ms** |
| `open()` + 只读 2 KB 前缀（600 KB 正文时） | **178 ms** |

**两个结论，方向相反，都要记住**：

1. **正文小的时候，"只读 front-matter"省不了多少**——12 KB 正文时整读 202 ms vs 前缀读 170 ms，只省 17%。因为固定开销是 `open()` 这个动作（185 ms / 1000 次 ≈ 0.19 ms/文件），**不是读多少字节**。"不读正文所以几毫秒"是**错的归因**。
2. **正文大的时候，差别是数量级的**——600 KB/文件时 6467 ms vs 178 ms，**省 88%**。这条是"防将来变慢"的保险，不是现在的收益。

**因此 §7.2 的实现定成"先切片、再打开"**：`limit`/`offset` 在打开文件**之前**生效，打开次数固定 ≤200，与库里总数无关。`id` / `created` / 排序 / 已拉取状态 **全部来自文件名和一次 listdir，零次文件打开**。

> **口径说明**：以上是 Windows/NTFS 的数字。Linux/ext4 的 `open()` 固定开销**通常更低**，所以服务器上的实际耗时只会更好，不会更差。这个方向的偏差是安全的。

#### 18.7.2 离线安装实测

**本轮用本机 Python 3.14 交叉打 3.10 的包，完整跑了一遍**（脚本一次性跑完，两步打包）：

| 项 | 实测结果 |
|---|---|
| `-r requirements.txt` 解析出的应用依赖闭包 | **34 个 wheel / 16.62 MB** |
| 加上引导用的 `pip` wheel | **35 个 wheel / 18.48 MB** |
| 有 Linux `cp310` manylinux wheel 的比例 | **35/35（零个 sdist）** |
| 混进 Windows wheel 的 | **零个**（`any win wheel: []`） |
| 体积前三 | `lxml` 4.94 MB / `uvloop` 3.67 MB / `pydantic_core` 2.16 MB |
| 引导用 `pip` | `pip-26.3`，`py3-none-any`，1.86 MB，**零依赖** |

> **"零个 sdist" 是离线方案成立的前提**：有 sdist 就需要服务器上有 gcc 编译，离线机通常没有。
>
> **实测踩到的三个坑**（§14.7.1 / §14.7.2 有完整解法）：
>
> 1. **`pip download lxml`（不加平台参数）下载的是 `cp314-cp314-win_amd64.whl`** —— 拷到 Ubuntu 上装不上。必须显式给 `--platform manylinux*_x86_64 --python-version 3.10 --abi cp310`。
> 2. **加了 `--no-deps` 只拿到 10 个 wheel（5.97 MB）** —— 服务器实需 34 个，装的时候必然失败。`--no-deps` 不能用。
> 3. **跨平台下载时 marker 按"打包机"求值** —— `-r requirements.txt` 在 Windows 上跑，`httptools / uvloop / websockets / pyyaml` 一个都不下载，**且 pip 不报错**。必须显式点名这 4 个包。
>
> **附带一条**：`colorama`（25 KB，`click` 的 Windows-only 依赖）会被带进闭包——在 Linux 上装了无害，不值得为它加过滤。

#### 18.7.3 前端库实测

| 库 | 版本 | 产物 | 体积 | sha256 |
|---|---|---|---|---|
| marked | **18.4.0** | `lib/marked.umd.js` | 57,464 B（gzip 17.5 KB） | `ab94b9fb8f0be18b3f0e3e25982653014149e36edde6a16367e327f10e273bdc` |
| dompurify | **3.5.0** | `dist/purify.min.js` | 30,839 B（gzip 12.3 KB） | `f69a46022ab1f53e969c8ebbca98172c8995785a9b3be72ea4a12d25b1a1bf67 |

**三个实测发现**：

1. **marked 18.x 的包里没有 `marked.min.js`**。文件清单只有 `lib/marked.umd.js` 和 `lib/marked.esm.js`；按老教程取 `marked.min.js` → **HTTP 404**。正确做法是取 UMD 构建后自己改名。
2. **`marked.umd.js` 含 `?.` / `??` / `class` 等现代语法** → 需要 2020 年以后的浏览器。
3. **两个文件都是 UMD 包装**，可直接 `<script>` 引入，全局名分别是 `marked` 和 `DOMPurify`；文件内**没有任何运行期的外部请求**（唯一的外部域名是注释里的 `github.com`）。

### 18.8 自动打标实测

**语料**：19 条真实内容（trafilatura 2.4.0 实际输出）——AI 分享页 4 条（豆包 / DeepSeek / 元宝 / WorkBuddy）+ 少数派 6 条 + MDN 中文 7 条 + Python 官方文档 1 条 + CSDN 1 条。**每条由人工阅读后标注**，作为基准。

#### 18.8.1 六策略对比

| 策略 | 精确率 | 召回率 | F1 | 完全正确 | 空标签 | 平均标签数 |
|---|---|---|---|---|---|---|
| A 全部标签（领域+类型） | 83% | 65% | 73% | 7/19 | 0 | 1.5 |
| **B 只打领域标签 ★** | **93%** | **76%** | **83%** | **11/19** | **0** | **1.4** |
| C 全部标签 + 宽松相对阈值 | 68% | 73% | 70% | 6/19 | 0 | 2.1 |
| D 只打领域 + 上限 3 个 | 86% | 76% | 81% | 11/19 | 0 | 1.5 |
| E 只打领域 + 无标题加权 | 82% | 70% | 75% | 9/19 | 0 | 1.5 |
| F 只打领域 + 无域名兜底 | 92% | 73% | 81% | 10/19 | **1** | 1.4 |
| G 只打领域 + 无 engine 规则 | 92% | 67% | 77% | 9/19 | 0 | 1.3 |

参数：`threshold=3.0`、`max_tags=2`、`min_ratio=0.6`、`title_bonus=6.0`、`lead_bonus=2.0`。

#### 18.8.2 策略B 逐条结果（11 条完全正确）

| 内容 | 打出的标签 |
|---|---|
| 豆包分享页 | ✅ `AI` `编程` |
| WorkBuddy 分享页 | ✅ `AI` `操作系统` `编程` |
| sspai 119705 | ✅ `操作系统` `效率工具` |
| MDN 的 HTML / Elements / Global_attributes / Attributes / Cheatsheet / Date_and_time_formats（6 条） | ✅ `前端` |
| Python 官方文档 | ✅ `编程` |
| CSDN 文章 | ✅ `职场` |

**6 条漏标**（打出的标签都对，只是少了）：

| 内容 | 打出 | 漏了 | 原因 |
|---|---|---|---|
| DeepSeek 分享页 | `AI` | `开源` | 正文短，`开源` 一个强特征词都没出现 |
| 元宝分享页 | `AI` `设计` | `效率工具` | 同上 |
| sspai 119762 | `开源` `效率工具` | `AI` | 正文讲开源项目，AI 词太少 |
| sspai 119231 | `AI` | `效率工具` | 标题里的 `工具` 是弱词，权重不够 |
| sspai 119784 | `硬件` | `效率工具` | 正文只讲硬件监控软件的功能 |
| MDN Responsive_images | `前端` | `设计` | 与 `前端` 竞争，只取 2 个名额 |

**2 条误标**（打出的标签里有错的）：

| 内容 | 金标 | 打成 | 原因 |
|---|---|---|---|
| sspai 119592 | `前端` `开源` | `前端` `编程` | 讲 Ladybird 浏览器项目，`Rust`/`源码`/`编译器` 密集出现，`编程` 分数压过 `开源` |
| sspai 119782 | `开源` `效率工具` | `开源` `操作系统` | 下载器跨平台，`Windows`/`macOS`/`Android` 全都列举了一遍 |

**漏标 6 : 误标 2** 这个比例是有意取舍的结果——见 §5.4.8。

#### 18.8.3 类型标签为什么被放弃

单独统计策略A 里的 TYPE 标签部分：**精确率 0%，召回率 0%**。全部 3 条类型标签都是误标：

| 内容 | 误标的类型标签 | 为什么错 |
|---|---|---|
| sspai 119705 | `经验分享` | 是配置教程 |
| MDN Cheatsheet | `官方文档` | 是速查表 |
| MDN Date_and_time_formats | `观点` | 是参考手册 |

**这类标签靠的是作者语气和意图，关键词表达不出来**，不是调参能救的。

#### 18.8.4 一次失败的改法（诚实记录）

试过把「操作系统」的裸平台名（`Linux`/`macOS`/`Windows`/`iOS`/`Android`）从强特征词降为弱特征词——理由是"跨平台工具只是列举了平台名，不等于讲操作系统"。**结果：指标完全没变（92%/67%/77%），而且把一条误标换成了另一条误标**（sspai 119782 从 `开源+操作系统` 变成 `开源+前端`，`前端` 更离谱）。

**结论：这条改法不成立，已回退。** 记在这里是因为它说明了一个边界——**纯关键词打标在"平台名只是顺带提到"的场景下没有可靠解**。

#### 18.8.5 样本质量的诚实声明

- **19 条是小样本**。它足以支撑"能跑、方向对、不会疯狂过打"三个结论，**不足以**证明"对所有内容都准"。
- **样本分布不均衡**：MDN 7 条 + 少数派 6 条占了 68%，而且 MDN 7 条全是「前端」同域内容，等于给了这个域额外权重。
- **AI 分享页只有 4 条**，且是 4 个不同站点各 1 条。
- 人工标注由我（模型）阅读后给出，**存在主观性**。不同人标可能不完全一致，**没有第二个人复核**，所以精确率/召回率本身有 ±5% 的标注噪声。

---

## 19. 决策记录

**23 项决策已全部拍板**，下面记录结果和落点。

| # | 事项 | 决定 | 落点 |
|---|---|---|---|
| 1 | **鉴权** | **纯 Basic Auth**，删掉 `X-Token` 层 | §12.2、§13、§14.1（删 `tokens.txt`）、§7.1、§10.5 |
| 2 | **删除策略** | **保留 + 标记**，取消 confirm 步骤；环形上限 **200 条**，超限删最旧的**已拉走**条目 | §1、§4.3、§4.4、§7.5、§9.1、§9.2、§11.5、§11.6、§14.6、§15 P4、§16 |
| 3 | **仓库路径** | `M:\idea_center-master`；采集站产物进 `ref-data/idea/`（**C 类源**），拉取脚本放 `ref-data/pull/` | §10.3、§10.4、§10.5 |
| 4 | **列表排序 / 分页** | **时间倒序**（最新在上）；**每页最多 200 条**（done + pulled + failed 合计 200 条） | §7.2、§9.1、§9.2 |
| 5 | **在线下载** | **要**，按钮放**正文区右上角** | §7.3、§9.1、§15 P5 |
| 6 | **词表维护** | **只随代码/文件发布，不提供网页编辑**（决策 20 已修订此条）：词表写死在 `app/tagwords.txt` 或代码里，改词表=改文件后重启；**删掉网页「编辑词表」按钮** | §5.4.3、§7.4.1、§9.6、§9.7 |
| 7 | **部署脚本** | **方案 B**：连系统加固（ufw / swap / 时区）一起打包；**改 SSH 端口 / 禁密码 / 禁 root 保持手工** | §14.4.1、§15 P7 |
| 8 | **gone/ 日志** | **留着** | §4.4、§11.4 |
| 9 | **同步脚本文件名** | **用服务器 id**（`20261201-143022-a3f9.md`） | §7.3、§10.4 |
| 10 | **`kind` 字段** | **暂不做** | §6.6 |
| **11** | **统一配置文件** | **所有配置信息（用户名、密码、路径、上限值……）放进一个文件** `config.ini`，用户手改即可 | **§3.1（新增章节）**、§12.2、§14.1、§14.4.1、§3 |
| **12** | **删除的时间维度** | **删掉"超期 30 天"两条规则**——删除**只用上限控制**（环形上限 200 条 + `failed/` 上限 50 条），**不用时间超期控制** | **§11.1、§11.7（新增）、§14.6、§16、§15**、§4.2、§4.3、§7.5、§10.6 |
| **13** | **服务器 Python 版本** | **不预设**——**本地是什么环境，远程服务器就装什么环境** | §14.7.1、§16、§19 表 C |
| **14** | **SSH 加固** | **本阶段不管**（不改端口、不禁密码、不禁 root）——维持决策 7 的"手工做"，但**连"以后做"都不排进计划** | §3、§14.4.1 |
| **15** | **retry 的 id** | **保留原有 id 和 `created`**（重试的是同一条提交，不是新的一条） | §7.5 |
| **16** | **本地 demo 三件套** | **已删除**（前端清理）：`demo.html` / `demo-data.js` / `本地预览.bat` 移除；`static/` 只保留 `index.html` + `app.css` + `app.js` + `marked.min.js` + `purify.min.js` + `vendor.txt`，由后端/nginx 直接提供，**配合真实后端联调** | §9、§9.5 |
| **17** | **配置怎么落地** | 用户名密码**写进那个统一配置文件** `config.ini`，由 `deploy.sh` 读它生成 `.htpasswd` | §3.1、§12.2、§14.4.1 |
| **18** | **标签允许为空** | **取消"标签恒不为空"的承诺**——自动打标打不出、或你手动清空，标签就是空数组，这是合法状态；**取消"一键清空回自动"**，清空即留空 | §5.4、§5.4.6、§5.4.7、§7.4、§9.3.1、§9.6、§9.7 |
| **19** | **标题可手动修改** | 左侧名字是**标题（title）不是标签**；标题**必须可手改**（行内 ✎），只改 front-matter.title，不动正文、不改文件名、不影响 sha256；标题也可为空 | **§5.2.3、§9.3.2（新增）、§7.4、§9.2** |
| **20** | **删除词表网页编辑** | 不给用户手动编辑词表：**删掉前端「编辑词表」按钮、弹层、`GET/PUT /api/tagwords`**；词表随代码发布（硬编码或只读文件），改词表=改代码/文件后重启 | **§7.4.1、§9.6、§9.7**、§19 |
| **21** | **回收站** | 删除先移入 `data/trash/`（正文 + sidecar 元信息），**30 天**后可恢复；在回收站里手动删除 = 彻底删正文（写 gone 日志）；`maintain.py` 每天清理超期条目。全部条目（待拉取/已拉走/失败）都能删，不再要求 `?force=1` | **§4、§7.5、§11.1、§14.6** |
| **22** | **批量删除** | 工具栏新增【批量】按钮进入勾选模式（每项前复选框 + 全选 + 已选计数）；【移入回收站】前**弹框确认**；逐条走 `DELETE /api/items/<id>` | **§9.2** |
| **23** | **回收站批量操作** | 回收站弹层内每条前有复选框 + 【全选】+ 已选计数，支持【批量恢复】/【批量彻底删除】，操作前弹框确认。**注意：这是系统自己的 `data/trash/`，不是 Windows 回收站** | **§9.2、§4** |

**另外两个已经明确排除的方向**：

| 项 | 决定 | 说明 |
|---|---|---|
| **千问 / ChatGPT / Claude 适配器** | **都不做** | ChatGPT 本机超时（WinError 10060）、Claude 403 地区限制、Kimi 样本无效、千问样本过期（§18.5）。**没有实测依据的东西不写进方案** |
| **md 上传** | **已实现**（`.md`/`.markdown`）；PDF 等仍不接收 | §7.6、§17.1 |

**还剩什么需要你提供**（不影响方案定稿，只影响我能不能直接写代码）：

| # | 事项 | 为什么需要 |
|---|---|---|
| A | **服务器 SSH 是否已配好**（密钥登录？端口改过没有？） | 写 `deploy.sh` 时要知道能不能直接 ssh 上去、要不要先修 SSH 配置。**决策 14 已定"本阶段不管 SSH 加固"**——所以这条只影响"我怎么把 bundle 传上去" |
| B | **`config.ini` 里的用户名和密码** | 我不替你定用户名和密码（要用你自己的）。**但你只要在 `config.ini` 里填好就行**，代码不需要知道具体值 |
| C | ~~**服务器上 Python 版本**~~ | **已作废**（决策 13）：不预设——部署前 `python3 -V` 看一眼，把版本填进打包命令的 `--python-version` / `--abi` 即可（§14.7.1） |
| D | **`config.ini` 里的服务器路径是否沿用默认值** | 默认值按 `/srv/idea/...` 写死了。**如果你想改目录结构，改 `config.ini` 就行**——这是把配置抽出来的目的 |

---

## 附：核心取舍

1. **离线部署可行，且是纯配置活**。实测：34 个应用依赖 + 1 个引导用 `pip` = **35 个 wheel / 18.48 MB**，**全部有 Linux cp310 manylinux wheel**（零个 sdist、零个 Windows wheel），一次性拷上，`pip install --no-index` 装完，服务器**再也不碰 PyPI**。前端两个 JS 库 vendored 到 `static/`（合计 87 KB），页面**零 CDN 外链**。真正的坑有五个（全部已实测并给出解法）：① Windows 上打包要给 `--platform manylinux*` 参数；② **不能用 `--no-deps`**（只拿到 10 个 wheel）；③ **跨平台时 marker 按打包机求值**，Linux-only 可选件要显式点名；④ **`python3 -m venv` 缺 `ensurepip`**，要走 `--without-pip` + pip wheel 自举（`--ignore-installed` 不能省）；⑤ marked 18.x 没有 `marked.min.js` 这个文件名。
2. **"离线"指的是不依赖公共仓库，不是服务器断网**。服务器**必须**能出网去抓豆包/DeepSeek（业务本质决定），也**必须**能出网让 certbot 续期（Let's Encrypt 的验证模型决定）。能摆脱的只有 PyPI / npm / CDN 这三类**第三方依赖源**——这才是"不能一直连网"的正解。
3. **列表页不用"扫全量"，也不用"少读字段"——是不打开多余的文件**。实测证明"只读 front-matter 所以几毫秒"是**错的归因**：固定开销在 `open()`（0.19 ms/文件），不在读多少字节。所以改成**先切片再打开**，打开次数固定 ≤200，与库里总数无关。
4. **在线下载是 10 行的加法，且不新增任何状态**。复用已有的 `GET /api/items/<id>`，加一个 `?dl=1` 和一个 `Content-Disposition` 头。它的定位是**即时通道**，不替代 cron。
5. **同步脚本的 sha256 跳过逻辑有一个会静默丢数据的 bug 已修**：跳过下载 ≠ 跳过报告。不调 `/pulled` 的话，服务器会一直以为你没收到——直到环形上限把它清掉——而你本地其实早就有了。
6. **双层鉴权（Basic + X-Token）已简化为纯 Basic Auth**。少 20 行应用层代码、少一个概念、少一个配置文件，同步脚本从 `-H "X-Token: ..."` 变成 `-u user:pass`。代价是没有"登出"和"会话过期"——单人自用无所谓。
7. **标签用关键词打标，不用模型，也不用分类模型**。实测 19 条语料：精确率 93%、召回率 76%、**这 19 条上** 0 条空标签（**这是样本里的结果，不是保证**——决策 18 已明确标签允许为空，别的内容打不出来就是空数组）。**关键是相对筛选 + 证据门槛 + 标题加权**这三样，不是词表调得多细。类型标签（教程/经验分享/观点）实测精确率 0%，**已放弃**——这类判断靠作者语气，关键词表达不出来。AI 分享页靠 `engine` 字段直接判定，绕开正文猜词（§5.4）。
8. **服务器是管道，不是仓库**。拉走的内容**留在服务器上**（可回看、可改标签），删不删由**自动机制**决定——**环形上限 200 条**（主闸门）+ 磁盘水位 > 85% 的兜底（§11.1），**不靠你点按钮**，也**不按时间删**（决策 12）。**代价是服务器上多留一份副本**——一份几 KB 的 md，200 条也就十几 MB。**换来的是"随时能回去看、能改标签"**，这比省十几 MB 值。
9. **"拉走后能改标签"这条价值，必须靠同步脚本的第 2 趟才成立**。`sha256` 只覆盖正文，**改标签不改正文 → 哈希不变 → 第 1 趟会以为"本地已是最新版"而跳过**，标签的变更就永远传不回本地。修法**不新增接口、不新增字段**：第 2 趟用已有的 `GET /api/items?state=pulled`，**比对 `tags`**（按集合比，不按顺序），不一致就重下覆盖；本地缺文件也顺手补下载（免费自愈）。**这一趟覆盖后不调 `/pulled`**——那本清单记的是"拉走"事件，不是"更新"事件。

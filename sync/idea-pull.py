#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""idea-pull.py —— 采集站本地同步脚本（方案 §10）

从采集站把 md 拉回本地 ``ref-data/idea/``（C 类源），跑在 cron / 任务计划里。

两趟（§10.2）：

  第 1 趟  GET /api/items?state=done     —— 拉"还没拉走"的
  第 2 趟  GET /api/items?state=pulled   —— 把服务器上改过的**标签**带回来

四条不能破的规则：

  1. **先落盘，再报告**：``POST /pulled`` 必须排在 ``os.replace`` 之后。
     反过来写，脚本在这两步之间被 kill → 这条永久丢数据（两边都没有）。
  2. **跳过下载 ≠ 跳过报告**：本地已有同 sha256 → 不重下，但**照样调 /pulled**。
     否则服务器以为你没收到，条目一直挂在"待拉取"里。
  3. **校验通过才移进正式目录**：新文件先落 ``pull/.tmp-idea/``，
     sha256 对上才 ``os.replace`` 进 ``ref-data/idea/``——正式目录永远只有完整文件。
  4. **本地已有的文件一律不删**：服务器只保留最近 200 条（环形上限），
     本地保留全部历史。整批替换会清空历史（§10.2「整批替换的陷阱」）。

落盘文件名 = 服务器 id（决策 9）：``<id>.md``，一一对应，永不冲突。

配置：``pull/config.ini``（本地副本，格式和服务器上的一样）——
      [site] base_url / [auth] username / password
      **绝不能进 git**（里面有明文密码）。

依赖：只用标准库（urllib）。不装 jq，不读环境变量，不读 ~/.netrc。
"""
import argparse
import base64
import configparser
import datetime
import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_NAME = "config.ini"
SRC_NAME = "idea"                 # 源目录名（决策 3：ref-data/idea/）
TMP_NAME = ".tmp-idea"            # 临时目录名（放 pull/ 里，不占顶层）
PAGE_LIMIT = 200                  # 列表每页最多多少条（§7.2）
USER_AGENT = "idea-pull/1.0"


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------


def log(msg):
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def now_stamp():
    """批次号：2026-12-05T14:30:12+08:00（本地时间，带偏移）。"""
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def split_frontmatter(md):
    """拆成 (fm_dict, body)。

    ⚠️ 口径必须和服务器的 app/frontmatter.py **完全一致**，
       否则本地算出来的 sha256 和服务器对不上（§10.2「本地怎么算这个 sha256」）。

    规则：行 0 是 ``---``，到下一个单独成行的 ``---`` 之间是 front-matter；
    正文 = 之后的内容，**去掉开头的空行**。
    """
    md = (md or "").replace("\r\n", "\n").replace("\r", "\n")
    if md.startswith("\ufeff"):
        md = md[1:]
    if not md.startswith("---"):
        return {}, md
    lines = md.split("\n")
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end == -1:
        return {}, md
    return _parse_fm_block("\n".join(lines[1:end])), "\n".join(lines[end + 1:]).lstrip("\n")


def _parse_fm_block(block):
    fm = {}
    for line in block.split("\n"):
        if ":" not in line:
            continue
        k, _sep, v = line.partition(":")
        v = v.strip()
        if v.startswith("["):
            try:
                fm[k.strip()] = json.loads(v)
                continue
            except Exception:
                pass
        fm[k.strip()] = v
    return fm


def sha_of(md):
    """正文哈希——和服务器 sha256_of_body 同一口径（§5.2）。"""
    _fm, body = split_frontmatter(md)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def file_sha(path):
    """整个文件的字节哈希（仓库清单 .ledger 用的就是这一口径，§10.3）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def same_tags(a, b):
    """标签按**集合**比，不按顺序比（§10.2）。

    标签顺序不代表任何含义：["AI","设计"] 和 ["设计","AI"] 是同一组。
    """
    return set(a or []) == set(b or [])


def as_tags(value):
    """把 front-matter 里的 tags 规整成 list。"""
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            got = json.loads(value)
            return got if isinstance(got, list) else ([got] if got else [])
        except Exception:
            return [value] if value else []
    return []


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------


class Config(object):
    def __init__(self, path):
        self.path = path
        cp = configparser.ConfigParser(interpolation=None)
        if not cp.read(path, encoding="utf-8"):
            raise SystemExit("找不到配置文件：%s" % path)
        self.base_url = cp.get("site", "base_url", fallback="").rstrip("/")
        self.username = cp.get("auth", "username", fallback="")
        self.password = cp.get("auth", "password", fallback="")
        if not self.base_url:
            raise SystemExit("配置文件里没有 [site] base_url：%s" % path)
        if not self.username:
            raise SystemExit("配置文件里没有 [auth] username：%s" % path)

    def auth_header(self):
        raw = ("%s:%s" % (self.username, self.password)).encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, code, message=""):
        Exception.__init__(self, "HTTP %s %s" % (code, message))
        self.code = code
        self.message = message


def request(cfg, url, method="GET", timeout=30):
    """发一个请求。返回 (status, body_text)。

    鉴权走 Basic Auth（决策 1）——凭据从 config.ini 读，不硬编码。
    """
    req = urllib.request.Request(url, method=method)
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", "application/json")
    req.add_header("Authorization", cfg.auth_header())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        raise ApiError(e.code, body[:200])
    except urllib.error.URLError as e:
        raise ApiError(0, str(e.reason))


def api_get_json(cfg, path):
    status, body = request(cfg, cfg.base_url + path)
    if status != 200:
        raise ApiError(status, body[:200])
    return json.loads(body)


# --------------------------------------------------------------------------
# 本地状态
# --------------------------------------------------------------------------


class Local(object):
    """本地源目录的视图（只读文件头，不读全文——§10.2 第 2 趟成本说明）。"""

    def __init__(self, src_dir, tmp_dir):
        self.src_dir = src_dir
        self.tmp_dir = tmp_dir
        self.local_sha = {}     # id -> 正文 sha256
        self.local_tags = {}    # id -> [标签]
        self.local_files = {}   # id -> 文件名

    def scan(self):
        """扫本地源目录，建立 id -> (正文 sha, tags) 的索引。"""
        self.local_sha.clear()
        self.local_tags.clear()
        self.local_files.clear()
        if not os.path.isdir(self.src_dir):
            return
        for fn in sorted(os.listdir(self.src_dir)):
            if not fn.endswith(".md"):
                continue
            id_ = fn[:-3]
            path = os.path.join(self.src_dir, fn)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    md = f.read()
            except OSError:
                continue
            fm, _body = split_frontmatter(md)
            self.local_sha[id_] = sha_of(md)
            self.local_tags[id_] = as_tags(fm.get("tags"))
            self.local_files[id_] = fn

    def remember(self, id_, fn, md):
        """下载/覆盖成功后增量更新索引（不必全量重扫）。"""
        fm, _body = split_frontmatter(md)
        self.local_sha[id_] = sha_of(md)
        self.local_tags[id_] = as_tags(fm.get("tags"))
        self.local_files[id_] = fn

    def path_of(self, id_):
        """落盘路径：已有同名文件就覆盖它，不加 .1 后缀（§10.6）。"""
        return os.path.join(self.src_dir, self.local_files.get(id_, id_ + ".md"))


# --------------------------------------------------------------------------
# 下载
# --------------------------------------------------------------------------


def fetch_text(cfg, id_):
    """GET /api/items/<id> → md 全文。"""
    url = cfg.base_url + "/api/items/" + urllib.parse.quote(id_)
    status, body = request(cfg, url)
    if status != 200:
        raise ApiError(status, body[:200])
    return body


def stage(cfg, local, id_):
    """下载并写进临时目录，返回 (tmp_path, md_text, sha)。

    ⚠️ **不直接写进正式目录**——正式目录里永远只有完整的文件（§10.2）。
    调用方校验 sha256 通过后才 os.replace 移进去。
    """
    md = fetch_text(cfg, id_)
    got = sha_of(md)
    if not os.path.isdir(local.tmp_dir):
        os.makedirs(local.tmp_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=local.tmp_dir, prefix=".pull-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(md)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return tmp, md, got


def commit(tmp, dest):
    """把临时文件原子移进正式目录。"""
    os.replace(tmp, dest)


def post_pulled(cfg, id_):
    """告诉服务器"这条我收到了"。"""
    request(cfg, cfg.base_url + "/api/items/" + urllib.parse.quote(id_) + "/pulled",
            method="POST")


# --------------------------------------------------------------------------
# 第 1 趟：拉还没拉走的
# --------------------------------------------------------------------------


def fetch_all(cfg, state):
    """翻页拉完某个 state 的全部条目。"""
    items = []
    offset = 0
    while True:
        path = "/api/items?state=%s&limit=%d&offset=%d" % (
            urllib.parse.quote(state), PAGE_LIMIT, offset)
        data = api_get_json(cfg, path)
        page = data.get("items") or []
        total = data.get("total", 0)
        items.extend(page)
        offset += len(page)
        if not page or offset >= total:
            break
    return items


def pass1(cfg, local, stats, problems, dry_run=False):
    """第 1 趟：拉没收到过的。

    dry_run=True 时**只统计、不下载、不落盘、不调 /pulled**——
    GET 是只读的可以照发；下载（stage/commit）和 POST /pulled 一律跳过。
    """
    items = fetch_all(cfg, "done")
    stats["listed"] = len(items)

    for it in items:
        id_ = it.get("id")
        if not id_:
            continue
        want_sha = it.get("sha256") or ""

        # 命中相同 sha256 → 不重下，但**照样调 /pulled**（§10.2）
        if want_sha and local.local_sha.get(id_) == want_sha:
            stats["skipped"] += 1
            if dry_run:
                stats["would_report"] += 1
                continue
            try:
                post_pulled(cfg, id_)
                stats["reported"] += 1
            except ApiError as e:
                stats["failed"] += 1
                problems.append("  failed  pulled %s  HTTP %s" % (id_, e.code))
            continue

        if dry_run:
            stats["would_download"] += 1
            continue

        # 本地有同 id 但 sha 不同 → 服务器是更新过的版本 → 直接覆盖（不加 .1 后缀）
        # 本地没有 → 新拉
        dest = local.path_of(id_)
        tmp = None
        got = None
        md = None
        for attempt in (1, 2):
            try:
                tmp, md, got = stage(cfg, local, id_)
                break
            except ApiError as e:
                if e.code == 404:
                    stats["failed"] += 1
                    problems.append("  failed  %s  HTTP 404（已被删）" % id_)
                    break
                if attempt == 2:
                    stats["failed"] += 1
                    problems.append("  failed  %s  HTTP %s %s"
                                    % (id_, e.code, e.message))
                    break
                problems.append("  retry   %s  HTTP %s %s" % (id_, e.code, e.message))
        if tmp is None:
            continue

        # 校验：正文哈希必须和服务器说的一致，不一致 → 不调 /pulled
        if want_sha and got != want_sha:
            stats["failed"] += 1
            problems.append("  failed  %s  sha256 不一致（传输截断？）" % id_)
            os.remove(tmp)
            continue

        # 先落盘（原子移进正式目录）
        commit(tmp, dest)
        stats["downloaded"] += 1
        try:
            stats["bytes"] += os.path.getsize(dest)
        except OSError:
            pass
        local.remember(id_, os.path.basename(dest), md)

        # ⚠️ 顺序不能反：**先落盘，再报告**
        try:
            post_pulled(cfg, id_)
            stats["reported"] += 1
        except ApiError as e:
            stats["failed"] += 1
            problems.append("  failed  pulled %s  HTTP %s" % (id_, e.code))


# --------------------------------------------------------------------------
# 第 2 趟：把服务器上改过的标签带回来
# --------------------------------------------------------------------------


def pass2(cfg, local, stats, problems, dry_run=False):
    """第 2 趟：服务器上已拉走、但标签可能被改过的条目。

    比对的是 **tags**，不是 sha256（正文哈希对标签变更不敏感）。
    这一趟**不调 /pulled**（已经是 pulled 状态，再调会在
    done/_index.tsv 里多出一行重复记录）。

    dry_run=True 时只统计、不下载、不落盘。
    """
    items = fetch_all(cfg, "pulled")
    stats["listed2"] = len(items)

    for it in items:
        id_ = it.get("id")
        if not id_:
            continue
        server_tags = as_tags(it.get("tags"))
        want_sha = it.get("sha256") or ""

        if id_ not in local.local_files:
            # 本地缺文件 → **补下载**（免费的修复机制：本地误删 / 落盘失败）
            if dry_run:
                stats["would_repair"] += 1
                continue
            dest = os.path.join(local.src_dir, id_ + ".md")
            try:
                tmp, md, got = stage(cfg, local, id_)
            except ApiError as e:
                stats["failed"] += 1
                problems.append("  failed  repair %s  HTTP %s" % (id_, e.code))
                continue
            if want_sha and got != want_sha:
                stats["failed"] += 1
                problems.append("  failed  repair %s  sha256 不一致" % id_)
                os.remove(tmp)
                continue
            commit(tmp, dest)
            stats["repaired"] += 1
            try:
                stats["bytes"] += os.path.getsize(dest)
            except OSError:
                pass
            local.remember(id_, id_ + ".md", md)
            continue

        if same_tags(local.local_tags.get(id_), server_tags):
            stats["same2"] += 1
            continue

        if dry_run:
            stats["would_retag"] += 1
            continue

        # 标签不一样 → 重下覆盖本地
        dest = local.path_of(id_)
        try:
            tmp, md, got = stage(cfg, local, id_)
        except ApiError as e:
            stats["failed"] += 1
            problems.append("  failed  retag %s  HTTP %s" % (id_, e.code))
            continue
        if want_sha and got != want_sha:
            stats["failed"] += 1
            problems.append("  failed  retag %s  sha256 不一致" % id_)
            os.remove(tmp)
            continue
        commit(tmp, dest)
        stats["retagged"] += 1
        try:
            stats["bytes"] += os.path.getsize(dest)
        except OSError:
            pass
        local.remember(id_, os.path.basename(dest), md)


# --------------------------------------------------------------------------
# 清单（仓库 C 类源的 .ledger/<源名>.tsv）
# --------------------------------------------------------------------------


def write_ledger(repo_root, src_dir, name):
    """生成 ref-data/.ledger/<源名>.now.tsv（仓库 README「清单：生成与比对」的口径）。

    列序：sha256 \\t 大小 \\t 相对路径 —— 和仓库给的那段脚本一致。
    """
    rows = []
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".writing"))
        for f in sorted(files):
            p = os.path.join(root, f)
            rel = os.path.relpath(p, src_dir).replace(os.sep, "/")
            try:
                rows.append((rel, file_sha(p), os.path.getsize(p)))
            except OSError:
                continue
    rows.sort()
    ledger_dir = os.path.join(repo_root, "ref-data", ".ledger")
    if not os.path.isdir(ledger_dir):
        os.makedirs(ledger_dir, exist_ok=True)
    out = os.path.join(ledger_dir, name + ".now.tsv")
    with open(out, "w", encoding="utf-8", newline="\n") as fp:
        for rel, h, sz in rows:
            fp.write("%s\t%d\t%s\n" % (h, sz, rel))
    return out, len(rows)


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------


def main(argv=None):
    ap = argparse.ArgumentParser(description="采集站本地同步脚本（§10）")
    ap.add_argument("--config", default=os.path.join(HERE, CFG_NAME),
                    help="配置文件路径（默认：脚本同目录的 config.ini）")
    ap.add_argument("--repo", default=None,
                    help="仓库根目录（默认：脚本所在目录的上上级）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只读：不下载、不落盘、不调 /pulled")
    args = ap.parse_args(argv)

    cfg = Config(args.config)

    # 仓库根：脚本在 <repo>/ref-data/pull/ 里 → 上上级是仓库根
    repo_root = args.repo or os.path.dirname(os.path.dirname(HERE))
    src_dir = os.path.join(repo_root, "ref-data", SRC_NAME)
    pull_dir = os.path.join(repo_root, "ref-data", "pull")
    tmp_dir = os.path.join(pull_dir, TMP_NAME)

    started = now_stamp()
    stats = {"listed": 0, "listed2": 0, "downloaded": 0, "skipped": 0,
             "reported": 0, "failed": 0, "bytes": 0, "repaired": 0,
             "retagged": 0, "same2": 0,
             "would_download": 0, "would_report": 0,
             "would_repair": 0, "would_retag": 0}
    problems = []

    log("=== idea-pull 开始 %s ===" % started)
    if args.dry_run:
        log("    ** dry-run：只读，不下载、不落盘、不调 /pulled **")
    log("    服务器：%s" % cfg.base_url)
    log("    源目录：%s" % src_dir)

    if not args.dry_run:
        if not os.path.isdir(pull_dir):
            os.makedirs(pull_dir, exist_ok=True)
        if not os.path.isdir(src_dir):
            os.makedirs(src_dir, exist_ok=True)

    local = Local(src_dir, tmp_dir)
    local.scan()
    log("    本地现有 %d 个 md" % len(local.local_files))

    # 网络不通 → 立即退出，不调任何写接口（§10.6）
    try:
        pass1(cfg, local, stats, problems, dry_run=args.dry_run)
        pass2(cfg, local, stats, problems, dry_run=args.dry_run)
    except ApiError as e:
        if e.code == 0:
            log("!! 网络不通：%s" % e.message)
            log("!! 未调用任何写接口，直接退出")
            return 2
        raise

    # 清单
    ledger_path = None
    ledger_n = 0
    if not args.dry_run:
        ledger_path, ledger_n = write_ledger(repo_root, src_dir, SRC_NAME)

    # 日志：pull/<源名>-<时间戳>.log（仓库 README「拉取脚本的约定」）
    stamp_file = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = os.path.join(pull_dir, "%s-%s.log" % (SRC_NAME, stamp_file))
    if not args.dry_run:
        total_local = len(local.local_files)
        body = []
        body.append("源: %s" % SRC_NAME)
        body.append("服务器: %s" % cfg.base_url)
        body.append("开始: %s" % started)
        body.append("结束: %s" % now_stamp())
        body.append("批次号: %s" % started)
        body.append("")
        body.append("第 1 趟 state=done   待拉取 %d 条" % stats["listed"])
        body.append("第 2 趟 state=pulled 已拉走 %d 条" % stats["listed2"])
        body.append("")
        body.append("请求数量: %d" % (stats["listed"] + stats["listed2"]))
        body.append("新增(下载): %d" % stats["downloaded"])
        body.append("补下载(修复): %d" % stats["repaired"])
        body.append("标签更新(覆盖): %d" % stats["retagged"])
        body.append("跳过(同 sha256): %d" % stats["skipped"])
        body.append("标签一致(第2趟跳过): %d" % stats["same2"])
        body.append("已报告 pulled: %d" % stats["reported"])
        body.append("失败: %d" % stats["failed"])
        body.append("总字节: %d" % stats["bytes"])
        body.append("本地目录现有: %d 条" % total_local)
        if ledger_path:
            rel = os.path.relpath(ledger_path, repo_root).replace(os.sep, "/")
            body.append("清单: %s（%d 个文件）" % (rel, ledger_n))
        body.append("")
        if problems:
            body.append("失败明细：")
            body.extend(problems)
        with open(log_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(body) + "\n")

    log("")
    if args.dry_run:
        log("[dry-run] 第 1 趟将下载 %d 条、将报告 pulled %d 条（同 sha256 跳过 %d 条）"
            % (stats["would_download"], stats["would_report"], stats["skipped"]))
        log("[dry-run] 第 2 趟将补下载 %d 条、将更新标签 %d 条（标签一致 %d 条）"
            % (stats["would_repair"], stats["would_retag"], stats["same2"]))
        log("[dry-run] 未写任何文件、未调用任何写接口；本地目录仍是 %d 条"
            % len(local.local_files))
    else:
        log("本次新增 %d 条，补下载 %d 条，标签更新 %d 条，跳过 %d 条"
            % (stats["downloaded"], stats["repaired"], stats["retagged"], stats["skipped"]))
        log("已报告 pulled %d 条，失败 %d 条" % (stats["reported"], stats["failed"]))
        log("本地目录现有 %d 条（历史都在，K 通常远大于 N）" % len(local.local_files))
    if problems:
        log("失败明细：")
        for ln in problems:
            log(ln)
    if not args.dry_run:
        log("日志：%s" % log_path)
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except ApiError as e:
        log("!! %s" % e)
        sys.exit(2)

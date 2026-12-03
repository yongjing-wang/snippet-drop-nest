# -*- coding: utf-8 -*-
"""目录读写：queue / done / failed / gone（方案 §4）

没有数据库，接口就是目录操作 + 文件读写的薄封装。

三条铁律：
  1. 所有写入一律 tmp + os.replace（§4.3）
  2. 状态转移全是原子改名（§4.3）
  3. 排序/状态判定靠 listdir，不打开文件（§7.2「先切页、再打开」）
"""
import datetime
import json
import os
import re
import secrets
import shutil
import time

from . import frontmatter

# 通用文件名安全检查：id 形如 20261201-143022-a3f9
_ID_RE = re.compile(r"^[0-9A-Za-z_.-]{1,64}$")


def now_iso():
    """本地时区的 ISO 时间（带 +08:00 这样的偏移）。"""
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def new_id():
    """生成 id：<YYYYMMDD>-<HHMMSS>-<4位随机hex>（§4.1）。

    时间前缀保证 ls 自然有序——这个排序就是列表的默认排序依据。
    """
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    return "%s-%s" % (stamp, secrets.token_hex(2))


def id_to_created(id_):
    """从 id 还原 created（ISO 格式）。retry 靠它保住原始提交时间（决策 15）。"""
    m = re.match(r"^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", id_ or "")
    if not m:
        return now_iso()
    y, mo, d, hh, mm, ss = (int(x) for x in m.groups())
    try:
        dt = datetime.datetime(y, mo, d, hh, mm, ss, tzinfo=datetime.timezone.utc)
        # id 用的是本地时间，去掉 UTC 偏移后按本地时区解释
        local = datetime.datetime(y, mo, d, hh, mm, ss)
        return local.astimezone().replace(microsecond=0).isoformat()
    except ValueError:
        return now_iso()


# ---------------------------------------------------------------- 原子写


def write_atomic(path, content, encoding="utf-8"):
    """tmp + os.replace 写文件（§4.3 铁律 1）。

    先写同目录的 .tmp 文件，flush + fsync 后 os.replace 覆盖目标——
    列表页永远不会读到写了一半的文件。
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, ".%s.tmp" % os.path.basename(path))
    data = content.encode(encoding) if isinstance(content, str) else content
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)
    return path


def append_line(path, line):
    """追加一行（_index.tsv / gone 日志）。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")


# ---------------------------------------------------------------- URL 处理


def normalize_url(url):
    """URL 规范化（§7.1）：
      去掉 fragment、去掉末尾的 /、排序 query 参数、统一 scheme 与 host 小写。
    """
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    netloc = (parts.netloc or "").lower()
    # netloc 里可能有 user:pass@host，去掉凭证
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((scheme, netloc, path, query, ""))


def url_domain(url):
    """取域名（失败条目也要显示域名，§8.3）。"""
    from urllib.parse import urlsplit
    try:
        netloc = urlsplit(url or "").netloc
    except ValueError:
        return ""
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]
    return netloc.lower()


# ---------------------------------------------------------------- 扫描


def list_ids(directory, suffix=".md"):
    """列出目录下以 suffix 结尾的文件主干（不打开文件）。"""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return [n[:-len(suffix)] for n in names if n.endswith(suffix)]


def list_queue_ids(queue_dir):
    try:
        names = os.listdir(queue_dir)
    except OSError:
        return []
    return [n[:-4] for n in names if n.endswith(".url")]


def read_queue_url(queue_dir, id_):
    """读 queue/<id>.url 的裸 URL（queue 里没有 front-matter，§7.1）。"""
    path = os.path.join(queue_dir, "%s.url" % id_)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return ""
    return lines[0].strip() if lines else ""


def write_queue_url(queue_dir, id_, url):
    """写 queue/<id>.url（裸 URL，一行）。"""
    path = os.path.join(queue_dir, "%s.url" % id_)
    write_atomic(path, url.strip() + "\n")
    return path


def state_of_done(done_dir):
    """一次 listdir 同时拿到 done/ 的 id 集合和已拉走集合（零次文件打开，§7.2）。"""
    try:
        names = os.listdir(done_dir)
    except OSError:
        return [], set()
    ids = [n[:-3] for n in names if n.endswith(".md")]
    pulled = {n[:-7] for n in names if n.endswith(".pulled")}
    return ids, pulled


def md_path(directory, id_):
    return os.path.join(directory, "%s.md" % id_)


def read_md(directory, id_):
    """读完整 md 文本。"""
    path = md_path(directory, id_)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


# ---------------------------------------------------------------- 去重


def collect_known_sources(done_dir, queue_dir):
    """收集已知 source URL（去重用，§7.1）。

    done/*.md 比对 front-matter 的 source 字段；
    queue/*.url 直接读裸 URL 原文（queue 里没有 front-matter）。
    failed/ **不参与**去重——允许重新提交同一个链接。
    """
    known = {}

    # 1) done/
    ids, _pulled = state_of_done(done_dir)
    for id_ in ids:
        fm = frontmatter.read_frontmatter(md_path(done_dir, id_))
        src = fm.get("source") or ""
        if src:
            known[normalize_url(src)] = {"id": id_, "status": "done"}

    # 2) queue/（裸 URL，读第一行）
    for id_ in list_queue_ids(queue_dir):
        url = read_queue_url(queue_dir, id_)
        if url:
            known.setdefault(normalize_url(url), {"id": id_, "status": "queue"})

    return known


# ---------------------------------------------------------------- gone 日志


def log_gone(gone_dir, record):
    """写 gone/<YYYY-MM>.log（一行一条 JSON，§4.4）。

    ⚠️ 顺序铁律：**先写 gone 日志，再删文件**（§11.5）。
    """
    month = datetime.datetime.now().strftime("%Y-%m")
    path = os.path.join(gone_dir, "%s.log" % month)
    os.makedirs(gone_dir, exist_ok=True)
    append_line(path, json.dumps(record, ensure_ascii=False))


def gone_record(id_, fm, reason="deleted"):
    """构造 gone 记录。"""
    return {
        "id": id_,
        "title": (fm or {}).get("title") or "",
        "source": (fm or {}).get("source") or "",
        "goned_at": now_iso(),
        "reason": reason,
    }


# ---------------------------------------------------------------- _index.tsv


def append_index(done_dir, id_, sha256, pulled_at=None):
    """追加一行到 done/_index.tsv（三列：id / sha256 / 拉走时间，§11.6）。"""
    path = os.path.join(done_dir, "_index.tsv")
    append_line(path, "%s\t%s\t%s" % (id_, sha256 or "", pulled_at or now_iso()))
    return path


# ---------------------------------------------------------------- 标记


def touch_pulled(done_dir, id_):
    """touch done/<id>.pulled（空文件即标记，§4.3）。"""
    path = os.path.join(done_dir, "%s.pulled" % id_)
    with open(path, "w", encoding="utf-8"):
        pass
    return path


def is_pulled(done_dir, id_):
    return os.path.exists(os.path.join(done_dir, "%s.pulled" % id_))


# ---------------------------------------------------------------- 删除


def remove_item(directory, id_, remove_pulled=False, done_dir=None):
    """删一条记录的 md（+ 可选 .pulled）。不写 gone 日志——调用方负责。"""
    removed = []
    path = md_path(directory, id_)
    if os.path.exists(path):
        os.remove(path)
        removed.append(path)
    if remove_pulled and done_dir:
        p = os.path.join(done_dir, "%s.pulled" % id_)
        if os.path.exists(p):
            os.remove(p)
            removed.append(p)
    return removed


# ---------------------------------------------------------------- 回收站
#
# 删除不再是「直接删正文」，而是把 md 移进 data/trash/，旁边放一个
# <id>.json 记原目录、是否已拉走、删除时间。30 天后由 maintain 彻底删。
#
# 为什么用 sidecar 而不是往 front-matter 里塞字段：
#   恢复时要把文件原样搬回 done/ 或 failed/，front-matter 里多出来的
#   trashed_at / original_state 会污染正文索引（sha256 不含 front-matter，
#   但 _index.tsv / 拉取脚本读的是 front-matter）。sidecar 完全外部。


def trash_meta_path(trash_dir, id_):
    return os.path.join(trash_dir, "%s.json" % id_)


def list_trash_ids(trash_dir):
    """回收站里的 id（只认 .md，不打开文件）。"""
    return list_ids(trash_dir, ".md")


def read_trash_meta(trash_dir, id_):
    """读回收站的 sidecar 元信息；坏文件/缺失返回空 dict。"""
    path = trash_meta_path(trash_dir, id_)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def trash_days_left(trash_dir, id_, keep_days):
    """距离自动清理还剩几天（向上取整，最少 0）。

    sidecar 缺失时退回文件 mtime——保证老条目也会被清理，不会永久滞留。
    """
    meta = read_trash_meta(trash_dir, id_)
    trashed_at = (meta or {}).get("trashed_at") or ""
    dt = None
    try:
        dt = datetime.datetime.fromisoformat(trashed_at)
    except (TypeError, ValueError):
        dt = None
    if dt is None:
        try:
            dt = datetime.datetime.fromtimestamp(
                os.path.getmtime(md_path(trash_dir, id_))).astimezone()
        except OSError:
            return keep_days
    if dt.tzinfo is None:
        dt = dt.astimezone()
    now = datetime.datetime.now().astimezone()
    left = keep_days - (now - dt).total_seconds() / 86400.0
    # 向上取整：只剩 0.2 天也算「1 天」
    return max(0, int(-(-left // 1)))


def trash_item(cfg, id_, where, path):
    """把 done/ 或 failed/ 的条目移进回收站（保留正文 + sidecar 元信息）。

    `where` 是原目录（"done" / "failed"），恢复时按它搬回去。
    返回写进 sidecar 的元信息字典。
    """
    os.makedirs(cfg.trash_dir, exist_ok=True)
    fm = frontmatter.read_frontmatter(path)
    meta = {
        "id": id_,
        "title": fm.get("title") or "",
        "source": fm.get("source") or "",
        "domain": fm.get("domain") or "",
        "created": fm.get("created") or "",
        "words": fm.get("words") if isinstance(fm.get("words"), int) else 0,
        "original_state": where,
        "pulled": bool(where == "done" and is_pulled(cfg.done_dir, id_)),
        "trashed_at": now_iso(),
    }
    safe_move(path, md_path(cfg.trash_dir, id_))
    # .pulled 标记不跟着搬：是否已拉走记在 sidecar 里，恢复时再补回。
    # 留在 done/ 会变成孤儿标记（maintain 也会清，但这里顺手清干净）。
    if where == "done":
        p = os.path.join(cfg.done_dir, "%s.pulled" % id_)
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass
    write_atomic(trash_meta_path(cfg.trash_dir, id_),
                 json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def restore_trash(cfg, id_):
    """从回收站恢复：搬回原目录（done/ 或 failed/）。

    返回 (where, meta)；回收站里没有这条时返回 (None, {})。
    """
    src = md_path(cfg.trash_dir, id_)
    if not os.path.exists(src):
        return None, {}
    meta = read_trash_meta(cfg.trash_dir, id_)
    where = meta.get("original_state") or "done"
    dst_dir = cfg.failed_dir if where == "failed" else cfg.done_dir
    os.makedirs(dst_dir, exist_ok=True)
    safe_move(src, md_path(dst_dir, id_))
    if where != "failed" and meta.get("pulled"):
        touch_pulled(cfg.done_dir, id_)
    _remove_file(trash_meta_path(cfg.trash_dir, id_))
    return where, meta


def purge_trash(cfg, id_):
    """彻底删除回收站里的一条——**这是真的删正文**。

    done/ 来源的条目先写 gone 日志再删（§11.5）；failed/ 来源的不写
    （§11.7，失败条目本来就没有正文可记）。
    返回 sidecar 元信息；回收站里没有这条时返回 {}。
    """
    src = md_path(cfg.trash_dir, id_)
    if not os.path.exists(src):
        return {}
    meta = read_trash_meta(cfg.trash_dir, id_)
    if (meta.get("original_state") or "done") != "failed":
        fm = frontmatter.read_frontmatter(src)
        log_gone(cfg.gone_dir, gone_record(id_, fm, reason="manual"))
    _remove_file(src)
    _remove_file(trash_meta_path(cfg.trash_dir, id_))
    return meta


def _remove_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def cleanup_trash(cfg, dry_run=False):
    """回收站中超过 trash_keep_days 天的条目彻底删除（每日维护调用）。"""
    removed = []
    for id_ in sorted(list_trash_ids(cfg.trash_dir)):
        if trash_days_left(cfg.trash_dir, id_, cfg.trash_keep_days) > 0:
            continue
        if not dry_run:
            purge_trash(cfg, id_)
        removed.append(id_)
    return removed


def cleanup_tmp(directory, older_than_seconds=86400):
    """清理残留的 .tmp 文件（超过 1 天的才删，避免删掉正在写的，§4.3）。"""
    now = time.time()
    removed = []
    try:
        names = os.listdir(directory)
    except OSError:
        return removed
    for n in names:
        if not (n.endswith(".tmp") or n.startswith(".")):
            continue
        path = os.path.join(directory, n)
        if not os.path.isfile(path):
            continue
        try:
            if now - os.path.getmtime(path) <= older_than_seconds:
                continue
            os.remove(path)
            removed.append(path)
        except OSError:
            continue
    return removed


def disk_usage_pct(path):
    """磁盘水位百分比（§11.3）。

    Linux 用 os.statvfs（快、无依赖）；Windows 退回 shutil.disk_usage。
    """
    total = free = 0
    try:
        st = os.statvfs(path)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
    except (OSError, AttributeError, ValueError):
        try:
            usage = shutil.disk_usage(path)
            total = usage.total
            free = usage.free
        except OSError:
            return 0
    if not total:
        return 0
    used = total - free
    return int(round(used * 100.0 / total))


def safe_move(src, dst):
    """原子改名（os.replace）。跨设备时退化成 shutil.move。"""
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(src, dst)


def valid_id(id_):
    """id 合法性检查——防止路径穿越。"""
    return bool(id_) and bool(_ID_RE.match(id_)) and ".." not in id_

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
    """一次 listdir 同时拿到 done/ 的 id、已拉走集合、上传集合。

    上传集合靠零字节标记 done/<id>.upload —— 和 .pulled 一样是目录即状态，
    不依赖 data/uploads/ 里的原文件是否存在（原文件被删后条目仍是 uploaded）。
    """
    try:
        names = os.listdir(done_dir)
    except OSError:
        return [], set(), set()
    ids = [n[:-3] for n in names if n.endswith(".md")]
    pulled = {n[:-7] for n in names if n.endswith(".pulled")}
    uploaded = {n[:-7] for n in names if n.endswith(".upload")}
    return ids, pulled, uploaded


def md_path(directory, id_):
    return os.path.join(directory, "%s.md" % id_)


# ---------------------------------------------------------------- 上传原文件
#
# data/uploads/<id>.<ext> 存上传时的原始字节；done/<id>.md 是为了让列表/
# 预览/回收站沿用既有目录契约而生成的处理稿。两者共用同一个 id。


def upload_path(uploads_dir, id_, ext):
    return os.path.join(uploads_dir, "%s.%s" % (id_, ext.lstrip(".")))


def list_upload_ids(uploads_dir):
    """uploads/ 里的 id（去掉扩展名；只认文件，不打开）。"""
    try:
        names = os.listdir(uploads_dir)
    except OSError:
        return []
    ids = []
    for n in names:
        if n.startswith(".") or "." not in n:
            continue
        ids.append(n.rsplit(".", 1)[0])
    return ids


def find_upload(uploads_dir, id_):
    """按 id 找原始文件（扩展名由上传文件决定，不猜）。

    返回完整路径；没有则返回空串。id 已由 valid_id 校验过，不会穿越。
    """
    prefix = "%s." % id_
    try:
        names = os.listdir(uploads_dir)
    except OSError:
        return ""
    for n in names:
        if n.startswith(prefix) and not n.startswith("."):
            path = os.path.join(uploads_dir, n)
            # 只认普通文件：目录、.files、symlink 都不算原始文件。
            # 拒绝 symlink：否则攻击者把 uploads/<id>.md 指到任意文件，
            # /api/items/<id>/file 就会把它读出去。
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            return path
    return ""


def remove_upload(uploads_dir, id_):
    """删掉某条上传的原始文件（幂等）。返回被删路径或空串。"""
    path = find_upload(uploads_dir, id_)
    if path:
        _remove_file(path)
    return path


# ---------------------------------------------------------------- 压缩包解压产物


def archive_dir(archives_dir, id_):
    return os.path.join(archives_dir, id_)


def archive_files_dir(archives_dir, id_):
    return os.path.join(archive_dir(archives_dir, id_), "files")


def archive_manifest_path(archives_dir, id_):
    return os.path.join(archive_dir(archives_dir, id_), "manifest.json")


def read_archive_manifest(archives_dir, id_):
    path = archive_manifest_path(archives_dir, id_)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remove_archive(archives_dir, id_):
    """删掉整份解压产物（幂等）。"""
    path = archive_dir(archives_dir, id_)
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.exists(path):
        _remove_file(path)
    return path


def archive_trash_path(trash_dir, id_):
    return os.path.join(trash_dir, "%s.archive" % id_)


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
    ids, _pulled, _uploaded = state_of_done(done_dir)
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


def collect_known_sha(done_dir):
    """收集 done/ 里所有正文的 sha256（上传去重用）。

    sha256 是「front-matter 之后正文」的哈希（§5.2），所以 URL 抓取条目和
    上传文档同口径比较；同一条内容被 URL 抓过一次，再上传 md 也算重复。
    """
    known = {}
    ids, _pulled, _uploaded = state_of_done(done_dir)
    for id_ in ids:
        fm = frontmatter.read_frontmatter(md_path(done_dir, id_))
        sha = fm.get("sha256") or ""
        if sha:
            known.setdefault(str(sha), id_)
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
    """构造 gone 记录。

    上传条目额外记 format/filename/size（URL 条目保持原 5 个键，qa_format 依赖）；
    size 做 int 容错，坏 front-matter 不把维护脚本带崩。
    """
    fm = fm or {}
    rec = {
        "id": id_,
        "title": fm.get("title") or "",
        "source": fm.get("source") or "",
        "goned_at": now_iso(),
        "reason": reason,
    }
    for key in ("format", "filename"):
        if fm.get(key) not in (None, ""):
            rec[key] = fm.get(key)
    if fm.get("size") not in (None, ""):
        try:
            rec["size"] = int(fm.get("size"))
        except (TypeError, ValueError):
            rec["size"] = 0
    return rec


# ---------------------------------------------------------------- _index.tsv


def append_index(done_dir, id_, sha256, pulled_at=None):
    """追加一行到 done/_index.tsv（三列：id / sha256 / 拉走时间，§11.6）。"""
    path = os.path.join(done_dir, "_index.tsv")
    append_line(path, "%s\t%s\t%s" % (id_, sha256 or "", pulled_at or now_iso()))
    return path


# ---------------------------------------------------------------- 标记


def touch_pulled(done_dir, id_):
    """touch done/<id>.pulled（空文件即标记，§4.3）。"""
    os.makedirs(done_dir, exist_ok=True)
    path = os.path.join(done_dir, "%s.pulled" % id_)
    with open(path, "w", encoding="utf-8"):
        pass
    return path


def is_pulled(done_dir, id_):
    return os.path.exists(os.path.join(done_dir, "%s.pulled" % id_))


def upload_marker_path(done_dir, id_):
    return os.path.join(done_dir, "%s.upload" % id_)


def touch_uploaded(done_dir, id_):
    """touch done/<id>.upload（零字节标记：这条是上传文档，不参与抓取/拉取）。"""
    os.makedirs(done_dir, exist_ok=True)
    path = upload_marker_path(done_dir, id_)
    with open(path, "w", encoding="utf-8"):
        pass
    return path


def is_uploaded(done_dir, id_):
    return os.path.exists(upload_marker_path(done_dir, id_))


def remove_upload_marker(done_dir, id_):
    _remove_file(upload_marker_path(done_dir, id_))
    # 兼容历史命名（如果曾经有 trash 侧 .upload 标记）——这里只清 done/。
    return None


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


def trash_upload_path(trash_dir, id_, ext):
    """回收站里原始文件的名字：<id>.<ext>.upload。

    ⚠️ 不能以 .md 结尾：`list_trash_ids()` 是靠 ".md" 后缀认条目的，
    原始文件叫 <id>.upload.md 会被回收站列表当成第二个条目（id 还带 .upload）。
    把 .upload 放最后，既避开 .md，也和 <id>.json sidecar 区分得开。
    """
    return os.path.join(trash_dir, "%s.%s.upload" % (id_, ext.lstrip(".")))


def find_trash_upload(trash_dir, id_):
    """按 id 找回收站里的原始文件（sidecar 缺失时兜底）。

    名字形如 <id>.<ext>.upload。
    """
    prefix = "%s." % id_
    try:
        names = os.listdir(trash_dir)
    except OSError:
        return ""
    for n in names:
        # <id>.upload 是上传状态标记，不是原文件（原文件是 <id>.<ext>.upload）
        if n == "%s.upload" % id_:
            continue
        if n.startswith(prefix) and n.endswith(".upload"):
            return os.path.join(trash_dir, n)
    return ""


def trash_item(cfg, id_, where, path):
    """把 done/ 或 failed/ 的条目移进回收站（保留正文 + sidecar 元信息）。

    `where` 是原目录（"done" / "failed"），恢复时按它搬回去。
    上传文档的原始文件 data/uploads/<id>.<ext> 也一起移进 trash/，
    否则回收站恢复后 /file 端点就找不到原文件了（孤儿）。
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
        "format": fm.get("format") or "",
        "origin": fm.get("origin") or "",
        "filename": fm.get("filename") or "",
        "size": fm.get("size") if isinstance(fm.get("size"), int) else 0,
        "entries": fm.get("entries") if isinstance(fm.get("entries"), int) else 0,
        "original_state": where,
        "pulled": bool(where == "done" and is_pulled(cfg.done_dir, id_)),
        "trashed_at": now_iso(),
    }

    # 原始文件：sidecar 里记扩展名，恢复/彻底删除用。
    orig = find_upload(cfg.uploads_dir, id_)
    if orig:
        meta["upload_ext"] = orig.rsplit(".", 1)[-1]
    marker_src = upload_marker_path(cfg.done_dir, id_)
    marker_dst = os.path.join(cfg.trash_dir, "%s.upload" % id_)
    archive_src = archive_dir(cfg.archives_dir, id_)
    archive_dst = archive_trash_path(cfg.trash_dir, id_)
    if os.path.isdir(archive_src):
        meta["archive"] = True

    # 顺序：sidecar → md → 标记 → raw。
    # 万一中途失败，按相反顺序把已搬走的东西搬回去，并删掉 sidecar；
    # raw 放在最后，保证崩溃时不会出现「raw 已在 trash、md 却还在 done」的
    # 永久孤儿 .upload。
    meta_path = trash_meta_path(cfg.trash_dir, id_)
    write_atomic(meta_path, json.dumps(meta, ensure_ascii=False, indent=2))
    moved = []
    try:
        safe_move(path, md_path(cfg.trash_dir, id_))
        moved.append((path, md_path(cfg.trash_dir, id_)))
        if os.path.exists(marker_src):
            safe_move(marker_src, marker_dst)
            moved.append((marker_src, marker_dst))
        if orig:
            raw_dst = trash_upload_path(cfg.trash_dir, id_,
                                        meta["upload_ext"])
            safe_move(orig, raw_dst)
            moved.append((orig, raw_dst))
        if os.path.isdir(archive_src):
            safe_move(archive_src, archive_dst)
            moved.append((archive_src, archive_dst))
    except OSError:
        for src, dst in reversed(moved):
            try:
                safe_move(dst, src)
            except OSError:
                pass
        _remove_file(meta_path)
        raise

    # .pulled 标记不跟着搬：是否已拉走记在 sidecar 里，恢复时再补回。
    # 留在 done/ 会变成孤儿标记（maintain 也会清，但这里顺手清干净）。
    if where == "done":
        p = os.path.join(cfg.done_dir, "%s.pulled" % id_)
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass
    return meta


def restore_trash(cfg, id_):
    """从回收站恢复：搬回原目录（done/ 或 failed/），原始文件搬回 uploads/。

    返回 (where, meta)；回收站里没有这条时返回 (None, {})。
    meta["uploaded"] 告诉路由层恢复后的 state 是 uploaded 还是 done/pulled。
    """
    src = md_path(cfg.trash_dir, id_)
    if not os.path.exists(src):
        return None, {}
    meta = read_trash_meta(cfg.trash_dir, id_)
    where = meta.get("original_state") or "done"
    dst_dir = cfg.failed_dir if where == "failed" else cfg.done_dir
    os.makedirs(dst_dir, exist_ok=True)

    # 原始文件：只允许白名单扩展名，未知值一律回落 md（防止被篡改的
    # sidecar 把任意后缀写进 uploads/）。缺失时扫 trash/ 兜底。
    # ⚠️ "txt" 必须在这里：纯文本录入的原始文件就是 <id>.txt，漏掉它会让
    #    恢复后的文件名被改成 <id>.md（内容还在，但扩展名被悄悄抹掉）。
    allowed = ("md", "markdown", "zip", "txt")
    ext = (meta.get("upload_ext") or "").lstrip(".").lower()
    if ext not in allowed:
        ext = ""
    up_src = (trash_upload_path(cfg.trash_dir, id_, ext)
              if ext else find_trash_upload(cfg.trash_dir, id_))
    if ext and not os.path.exists(up_src):
        up_src = find_trash_upload(cfg.trash_dir, id_)
        # sidecar 里的 upload_ext 和磁盘上的真实名字不一致（被篡改/旧版本
        # 写入错误扩展名）→ 以磁盘上的名字为准，否则恢复后扩展名会漂移。
        if up_src:
            ext = ""
    fm = frontmatter.read_frontmatter(src)
    marker_src = os.path.join(cfg.trash_dir, "%s.upload" % id_)
    uploaded = ((fm.get("origin") == "upload") or bool(up_src)
                or os.path.exists(marker_src))
    if up_src and os.path.exists(up_src):
        if not ext:
            base = os.path.basename(up_src)
            ext = base[len(id_) + 1:].rsplit(".upload", 1)[0].lower()
        if ext not in allowed:
            ext = "md"
        os.makedirs(cfg.uploads_dir, exist_ok=True)
        safe_move(up_src, upload_path(cfg.uploads_dir, id_, ext))
    archive_trashed = archive_trash_path(cfg.trash_dir, id_)
    if os.path.isdir(archive_trashed):
        os.makedirs(cfg.archives_dir, exist_ok=True)
        safe_move(archive_trashed, archive_dir(cfg.archives_dir, id_))
    meta["uploaded"] = uploaded

    safe_move(src, md_path(dst_dir, id_))
    if where != "failed" and uploaded:
        if os.path.exists(marker_src):
            safe_move(marker_src, upload_marker_path(cfg.done_dir, id_))
        else:
            touch_uploaded(cfg.done_dir, id_)
    if where != "failed" and meta.get("pulled"):
        touch_pulled(cfg.done_dir, id_)
    _remove_file(trash_meta_path(cfg.trash_dir, id_))
    return where, meta


def purge_trash(cfg, id_):
    """彻底删除回收站里的一条——**这是真的删正文**。

    done/ 来源的条目先写 gone 日志再删（§11.5）；failed/ 来源的不写
    （§11.7，失败条目本来就没有正文可记）。
    上传文档的原始文件也一起删，回收站里不留 orphan。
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
    _remove_file(find_trash_upload(cfg.trash_dir, id_))
    _remove_file(os.path.join(cfg.trash_dir, "%s.upload" % id_))
    _remove_tree(archive_trash_path(cfg.trash_dir, id_))
    return meta


def _remove_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _remove_tree(path):
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.exists(path):
        _remove_file(path)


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


def cleanup_orphan_archives(archives_dir, done_dir, older_than_seconds=86400,
                            dry_run=False):
    """清掉没有 done md / 上传标记的 data/archives/<id>/ 目录。

    只删超过 1 天的，避免与正在上传/解压的 zip 抢跑；dry_run 只报告。
    """
    now = time.time()
    done_ids = set(list_ids(done_dir, ".md"))
    _ids, _pulled, uploaded = state_of_done(done_dir)
    kept = done_ids | uploaded
    removed = []
    try:
        names = os.listdir(archives_dir)
    except OSError:
        return removed
    for n in names:
        path = os.path.join(archives_dir, n)
        if not os.path.isdir(path) or n in kept:
            continue
        try:
            if now - os.path.getmtime(path) <= older_than_seconds:
                continue
            if not dry_run:
                shutil.rmtree(path, ignore_errors=True)
            removed.append(path)
        except OSError:
            continue
    return removed


def cleanup_orphan_uploads(uploads_dir, done_dir, older_than_seconds=86400,
                           dry_run=False):
    """清掉既没有 done/<id>.md 也没有 done/<id>.upload 标记的原始文件。

    只删超过 1 天的：上传接口先写原始文件、再写 md/标记，如果维护恰好
    在中间跑，不能把正在上传的文件当成孤儿删掉。dry_run 只返回将删除的路径。
    """
    now = time.time()
    done_ids = set(list_ids(done_dir, ".md"))
    _ids, _pulled, uploaded = state_of_done(done_dir)
    kept = done_ids | uploaded
    removed = []
    try:
        names = os.listdir(uploads_dir)
    except OSError:
        return removed
    for n in names:
        if n.startswith(".") or "." not in n:
            continue
        id_ = n.rsplit(".", 1)[0]
        if id_ in kept:
            continue
        path = os.path.join(uploads_dir, n)
        try:
            if now - os.path.getmtime(path) <= older_than_seconds:
                continue
            if not dry_run:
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
    """原子改名（os.replace）。跨设备时退化成 shutil.move。

    ⚠️ 先确保目标父目录存在：运行中 data/ 被删后，队列文件还在内存/旧目录，
    目标 done/failed/trash/archives 可能已经不存在；没有这一步就会 WinError 3。
    """
    parent = os.path.dirname(os.path.abspath(dst))
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(src, dst)


def valid_id(id_):
    """id 合法性检查——防止路径穿越。"""
    return bool(id_) and bool(_ID_RE.match(id_)) and ".." not in id_

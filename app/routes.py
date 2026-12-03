# -*- coding: utf-8 -*-
"""接口层（方案 §7）——没有数据库，接口就是目录操作的薄封装。

契约（前端 static/app.js 依赖这些，缺一个页面就崩）：
    POST   /api/links            {urls:[...]} → {accepted, duplicated, rejected}
    GET    /api/items?state=&limit=&offset= → {items, total, limit, offset}
    GET    /api/items/<id>       → 完整 md 文本（?dl=1 加下载头）
    PATCH  /api/items/<id>/tags  {tags:[...]} → {"ok":true}
    PATCH  /api/items/<id>/title {title:"..."} → {"ok":true}
    POST   /api/items/<id>/pulled
    POST   /api/items/<id>/retry
    DELETE /api/items/<id>       → 移入回收站（trash/），不删正文
    GET    /api/trash?limit=&offset= → {items, total, limit, offset}
    POST   /api/trash/<id>/restore → 从回收站恢复
    DELETE /api/trash/<id>       → 彻底删除（真的删正文）
    DELETE /api/trash            → 清空回收站
    GET    /api/health
    GET    /api/stats

鉴权：**应用层一行鉴权代码都没有**——全部由 nginx 的 auth_basic 完成（§12.2）。
"""
import os
import urllib.parse

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from . import frontmatter, store
from .config import get_config

router = APIRouter()

# 允许的协议（§7.1 的 rejected.reason）
_ALLOWED_SCHEMES = ("http", "https")


# ---------------------------------------------------------------- 请求体


class LinksBody(BaseModel):
    urls: list = Field(default_factory=list)


class TagsBody(BaseModel):
    tags: list = Field(default_factory=list)


class TitleBody(BaseModel):
    title: str = ""


# ---------------------------------------------------------------- 工具


def _cfg():
    return get_config()


def _check_id(id_):
    if not store.valid_id(id_):
        raise HTTPException(status_code=400, detail="非法的 id")
    return id_


def _locate(id_):
    """id 在 done/ 还是 failed/？返回 ("done"|"failed", path) 或 (None, None)。"""
    cfg = _cfg()
    p = store.md_path(cfg.done_dir, id_)
    if os.path.exists(p):
        return "done", p
    p = store.md_path(cfg.failed_dir, id_)
    if os.path.exists(p):
        return "failed", p
    return None, None


# ---------------------------------------------------------------- 7.1 提交


@router.post("/api/links")
def submit_links(body: LinksBody):
    """提交链接（一次最多 max_urls 条）。

    去重：扫 done/*.md 的 front-matter 比对 source，再扫 queue/*.url 的裸 URL。
    failed/ **不参与**去重——允许重新提交同一个链接（§7.1）。
    """
    cfg = _cfg()
    urls = [str(u).strip() for u in (body.urls or [])]
    urls = [u for u in urls if u]
    if not urls:
        raise HTTPException(status_code=400, detail="没有可提交的链接")
    if len(urls) > cfg.max_urls:
        raise HTTPException(status_code=400,
                            detail="一次最多 %d 条（收到 %d 条）"
                                   % (cfg.max_urls, len(urls)))

    known = store.collect_known_sources(cfg.done_dir, cfg.queue_dir)

    accepted, duplicated, rejected = [], [], []
    for raw in urls:
        norm = store.normalize_url(raw)
        reason = _url_problem(norm)
        if reason:
            rejected.append({"url": raw, "reason": reason})
            continue
        if norm in known:
            entry = known[norm]
            duplicated.append({"id": entry["id"], "status": entry["status"]})
            continue
        id_ = store.new_id()
        store.write_queue_url(cfg.queue_dir, id_, norm)
        known[norm] = {"id": id_, "status": "queue"}
        accepted.append({"id": id_, "url": norm})

    return {"accepted": accepted, "duplicated": duplicated, "rejected": rejected}


def _url_problem(norm):
    """判断 URL 能不能提交。返回原因字符串，None 表示没问题。

    ⚠️ 去重发生在**规范化之后**——`normalize_url` 已经去过 fragment、
    末尾斜杠、排序过 query，所以"同一个链接的两种写法"会被正确识别为重复。
    """
    if not norm:
        return "invalid_url"
    parts = urllib.parse.urlsplit(norm)
    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        return "unsupported_scheme"
    host = parts.netloc.split("@")[-1].split(":")[0]
    if not host or "." not in host:
        return "invalid_url"
    if host.endswith("."):
        return "invalid_url"
    return None


# ---------------------------------------------------------------- 7.2 列表


@router.get("/api/items")
def list_items(state: str = Query(default=""), limit: int = Query(default=0),
                offset: int = Query(default=0)):
    """列表页数据源。

    实现："**先切页、再打开**"——只读当前页需要的那几条的 front-matter，
    不扫全量（打开次数固定 ≤ limit，与库里总数无关，§7.2）。

    state: "" = 全部（done + pulled + failed 合并后统一排序分页）
            done = 没拉走的   pulled = 已拉走的   failed = 失败条目
    """
    cfg = _cfg()
    if limit <= 0:
        limit = cfg.page_size
    limit = min(limit, max(cfg.page_size, cfg.ring_limit))
    if offset < 0:
        offset = 0

    done_ids, pulled = store.state_of_done(cfg.done_dir)
    failed_ids = store.list_ids(cfg.failed_dir, ".md")

    # 合并后的池子，按 id 倒序（id 前缀就是创建时间 → 零成本排序）
    rows = []
    for id_ in done_ids:
        state_ = "pulled" if id_ in pulled else "done"
        if state and state != state_:
            continue
        rows.append((id_, state_, None))
    for id_ in failed_ids:
        if state and state != "failed":
            continue
        rows.append((id_, "failed", id_))

    rows.sort(key=lambda r: r[0], reverse=True)
    total = len(rows)

    page = rows[offset:offset + limit]
    items = []
    for id_, state_, _ in page:
        items.append(_item_json(cfg, id_, state_))

    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _item_json(cfg, id_, state_):
    """一条列表项。失败条目的 error 字段带原因（§7.2）。"""
    if state_ == "failed":
        path = store.md_path(cfg.failed_dir, id_)
    else:
        path = store.md_path(cfg.done_dir, id_)
    fm = {}
    try:
        fm = frontmatter.read_frontmatter(path)
    except OSError:
        fm = {}

    err = None
    if state_ == "failed":
        err = fm.get("detail") or fm.get("error") or "抓取失败"
        if not err:
            err = "抓取失败"

    return {
        "id": id_,
        "title": fm.get("title") or "",
        "source": fm.get("source") or "",
        "domain": fm.get("domain") or "",
        "created": fm.get("created") or "",
        "tags": fm.get("tags") if isinstance(fm.get("tags"), list) else [],
        "words": fm.get("words") if isinstance(fm.get("words"), int) else 0,
        "sha256": fm.get("sha256") or "",
        "state": state_,
        "error": err,
    }


# ---------------------------------------------------------------- 7.3 正文


@router.get("/api/items/{id}")
def get_item(id: str, dl: int = Query(default=0)):
    """返回完整 md（含 front-matter）。?dl=1 加下载头。"""
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            md = f.read()
    except OSError:
        raise HTTPException(status_code=500, detail="读取失败")

    headers = {}
    if dl:
        headers["Content-Disposition"] = 'attachment; filename="%s.md"' % id
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8",
                             headers=headers)


# ---------------------------------------------------------------- 7.4 改标签/标题


@router.patch("/api/items/{id}/tags")
def patch_tags(id: str, body: TagsBody):
    """改标签。同时把 tags_manual 置 true——自动重算从此跳过这条。"""
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")
    if where == "failed":
        raise HTTPException(status_code=400, detail="失败条目没有正文，改不了标签")

    tags = []
    for t in (body.tags or []):
        t = str(t).strip()
        if t and t not in tags:
            tags.append(t)

    md = _read(path)
    new_md = frontmatter.replace_frontmatter_fields(
        md, {"tags": tags, "tags_manual": True})
    store.write_atomic(path, new_md)
    return {"ok": True}


@router.patch("/api/items/{id}/title")
def patch_title(id: str, body: TitleBody):
    """改标题（只改 front-matter，正文不动；不影响 sha256）。"""
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")
    if where == "failed":
        raise HTTPException(status_code=400, detail="失败条目标题是固定的")

    title = (body.title or "").strip()
    md = _read(path)
    new_md = frontmatter.replace_frontmatter_fields(md, {"title": title})
    store.write_atomic(path, new_md)
    return {"ok": True}


# ---------------------------------------------------------------- 7.5 标记/重试/删除


@router.post("/api/items/{id}/pulled")
def mark_pulled(id: str):
    """脚本拉完后调用：touch .pulled + 追加一行到 done/_index.tsv。

    ⚠️ **不删除正文**——拉走只是标记，删除由自动机制触发（§7.5）。
    """
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")
    if where == "failed":
        raise HTTPException(status_code=400, detail="失败条目没有正文")

    fm = frontmatter.read_frontmatter(path)
    sha = fm.get("sha256") or ""
    store.touch_pulled(cfg.done_dir, id)
    store.append_index(cfg.done_dir, id, sha, store.now_iso())
    return {"ok": True, "id": id, "sha256": sha}


@router.post("/api/items/{id}/retry")
def retry_item(id: str):
    """失败任务重试：failed/<id>.md → queue/<id>.url。

    ⚠️ **保留原来的 id 和 created**（决策 15）——重试的是同一条提交。
    URL 从失败说明的 source 字段读回。
    """
    _check_id(id)
    cfg = _cfg()
    path = store.md_path(cfg.failed_dir, id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="这一条不在失败列表里")

    fm = frontmatter.read_frontmatter(path)
    url = (fm.get("source") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="失败记录里没有原始地址")

    store.write_queue_url(cfg.queue_dir, id, url)
    os.remove(path)
    return {"ok": True, "id": id, "url": url,
            "created": fm.get("created") or store.id_to_created(id)}


@router.delete("/api/items/{id}")
def delete_item(id: str, force: int = Query(default=0)):
    """把一条移进回收站（**不区分是否拉走，全部可删**）。

    正文不在这里删——移到 data/trash/，30 天后由 maintain 自动清理；
    在回收站里手动删除才是真的删正文。
    `force` 参数保留只为兼容旧调用，不再作为门槛。
    """
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")

    store.trash_item(cfg, id, where, path)
    return {"ok": True, "id": id}


# ---------------------------------------------------------------- 7.6 回收站


def _trash_json(cfg, id_):
    """回收站列表项（sidecar 缺失时退回读 md 的 front-matter）。"""
    meta = store.read_trash_meta(cfg.trash_dir, id_)
    if not meta:
        fm = frontmatter.read_frontmatter(store.md_path(cfg.trash_dir, id_))
        meta = {
            "title": fm.get("title") or "",
            "source": fm.get("source") or "",
            "domain": fm.get("domain") or "",
            "created": fm.get("created") or "",
            "words": fm.get("words") if isinstance(fm.get("words"), int) else 0,
            "original_state": "done",
            "pulled": False,
            "trashed_at": "",
        }
    return {
        "id": id_,
        "title": meta.get("title") or "",
        "source": meta.get("source") or "",
        "domain": meta.get("domain") or "",
        "created": meta.get("created") or "",
        "words": meta.get("words") if isinstance(meta.get("words"), int) else 0,
        "original_state": meta.get("original_state") or "done",
        "pulled": bool(meta.get("pulled")),
        "trashed_at": meta.get("trashed_at") or "",
        "days_left": store.trash_days_left(cfg.trash_dir, id_, cfg.trash_keep_days),
    }


@router.get("/api/trash")
def list_trash(limit: int = Query(default=0), offset: int = Query(default=0)):
    """回收站列表（按 id 倒序，即最近删除的在前）。"""
    cfg = _cfg()
    if limit <= 0:
        limit = cfg.page_size
    limit = min(limit, max(cfg.page_size, cfg.ring_limit))
    if offset < 0:
        offset = 0

    ids = sorted(store.list_trash_ids(cfg.trash_dir), reverse=True)
    total = len(ids)
    page = ids[offset:offset + limit]
    return {
        "items": [_trash_json(cfg, id_) for id_ in page],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/api/trash/{id}/restore")
def restore_from_trash(id: str):
    """从回收站恢复到原目录（done/ 或 failed/）。"""
    _check_id(id)
    cfg = _cfg()
    where, meta = store.restore_trash(cfg, id)
    if where is None:
        raise HTTPException(status_code=404, detail="回收站里没有这一条")
    if where == "failed":
        state_ = "failed"
    else:
        state_ = "pulled" if meta.get("pulled") else "done"
    return {"ok": True, "id": id, "state": state_}


@router.delete("/api/trash/{id}")
def purge_from_trash(id: str):
    """彻底删除回收站里的一条——**真的删正文**，不可恢复。"""
    _check_id(id)
    cfg = _cfg()
    meta = store.purge_trash(cfg, id)
    if not meta:
        raise HTTPException(status_code=404, detail="回收站里没有这一条")
    return {"ok": True, "id": id}


@router.delete("/api/trash")
def empty_trash():
    """清空回收站（逐条彻底删除）。"""
    cfg = _cfg()
    ids = store.list_trash_ids(cfg.trash_dir)
    for id_ in ids:
        store.purge_trash(cfg, id_)
    return {"ok": True, "removed": len(ids)}


# ---------------------------------------------------------------- 7.7 运维


@router.get("/api/health")
def health():
    """健康检查 + 运维信息（§7.7）。"""
    cfg = _cfg()
    done_ids, pulled = store.state_of_done(cfg.done_dir)
    failed_ids = store.list_ids(cfg.failed_dir, ".md")
    queue_ids = store.list_queue_ids(cfg.queue_dir)
    trash_ids = store.list_trash_ids(cfg.trash_dir)
    disk = store.disk_usage_pct(cfg.data_dir)
    mem_mb = _mem_mb()

    payload = {
        "status": "ok",
        "queue": len(queue_ids),
        "done": len(done_ids) - len(pulled),
        "pulled": len(pulled),
        "failed": len(failed_ids),
        "trash": len(trash_ids),
        "disk_pct": disk,
        "mem_mb": mem_mb,
        "tls_days_left": None,
    }
    if disk >= cfg.disk_clean_pct:
        payload["status"] = "degraded"
        payload["warning"] = "磁盘水位 %d%%，已触发强制清理" % disk
    elif disk >= cfg.disk_pause_pct:
        payload["status"] = "degraded"
        payload["warning"] = "磁盘水位 %d%%，抓取已暂停" % disk
    return payload


@router.get("/api/stats")
def stats():
    """各目录文件数、最早/最晚时间、总字数（§7.7）。"""
    cfg = _cfg()
    done_ids, pulled = store.state_of_done(cfg.done_dir)
    failed_ids = store.list_ids(cfg.failed_dir, ".md")
    queue_ids = store.list_queue_ids(cfg.queue_dir)
    trash_ids = store.list_trash_ids(cfg.trash_dir)

    total_words = 0
    oldest = None
    newest = None
    for id_ in done_ids:
        fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, id_))
        w = fm.get("words")
        if isinstance(w, int):
            total_words += w
        created = fm.get("created") or ""
        if created:
            if oldest is None or created < oldest:
                oldest = created
            if newest is None or created > newest:
                newest = created

    return {
        "queue": len(queue_ids),
        "done": len(done_ids),
        "pulled": len(pulled),
        "failed": len(failed_ids),
        "trash": len(trash_ids),
        "gone_logs": len([n for n in _ls(cfg.gone_dir) if n.endswith(".log")]),
        "total_words": total_words,
        "oldest": oldest,
        "newest": newest,
        "disk_pct": store.disk_usage_pct(cfg.data_dir),
    }


# ---------------------------------------------------------------- 内部


def _read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _ls(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def _mem_mb():
    """进程内存占用（MB）。标准库实现：Linux 读 /proc，Windows 走 ctypes。"""
    # Linux
    try:
        with open("/proc/self/statm", "r") as f:
            pages = int(f.read().split()[1])
        return int(pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024))
    except Exception:
        pass
    # Windows
    if os.name == "nt":
        try:
            import ctypes
            import ctypes.wintypes as wt

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            # ⚠️ GetCurrentProcess 默认返回 c_int，会把伪句柄截断成 -1，
            #    必须显式声明成 c_void_p。
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            handle = k32.GetCurrentProcess()

            c = _PMC()
            c.cb = ctypes.sizeof(c)
            fn = ctypes.windll.psapi.GetProcessMemoryInfo
            fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PMC), wt.DWORD]
            fn.restype = ctypes.c_int
            if fn(handle, ctypes.byref(c), c.cb):
                return int(c.WorkingSetSize / (1024 * 1024))
        except Exception:
            pass
    return 0

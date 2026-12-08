# -*- coding: utf-8 -*-
"""接口层（方案 §7）——没有数据库，接口就是目录操作的薄封装。

契约（前端 static/app.js 依赖这些，缺一个页面就崩）：
    POST   /api/links            {urls:[...]} → {accepted, duplicated, rejected}
    POST   /api/uploads          multipart files[] → {accepted, duplicated, rejected}
    POST   /api/texts            {title, text} → {accepted:[{id,...}], duplicated, rejected}
    GET    /api/items?state=&limit=&offset= → {items, total, limit, offset}
    GET    /api/items/<id>       → 完整 md 文本（?dl=1 加下载头）
    GET    /api/items/<id>/file  → 上传的原始文件（?dl=1 下载；PDF 预览预留）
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
import hashlib
import json
import os
import re
import threading
import urllib.parse

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

try:  # pydantic v2（生产 requirements 用的就是 2.x）
    from pydantic import field_validator
    _validator_v1 = None
except ImportError:  # pragma: no cover - pydantic v1 兜底
    field_validator = None
    from pydantic import validator as _validator_v1

from . import archive, frontmatter, store, textingest
from .config import get_config

router = APIRouter()

# 允许的协议（§7.1 的 rejected.reason）
_ALLOWED_SCHEMES = ("http", "https")

# 上传文档：扩展名 → 存储用的 format。以后加 PDF 就在这里加一行，
# 同时放开前端 accept；路由/存储/去重/回收站都不用改。
_ALLOWED_UPLOAD_EXTS = {
    ".md": "md",
    ".markdown": "md",
    # 本轮只开放 zip；rar/7z/tar 的扩展名位置留在这里，但需要先实现解析/沙箱
    # 再放开，不要直接映射成 format。
    ".zip": "zip",
}

# 原始文件的显式 MIME 表（不用 mimetypes.guess_type：不同平台的注册表/
# mime.types 结果不一致）。只有白名单格式允许 inline 预览；其余即使前端
# 请求 inline，也强制 attachment。
_MEDIA_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "txt": "text/plain; charset=utf-8",
}
_INLINE_FORMATS = ("md", "markdown", "pdf", "png", "jpg", "jpeg",
                   "gif", "webp", "bmp")

# 进程内上传锁：单进程 uvicorn 假设下，把「查重 → 分配 id → 写原文件 + 写
# done md」串起来，避免两个同时上传的请求都通过 sha256 查重后各写一份。
# 多 worker 不在支持范围（与现有 --workers 1 部署一致）。
_UPLOAD_LOCK = threading.Lock()


# ---------------------------------------------------------------- 请求体


class LinksBody(BaseModel):
    urls: list = Field(default_factory=list)


class TagsBody(BaseModel):
    tags: list = Field(default_factory=list)


class TitleBody(BaseModel):
    title: str = ""


class TextBody(BaseModel):
    """纯文本录入（POST /api/texts）。标题可空，正文必填。

    字段带默认空串：请求体里缺 title / text 都不算 422，统一走
    textingest 的判空（空正文 → 400 empty），前端只需要处理一种错误形状。
    显式传 null 也一样按空串处理 —— 否则 pydantic 会回 422，
    前端拿到的是数组形状的 detail，提示词直接变成 "[object Object]"。
    非字符串（数字等）由 pydantic 自己强转或回 422，这里不额外放宽。
    """

    title: str = ""
    text: str = ""

    if field_validator is not None:   # pydantic v2
        @field_validator("title", "text", mode="before")
        @classmethod
        def _null_as_empty(cls, v):
            return "" if v is None else v

    else:   # pragma: no cover - pydantic v1
        @_validator_v1("title", "text", pre=True, allow_reuse=True)
        def _null_as_empty(cls, v):
            return "" if v is None else v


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


# ---------------------------------------------------------------- 7.1b 上传文档


@router.post("/api/uploads")
def upload_documents(files: list[UploadFile] = File(default=[])):
    """上传 Markdown 文档（multipart/form-data，字段名 files，可多文件）。

    每个文件独立返回结果——一个坏文件不影响同批其他文件：
        accepted:  [{index, id, title, filename, format, size}]
        duplicated:[{index, id, filename}]  正文 sha256 已存在（同批 / done/ 都算）
        rejected:  [{index, filename, reason}]
    reason 是稳定枚举：unsupported_type / too_large / empty / invalid_encoding
    / not_text / io_error。index 是客户端上传顺序（0 起），同名文件靠它回填。

    上传文档**不进 worker 队列**：它不是待抓取的 URL，写完就是普通 done 条目，
    与链接一样等待同步脚本拉走（.pulled）。

    请求级限制：
      * 文件数 > upload_max_files → 整批 400；
      * 逐文件累计原始字节 > upload_max_total_bytes → 触发的那一个及其后
        剩余文件都记 rejected reason=too_large（前序合法文件照常入库）。
    """
    cfg = _cfg()
    if not files:
        raise HTTPException(status_code=400, detail="没有收到文件")
    if len(files) > cfg.upload_max_files:
        raise HTTPException(
            status_code=400,
            detail="一次最多上传 %d 个文件（收到 %d 个）"
                   % (cfg.upload_max_files, len(files)))

    # 先做与共享状态无关的读文件/解码/拆 front-matter；锁里只留
    # 「查重 + 分配 id + 两次写」这段临界区。
    prepared, rejected = [], []
    total_bytes = 0
    over_total = False
    for idx, up in enumerate(files):
        filename = _safe_filename(getattr(up, "filename", ""))
        if over_total:
            # 总字节已经越界：后面的文件不再读，直接按 too_large 标记。
            rejected.append({"index": idx, "filename": filename,
                             "reason": "too_large"})
            continue

        ext = os.path.splitext(filename)[1].lower()
        fmt = _ALLOWED_UPLOAD_EXTS.get(ext)
        if not fmt:
            rejected.append({"index": idx, "filename": filename,
                             "reason": "unsupported_type"})
            continue

        data = _read_upload_limited(up, cfg.upload_max_bytes)
        if data is None:
            rejected.append({"index": idx, "filename": filename,
                             "reason": "too_large"})
            continue
        if total_bytes + len(data) > cfg.upload_max_total_bytes:
            over_total = True
            rejected.append({"index": idx, "filename": filename,
                             "reason": "too_large"})
            continue
        total_bytes += len(data)

        if fmt == "zip":
            try:
                plan = archive.inspect(data, cfg)
            except archive.ArchiveError as e:
                rejected.append({"index": idx, "filename": filename,
                                 "reason": e.reason})
                continue
            prepared.append({
                "index": idx,
                "filename": filename,
                "ext": ext,
                "fmt": fmt,
                "data": data,
                "plan": plan,
                "sha": hashlib.sha256(data).hexdigest(),
            })
            continue

        text, reason = _decode_markdown(data)
        if reason:
            rejected.append({"index": idx, "filename": filename,
                             "reason": reason})
            continue

        # 自带 front-matter：只取它的 title/tags，正文用 front-matter 之后的部分，
        # 绝不再拼一层 —— 否则预览里会出现两个 --- 头。
        src_fm, body = frontmatter.split_frontmatter(text)
        prepared.append({
            "index": idx,
            "filename": filename,
            "ext": ext,
            "fmt": fmt,
            "data": data,
            "src_fm": src_fm,
            "body": body,
            "sha": frontmatter.sha256_of_body(body),
        })

    accepted, duplicated = [], []
    with _UPLOAD_LOCK:
        # known 必须在锁内重建：否则两个并发请求会各自拿着一份过期快照，
        # 同时通过查重、各写一份。
        known = store.collect_known_sha(cfg.done_dir)
        for item in prepared:
            idx = item["index"]
            filename = item["filename"]
            ext = item["ext"]
            fmt = item["fmt"]
            data = item["data"]
            sha = item["sha"]
            plan = item.get("plan")

            if sha in known:
                duplicated.append({"index": idx, "id": known[sha],
                                   "filename": filename})
                continue

            id_ = _new_unique_id(cfg)
            if fmt == "zip":
                title = (os.path.splitext(filename)[0].strip()
                         or "压缩包")[:300]
                tags = []
                body = archive.index_body(plan, filename)
            else:
                src_fm = item["src_fm"]
                body = item["body"]
                title = _upload_title(src_fm, body, filename)
                tags = []
                for t in (src_fm.get("tags")
                          if isinstance(src_fm.get("tags"), list) else []):
                    t = str(t).strip()[:64]
                    if t and t not in tags and len(tags) < 20:
                        tags.append(t)

            meta = {
                "id": id_,
                "title": title,
                "source": "",
                "domain": "",
                "created": store.id_to_created(id_),
                "tags": tags,
                "tags_manual": bool(tags),
                "engine": "upload:%s" % fmt,
                "words": frontmatter.count_words(body),
                "sha256": sha,
                "format": fmt,
                "origin": "upload",
                "filename": filename,
                "size": len(data),
            }
            if fmt == "zip":
                meta["entries"] = len(plan["items"])

            # 逐文件 I/O 隔离：raw → (zip) 解压产物/manifest → md → 标记。
            # 任一步失败只回滚本文件，同批其他文件照常入库。
            raw_path = store.upload_path(cfg.uploads_dir, id_, ext)
            files_dir = store.archive_files_dir(cfg.archives_dir, id_)
            try:
                _store_upload(cfg, id_, data, ext, meta, body)
                if fmt == "zip":
                    archive.extract(data, plan, files_dir, cfg)
                    store.write_atomic(
                        store.archive_manifest_path(cfg.archives_dir, id_),
                        json.dumps(
                            archive.manifest(id_, filename, len(data), sha, plan),
                            ensure_ascii=False, indent=2))
            except archive.ArchiveError as e:
                store.remove_upload(cfg.uploads_dir, id_)
                store.remove_archive(cfg.archives_dir, id_)
                store.remove_upload_marker(cfg.done_dir, id_)
                store._remove_file(store.md_path(cfg.done_dir, id_))
                _cleanup_tmp(cfg, id_, ext)
                rejected.append({"index": idx, "filename": filename,
                                 "reason": e.reason})
                continue
            except OSError:
                # _store_upload 已经回滚过 raw/md/标记；这里再兜一次 archive
                # 和 .tmp 残留（解压产物本身就可能是半成品）。
                store.remove_upload(cfg.uploads_dir, id_)
                store.remove_archive(cfg.archives_dir, id_)
                store.remove_upload_marker(cfg.done_dir, id_)
                store._remove_file(store.md_path(cfg.done_dir, id_))
                _cleanup_tmp(cfg, id_, ext)
                rejected.append({"index": idx, "filename": filename,
                                 "reason": "io_error"})
                continue

            known[sha] = id_
            accepted.append({
                "index": idx,
                "id": id_,
                "title": title,
                "filename": filename,
                "format": fmt,
                "size": len(data),
            })

    return {"accepted": accepted, "duplicated": duplicated, "rejected": rejected}


# ---------------------------------------------------------------- 7.1c 纯文本录入


def _store_upload(cfg, id_, data, ext, meta, body):
    """写一条上传件/文本件：raw → done md → .upload 标记；任一步失败**全回滚**。

    ⚠️ 顺序不能换：raw 先落盘（列表/清理只认 done md，此时还看不见这一条），
    再写 md，最后打标记。崩在中间只会留下可被 cleanup_orphan_uploads 收走的
    raw，不会出现「有 md 没原始文件」的永久残缺条目。

    回滚时把 .tmp 残留一起清掉 —— write_atomic 在 fsync / replace 失败时
    会把 <dir>/.<name>.tmp 留在原地，不清就是新的孤儿。
    """
    raw_path = store.upload_path(cfg.uploads_dir, id_, ext)
    md_path = store.md_path(cfg.done_dir, id_)
    try:
        store.write_atomic(raw_path, data)
        store.write_atomic(md_path, frontmatter.compose(meta, body))
        store.touch_uploaded(cfg.done_dir, id_)
    except OSError:
        store.remove_upload(cfg.uploads_dir, id_)
        store.remove_upload_marker(cfg.done_dir, id_)
        store._remove_file(md_path)
        _cleanup_tmp(cfg, id_, ext)
        raise


def _cleanup_tmp(cfg, id_, ext):
    """删掉 write_atomic 可能留在 uploads/ 与 done/ 的 .tmp 残留（幂等）。"""
    names = (
        (cfg.done_dir, ".%s.md.tmp" % id_),
        (cfg.uploads_dir, ".%s.%s.tmp" % (id_, ext.lstrip("."))),
    )
    for directory, name in names:
        store._remove_file(os.path.join(directory, name))
    # zip 的 manifest 由 archive.extract 写在 archives/<id>/ 里，它的 .tmp
    # 名字是 .manifest.json.tmp；整目录由 cleanup_orphan_archives 兜底清理。
    store._remove_tree(store.archive_dir(cfg.archives_dir, id_))


@router.post("/api/texts")
def submit_text(body: TextBody):
    """纯文本直接录入（第三种录入方式，与链接/上传并列）。

    走和上传 md 完全相同的落盘路径：raw 写到 data/uploads/<id>.txt、
    处理稿写到 data/done/<id>.md、状态标记 done/<id>.upload，因此列表
    （待拉取 → 已拉取）、预览、回收站、保留策略、孤儿清理全部自动复用。

    请求：{ "title": "可选标题", "text": "必填正文" }
    响应（与上传接口 accepted/duplicated 同构）：
        accepted:  [{index, id, title, filename, format:"txt", size, origin}]
        duplicated:[{index, id, filename}]   正文 sha256 已存在
        rejected:  [{index, filename, reason}]  恒为空（单个文本没有"逐项失败"）

    400：空文本 reason=empty / 不是文本 reason=not_text / 标题超过 300 字
    413：正文超过 upload_max_bytes（与上传单文件上限同一个配置项）
    500：写盘失败（已回滚，没有半截文件）
    """
    cfg = _cfg()
    title = (body.title or "").strip()
    if len(title) > textingest.TITLE_MAX:
        raise HTTPException(
            status_code=400,
            detail="标题最多 %d 字" % textingest.TITLE_MAX)
    # 字数上限挡不住 300 个 emoji（1.2 KB）：标题在 done md 里出现两次
    # （title / filename），这里再加一道字节上限，避免"单条上限"对标题失效。
    if len(title.encode("utf-8")) > textingest.TITLE_MAX_BYTES:
        raise HTTPException(status_code=400, detail="标题过长")

    try:
        result = textingest.ingest(cfg, body.text or "", title)
    except textingest.TextError as e:
        if e.code == "too_large":
            raise HTTPException(
                status_code=413,
                detail="正文超过上限 %d 字节" % cfg.upload_max_bytes)
        if e.code == "empty":
            raise HTTPException(status_code=400, detail="正文不能为空")
        if e.code == "not_text":
            raise HTTPException(status_code=400, detail="正文不是有效文本")
        raise HTTPException(status_code=500, detail="写入失败，请重试")
    except OSError:
        raise HTTPException(status_code=500, detail="写入失败，请重试")

    if result["status"] == "duplicated":
        # duplicated 的字段形状与上传接口一致：{index, id, filename}
        return {"accepted": [], "duplicated": [result], "rejected": []}
    if result["status"] == "accepted":
        acc = dict(result)
        acc.pop("status", None)
        return {"accepted": [acc], "duplicated": [], "rejected": []}
    # 走到这里说明 textingest 返回了未知状态（代码缺陷，不是用户输入问题）
    raise HTTPException(status_code=500, detail="写入失败，请重试")


def _safe_filename(name):
    """只留文件名本身，并剥双向控制字符；截断时保留扩展名。

    浏览器偶尔会带路径（穿越风险）；U+202A-202E / U+2066-2069 / U+200E-200F
    会在 UI 里伪装文件名，一律剥掉。长文件名先留出扩展名再截 stem，
    否则 244 字符的合法 .md 会被截成无扩展名而误拒。
    """
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]",
                  "", name).strip()
    if not name:
        return "untitled.md"
    ext = os.path.splitext(name)[1]
    stem = name[:-len(ext)] if ext else name
    return stem[:max(1, 200 - len(ext))] + ext


def _read_upload_limited(up, limit):
    """分块读上传内容，超过 limit 立即返回 None。

    内存占用上限约为 limit + 1 MiB（最后跨过阈值的那一块），不是无上限读入；
    超限文件不会被完整缓冲，也不会落盘。
    """
    buf = bytearray()
    try:
        up.file.seek(0)
    except (OSError, AttributeError):
        pass
    while True:
        chunk = up.file.read(1024 * 1024)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > limit:
            return None
    return bytes(buf)


def _decode_markdown(data):
    """按 UTF-8 解码并做二进制嗅探。返回 (text, None) 或 (None, reason)。"""
    if not data:
        return None, "empty"
    # NUL 字节 → 不是文本；控制字符统计覆盖全文（不能只看前 4KB），
    # 否则前面干净、后面全是控制符的二进制文件会漏进来。
    if b"\x00" in data:
        return None, "not_text"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "invalid_encoding"
    text = text.lstrip("\ufeff")
    if not text.strip():
        return None, "empty"
    ctrl = sum(1 for ch in text
               if ord(ch) < 32 and ch not in ("\n", "\r", "\t"))
    if ctrl > max(2, len(text) // 100):
        return None, "not_text"
    return text.replace("\r\n", "\n").replace("\r", "\n"), None


def _upload_title(src_fm, body, filename):
    """标题优先级：自带 front-matter title > 正文第一个 H1 > 文件名。

    H1 同时支持 ATX（# 标题）和 Setext（标题 + 下一行 ===）。
    最终统一截断到 300 字符（front-matter 与列表/预览共用这个上限）。
    """
    title = src_fm.get("title") if isinstance(src_fm, dict) else None
    if isinstance(title, str) and title.strip():
        return title.strip()[:300]

    lines = (body or "").split("\n")
    in_fence = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^#\s+(.+?)\s*#*\s*$", line)
        if m:
            text = m.group(1).strip()
            if text:
                return text[:300]
        # Setext H1：当前行非空，下一行是 === 分隔线
        if (stripped and i + 1 < len(lines)
                and re.match(r"^\s*=+\s*$", lines[i + 1])):
            return stripped[:300]

    stem = os.path.splitext(filename)[0].strip()
    return (stem or "未命名文档")[:300]


def _new_unique_id(cfg):
    """生成一个不和 queue/done/failed/uploads/trash 冲突的 id。"""
    for _ in range(100):
        id_ = store.new_id()
        if (os.path.exists(os.path.join(cfg.queue_dir, "%s.url" % id_))
                or os.path.exists(store.md_path(cfg.done_dir, id_))
                or os.path.exists(store.md_path(cfg.failed_dir, id_))
                or store.find_upload(cfg.uploads_dir, id_)
                or os.path.exists(store.archive_dir(cfg.archives_dir, id_))
                or os.path.exists(store.md_path(cfg.trash_dir, id_))):
            continue
        return id_
    raise HTTPException(status_code=500, detail="生成 id 失败")


# ---------------------------------------------------------------- 7.2 列表


@router.get("/api/items")
def list_items(state: str = Query(default=""), limit: int = Query(default=0),
                offset: int = Query(default=0)):
    """列表页数据源。

    实现："**先切页、再打开**"——只读当前页需要的那几条的 front-matter，
    不扫全量（打开次数固定 ≤ limit，与库里总数无关，§7.2）。

    state: "" = 全部（done + pulled + failed 合并后统一排序分页）
            done = 没拉走的条目（含上传 md/zip）；pulled = 已拉走的条目；
            failed = 失败条目。
            state=uploaded 仅作旧客户端兼容别名，返回的 state 仍是 done/pulled，
            UI 不使用。
    """
    cfg = _cfg()
    if limit <= 0:
        limit = cfg.page_size
    limit = min(limit, max(cfg.page_size, cfg.ring_limit))
    if offset < 0:
        offset = 0

    done_ids, pulled, uploaded = store.state_of_done(cfg.done_dir)
    failed_ids = store.list_ids(cfg.failed_dir, ".md")

    # 合并后的池子，按 id 倒序（id 前缀就是创建时间 → 零成本排序）
    rows = []
    for id_ in done_ids:
        state_ = "pulled" if id_ in pulled else "done"
        if state == "uploaded":
            # 兼容旧筛选项：只筛上传件，但对外仍返回 done/pulled。
            if id_ not in uploaded:
                continue
        elif state and state != state_:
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

    # 上传文档的 format/origin/filename/size 来自 front-matter；
    # 老条目（URL 抓取）没有这几个字段，按契约给默认值，前端不用判空。
    # 列表页只 find_upload 一次，format/filename/size 复用同一个路径。
    # 纯文本录入（engine=text:plain）与上传件同构：origin=upload、有 .upload
    # 标记，但**不依赖原始文件一定还在**——原文件被删后 format 仍从
    # front-matter 读，不会退化成 "md"（否则前端会把它当成 md 上传件）。
    is_upload = (fm.get("origin") == "upload"
                 or fm.get("engine") == textingest.TEXT_ENGINE)
    fmt = fm.get("format") or ""
    filename = fm.get("filename") or ""
    size = 0
    if is_upload:
        raw = store.find_upload(cfg.uploads_dir, id_)
        # 原文件被删/还没写出来的老文本件：format 从 engine 反推，别退化成 md
        if not fmt and fm.get("engine") == textingest.TEXT_ENGINE:
            fmt = textingest.TEXT_FORMAT
        if not fmt:
            fmt = os.path.splitext(raw)[1].lstrip(".").lower() if raw else "md"
        if not filename:
            filename = (os.path.basename(raw) if raw
                        else "%s.%s" % (id_, fmt or "md"))
        fm_size = fm.get("size")
        if isinstance(fm_size, int):
            size = fm_size
        elif raw:
            try:
                size = os.path.getsize(raw)
            except OSError:
                size = 0
    # URL 条目的 size 固定 0（不是 done md 的文件大小）。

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
        "format": fmt or "md",
        "origin": "upload" if is_upload else "url",
        "filename": filename,
        "size": size,
        "entries": (fm.get("entries")
                    if isinstance(fm.get("entries"), int) else 0),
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


def _attachment_headers(filename, fallback):
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\'
                         else "_" for ch in (filename or ""))
    return {
        "Content-Disposition": (
            'attachment; filename="%s"; filename*=UTF-8\'\'%s'
            % (ascii_name or fallback, urllib.parse.quote(filename or "")))
    }


@router.get("/api/items/{id}/entries")
def get_item_entries(id: str):
    """压缩包条目列表（只读 manifest，不重新解压）。"""
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")
    fm = frontmatter.read_frontmatter(path)
    if fm.get("format") != "zip":
        raise HTTPException(status_code=404, detail="这一条不是压缩包")
    man = store.read_archive_manifest(cfg.archives_dir, id)
    items = man.get("items")
    if not isinstance(items, list):
        raise HTTPException(status_code=404, detail="压缩包内容缺失")
    return {
        "archive": {
            "id": id,
            "filename": fm.get("filename") or man.get("filename") or "",
            "size": (fm.get("size")
                     if isinstance(fm.get("size"), int)
                     else man.get("size") or 0),
            "entries": len(items),
        },
        "items": items,
    }


@router.get("/api/items/{id}/file")
def get_item_file(id: str, dl: int = Query(default=0),
                  entry: int = Query(default=-1)):
    """返回上传的原始文件；zip 加 ?entry=<index> 时返回压缩包内条目。

    - 无 entry：原始 md / 整个原始 zip；
    - entry：md 内联，非 md 且未 dl → 415（前端不预览），dl=1 附件；
    - 非 zip 条目的行为保持不变。
    """
    _check_id(id)
    cfg = _cfg()
    where, path = _locate(id)
    if where is None:
        raise HTTPException(status_code=404, detail="没有这一条")

    fm = frontmatter.read_frontmatter(path)
    filename = fm.get("filename") or ""
    fmt = str(fm.get("format") or "").lower()

    if entry >= 0:
        if fmt != "zip":
            raise HTTPException(status_code=404, detail="这一条不是压缩包")
        man = store.read_archive_manifest(cfg.archives_dir, id)
        items = man.get("items") if isinstance(man.get("items"), list) else []
        target = next((x for x in items if x.get("index") == entry), None)
        if not target:
            raise HTTPException(status_code=404, detail="没有这个条目")
        entry_path = os.path.join(store.archive_files_dir(cfg.archives_dir, id),
                                  str(entry))
        if (not os.path.isfile(entry_path)
                or os.path.islink(entry_path)):
            raise HTTPException(status_code=404, detail="条目文件缺失")
        is_md = bool(target.get("is_md"))
        if not is_md and not dl:
            return JSONResponse(
                {"detail": "该格式不支持预览，可下载"}, status_code=415)
        name = target.get("name") or str(entry)
        base = os.path.basename(name) or str(entry)
        media = target.get("mime") or "application/octet-stream"
        headers = (_attachment_headers(base, str(entry))
                   if (dl or not is_md) else {})
        return FileResponse(entry_path, media_type=media, headers=headers)

    raw = store.find_upload(cfg.uploads_dir, id)
    if not raw or not os.path.exists(raw):
        raise HTTPException(status_code=404, detail="这条没有原始文件")

    if not filename:
        filename = os.path.basename(raw)
    if not fmt:
        fmt = os.path.splitext(raw)[1].lstrip(".").lower()

    if fmt == "zip":
        media = "application/zip"
        headers = _attachment_headers(filename, "%s.zip" % id) if dl else {}
        return FileResponse(raw, media_type=media, headers=headers)

    media = _MEDIA_TYPES.get(fmt, "application/octet-stream")

    # 只有显式白名单允许 inline；PDF 真正放开时的顺序：
    #   1) routes._ALLOWED_UPLOAD_EXTS 加 ".pdf": "pdf"；
    #   2) 前端 accept / 上传提示 / iframe 分支（已预留）；
    #   3) nginx 文件端点已设 X-Frame-Options SAMEORIGIN，不用再改。
    # ⚠️ 纯文本录入的 format="txt" **故意不在** _INLINE_FORMATS 里：
    #    文本条目优先用 done md 预览（/api/items/<id>），原始 .txt 只在
    #    下载时给人，不让浏览器按 text/plain 内联打开。
    headers = {}
    if dl or fmt not in _INLINE_FORMATS:
        headers = _attachment_headers(
            filename, "%s.%s" % (id, fmt or "md"))
    return FileResponse(raw, media_type=media, headers=headers)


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
    # 上传件与 URL 条目一样参与拉取：只由 .pulled 决定对外 state。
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
    cfg.ensure_dirs()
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
            "format": fm.get("format") or "",
            "origin": fm.get("origin") or "",
            "filename": fm.get("filename") or "",
            "size": fm.get("size") if isinstance(fm.get("size"), int) else 0,
            "entries": fm.get("entries") if isinstance(fm.get("entries"), int) else 0,
            "original_state": "done",
            "pulled": False,
            "trashed_at": "",
        }
    origin = meta.get("origin") or ""
    size = 0
    if origin == "upload":
        if isinstance(meta.get("size"), int):
            size = meta.get("size")
        else:
            raw = store.find_trash_upload(cfg.trash_dir, id_)
            try:
                size = os.path.getsize(raw) if raw else 0
            except OSError:
                size = 0

    return {
        "id": id_,
        "title": meta.get("title") or "",
        "source": meta.get("source") or "",
        "domain": meta.get("domain") or "",
        "created": meta.get("created") or "",
        "words": meta.get("words") if isinstance(meta.get("words"), int) else 0,
        "format": meta.get("format") or "",
        "origin": origin,
        "filename": meta.get("filename") or "",
        "size": size,
        "entries": meta.get("entries") if isinstance(meta.get("entries"), int) else 0,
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
    done_ids, pulled, _uploaded = store.state_of_done(cfg.done_dir)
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
    done_ids, pulled, _uploaded = store.state_of_done(cfg.done_dir)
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

# -*- coding: utf-8 -*-
"""ZIP 压缩包解析与安全解压。

只做数据层：校验 zip、生成 manifest、按索引把条目落到
data/archives/<id>/files/<index>。磁盘路径**从不使用用户文件名**，
所以 zip-slip 在物理路径上就没有入口；展示名只进 manifest。

安全边界（配置见 config.py [limits]）：
  * 加密条目拒绝；
  * 绝对路径 / 盘符 / .. / NUL / 深度超限拒绝；
  * 条目数、单条目大小、解压总大小先看 ZipInfo.file_size，
    再在流式解压时二次计数，超限立即中止（调用方回滚）；
  * 目录条目和 __MACOSX/.DS_Store 等垃圾跳过。
"""
import io
import os
import re
import zipfile


class ArchiveError(Exception):
    """稳定 reason 的压缩包错误。"""

    def __init__(self, reason, detail=""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


_MIME = {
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
    "zip": "application/zip",
}
_MD_EXTS = (".md", ".markdown")
_JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
_JUNK_DIRS = {"__macosx"}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def media_type_for(name, is_md=False):
    if is_md:
        return _MIME["md"]
    ext = os.path.splitext(name)[1].lstrip(".").lower()
    return _MIME.get(ext, "application/octet-stream")


def is_markdown(name):
    return os.path.splitext(name)[1].lower() in _MD_EXTS


def _decode_info_name(info):
    """UTF-8 优先；无 UTF-8 标记时对 cp437 乱码做 GBK/UTF-8 启发式。"""
    name = info.filename or ""
    if info.flag_bits & 0x800:
        return name
    if not any(ord(ch) > 127 for ch in name):
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    # 有的压缩工具写 UTF-8 字节但没置 0x800 标记
    try:
        cand = raw.decode("utf-8")
        if cand != name and any(ord(ch) > 127 for ch in cand):
            return cand
    except UnicodeDecodeError:
        pass
    # 常见中文 zip：cp437 乱码 → GBK/GB18030
    try:
        cand = raw.decode("gb18030")
        if any("\u4e00" <= ch <= "\u9fff" for ch in cand):
            return cand
    except UnicodeDecodeError:
        pass
    return name


def _display_name(name):
    """展示名：剥控制符/双向控制符，去首尾空白，截断。"""
    name = _CTRL_RE.sub("", name or "").strip()
    return name[:300]


def _safe_relpath(name, max_depth):
    """把展示名归一成安全的相对路径；不安全时抛 archive_unsafe_path。"""
    if "\x00" in name:
        raise ArchiveError("archive_unsafe_path", "NUL in path")
    name = name.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise ArchiveError("archive_unsafe_path", "absolute path")
    parts = []
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ArchiveError("archive_unsafe_path", "path traversal")
        parts.append(part)
    if not parts:
        raise ArchiveError("archive_unsafe_path", "empty path")
    if len(parts) > max_depth:
        raise ArchiveError("archive_unsafe_path", "path too deep")
    return "/".join(parts)


def _is_junk(name):
    parts = [p.lower() for p in name.replace("\\", "/").split("/") if p]
    if any(p in _JUNK_DIRS for p in parts):
        return True
    return bool(parts and parts[-1] in _JUNK_NAMES)


def _is_symlink(info):
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def inspect(data, cfg):
    """校验整包并返回 plan（不写磁盘）。

    plan["items"] 是可直接进 manifest 的列表；plan["infos"] 与 items 一一对应。
    """
    if not data:
        raise ArchiveError("archive_invalid", "empty zip bytes")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ArchiveError("archive_invalid", "not a zip")

    items, infos = [], []
    total = 0
    with zf:
        for info in zf.infolist():
            if info.flag_bits & 0x1:
                raise ArchiveError("archive_encrypted", "encrypted entry")
            if info.is_dir():
                continue
            raw_name = _decode_info_name(info)
            if _is_junk(raw_name):
                continue
            if _is_symlink(info):
                raise ArchiveError("archive_unsafe_path", "symlink entry")
            name = _display_name(raw_name)
            safe = _safe_relpath(name, cfg.archive_max_path_depth)
            size = int(info.file_size or 0)
            if size > cfg.archive_max_entry_bytes:
                raise ArchiveError("archive_too_large", "entry too large")
            total += size
            if total > cfg.archive_max_uncompressed_bytes:
                raise ArchiveError("archive_too_large", "archive too large")
            if len(items) >= cfg.archive_max_files:
                raise ArchiveError("archive_too_many_files", "too many entries")
            md = is_markdown(safe)
            items.append({
                "index": len(items),
                "name": safe,
                "size": size,
                "is_md": md,
                "mime": media_type_for(safe, md),
            })
            infos.append(info)

    if not items:
        raise ArchiveError("archive_empty", "no usable entries")
    return {"items": items, "infos": infos, "total": total}


def extract(data, plan, files_dir, cfg):
    """按索引流式解压，二次计数；任何超限/坏包抛 ArchiveError。"""
    os.makedirs(files_dir, exist_ok=True)
    total = 0
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ArchiveError("archive_invalid", "not a zip")

    with zf:
        for item, info in zip(plan["items"], plan["infos"]):
            index = item["index"]
            dest = os.path.join(files_dir, str(index))
            tmp = dest + ".tmp"
            written = 0
            try:
                with zf.open(info) as src, open(tmp, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        total += len(chunk)
                        if written > cfg.archive_max_entry_bytes:
                            raise ArchiveError("archive_too_large",
                                               "entry too large")
                        if total > cfg.archive_max_uncompressed_bytes:
                            raise ArchiveError("archive_too_large",
                                               "archive too large")
                        dst.write(chunk)
                    dst.flush()
                    try:
                        os.fsync(dst.fileno())
                    except OSError:
                        pass
                os.replace(tmp, dest)
            except ArchiveError:
                _remove(tmp)
                raise
            except (zipfile.BadZipFile, RuntimeError,
                    NotImplementedError, ValueError):
                _remove(tmp)
                raise ArchiveError("archive_invalid", "bad zip entry")
            except OSError:
                _remove(tmp)
                raise
    return total


def index_body(plan, filename):
    """压缩包处理稿的正文（顶层预览用）。"""
    lines = [
        "## 压缩包内容",
        "",
        "共 %d 个文件。" % len(plan["items"]),
        "",
    ]
    for item in plan["items"]:
        name = item["name"].replace("`", "\\`")
        lines.append("- `%s` (%d B)%s" % (
            name, item["size"], "" if item["is_md"] else " · 不可预览"))
    return "\n".join(lines) + "\n"


def manifest(archive_id, filename, size, sha256, plan):
    return {
        "id": archive_id,
        "filename": filename,
        "size": size,
        "sha256": sha256,
        "entries": len(plan["items"]),
        "items": plan["items"],
    }


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass

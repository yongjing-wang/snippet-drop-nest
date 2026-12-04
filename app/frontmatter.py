# -*- coding: utf-8 -*-
"""front-matter 拼装与解析（方案 §5.3.2）

手拼 YAML，不引 YAML 库（就 10 个字段，手写 20 行解析器足够，省一个依赖）。

三个坑（§5.3.2）：
  1. title 里含 `": "` → 用 json.dumps 转义（JSON 字符串是合法 YAML 标量）
  2. title 含换行 → 同样靠 json.dumps 转成 \n
  3. 字段名撞 YAML 保留字 → 字段名固定且都是非保留词，值一律 json.dumps 加引号

顺序有依赖（§5.3.2）：sha256 是正文哈希 → 先算正文 → 再拼 front-matter → 再写文件。
"""
import hashlib
import json
import os
import re

FM_FIELDS = ("id", "title", "source", "domain", "created",
             "tags", "tags_manual", "engine", "words", "sha256",
             # 上传文档的扩展字段（URL 条目不写，保持原有 10 字段不变）
             "format", "origin", "filename", "size", "entries")

_LINE_RE = re.compile(r"^([A-Za-z0-9_]+):\s*(.*)$")

# 只有闭合块里至少出现一个已知字段，才认作 front-matter。
# 否则正文开头的水平线（---\n一句话\n---）会被误当 front-matter 吃掉。
FRONTMATTER_KEYS = frozenset(FM_FIELDS)


def _fm_str(k, v):
    """字符串值一律 json.dumps 转义。"""
    return "%s: %s" % (k, json.dumps("" if v is None else str(v), ensure_ascii=False))


def build_frontmatter(meta):
    """按固定顺序拼 front-matter 文本（不含分隔符 ---）。

    meta 里的键：id / title / source / domain / created / tags / tags_manual
    / engine / words / sha256
    """
    lines = [
        _fm_str("id", meta.get("id", "")),
        _fm_str("title", meta.get("title", "")),
        _fm_str("source", meta.get("source", "")),
        _fm_str("domain", meta.get("domain", "")),
        _fm_str("created", meta.get("created", "")),
        "tags: " + json.dumps(list(meta.get("tags") or []), ensure_ascii=False),
        "tags_manual: " + ("true" if meta.get("tags_manual") else "false"),
        _fm_str("engine", meta.get("engine", "")),
        "words: " + str(int(meta.get("words") or 0)),
        _fm_str("sha256", meta.get("sha256", "")),
    ]
    # 上传文档扩展字段：只有 meta 里真的带了才写。
    # URL 抓取条目的 meta 没有这几个键 → 仍然是原来固定的 10 个字段，
    # 既有文件格式、前后端解析口径都不变。
    for key in ("format", "origin", "filename"):
        if meta.get(key) not in (None, ""):
            lines.append(_fm_str(key, meta.get(key)))
    if meta.get("size") is not None and meta.get("size") != "":
        try:
            size_value = int(meta.get("size"))
        except (TypeError, ValueError):
            size_value = 0
        lines.append("size: " + str(size_value))
    if meta.get("entries") is not None and meta.get("entries") != "":
        try:
            entries_value = int(meta.get("entries"))
        except (TypeError, ValueError):
            entries_value = 0
        lines.append("entries: " + str(entries_value))
    for key, value in (meta.get("extra") or {}).items():
        lines.append(_fm_str(key, value))
    return "\n".join(lines) + "\n"


def compose(meta, body):
    """front-matter + 正文 → 完整 md 文本。

    正文统一行尾 \n，且保证 front-matter 之后以换行分隔。
    """
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    return "---\n" + build_frontmatter(meta) + "---\n\n" + body


def _parse_value(raw):
    """和前端 app.js 的 parseFrontmatter 保持同一种口径。"""
    raw = (raw or "").strip()
    if raw == "":
        return ""
    if raw.startswith("[") or raw.startswith('"'):
        try:
            return json.loads(raw)
        except Exception:
            pass
    if raw == "true":
        return True
    if raw == "false":
        return False
    if re.fullmatch(r"-?\d+", raw):
        try:
            return int(raw)
        except ValueError:
            pass
    return raw


def parse_frontmatter(text):
    """解析 front-matter 里的键值（容错：坏行跳过，不抛异常）。"""
    fm = {}
    for line in (text or "").split("\n"):
        m = _LINE_RE.match(line.strip())
        if not m:
            continue
        fm[m.group(1)] = _parse_value(m.group(2))
    return fm


def _split_flagged(md_text):
    """和 split_frontmatter 一样，但额外返回"是否找到闭合的 ---"。"""
    text = (md_text or "").lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, md_text or "", False
    lines = text.split("\n")
    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end == -1:
        return {}, md_text or "", False
    fm = parse_frontmatter("\n".join(lines[1:end]))
    # 一块 "--- ... ---" 只有在解析出已知字段时才算 front-matter。
    # 否则它是正文里的水平线分隔块，必须原样保留。
    if not any(k in FRONTMATTER_KEYS for k in fm):
        return {}, md_text or "", False
    body = "\n".join(lines[end + 1:]).lstrip("\n")
    return fm, body, True


def split_frontmatter(md_text):
    """拆成 (fm_dict, body)。没有合法 front-matter 时返回 ({}, 原文)。"""
    fm, body, _ok = _split_flagged(md_text)
    return fm, body


def read_frontmatter(path, size=4096):
    """只读文件头解析 front-matter（方案 §7.2）。

    固定开销在 open()，不在读多少字节，所以一次 read(4096) 比逐行 readline 更快。
    标题特别长（>3 KB）导致找不到闭合 --- 时，重读 64 KB 一次；仍找不到就返回 {}。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(size).decode("utf-8", "replace")
        fm, _body, closed = _split_flagged(head)
        if closed:
            return fm
        # 被截断（没读到闭合的 ---），重读一次大块
        with open(path, "rb") as f:
            head = f.read(65536).decode("utf-8", "replace")
    except OSError:
        return {}
    fm, _body, _closed = _split_flagged(head)
    return fm


def body_of(md_text):
    """取 front-matter 之后的全部正文（和 sha256 同一口径）。"""
    _fm, body = split_frontmatter(md_text)
    if not md_text or not md_text.lstrip("\ufeff").startswith("---"):
        return md_text or ""
    return body


def sha256_of_body(body):
    """正文哈希（不含 front-matter）。"""
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def count_words(text):
    """中文按字符数，英文按空白分词，取较大值（§5.2.2）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    latin = len(re.findall(r"[A-Za-z0-9']+", text))
    return max(cjk, latin)


def replace_frontmatter_fields(md_text, updates):
    """只改 front-matter 里的若干字段，正文原样保留。

    updates: {"tags": [...], "tags_manual": True} 或 {"title": "..."}
    值一律用 json.dumps 转义（§7.4）。
    """
    fm, body = split_frontmatter(md_text)
    lines = ["---"]
    order = list(FM_FIELDS)
    # 保留文件里出现过的、但不在标准字段表里的键（万一以后加字段）
    extra = [k for k in fm.keys() if k not in order]
    for key in order + extra:
        if key not in fm and key not in updates:
            continue
        if key in updates:
            value = updates[key]
            if key == "tags":
                lines.append("tags: " + json.dumps(list(value or []), ensure_ascii=False))
            elif key == "tags_manual":
                lines.append("tags_manual: " + ("true" if value else "false"))
            elif key == "words":
                lines.append("words: " + str(int(value or 0)))
            else:
                lines.append(_fm_str(key, value))
        else:
            raw = fm[key]
            if isinstance(raw, bool):
                lines.append("%s: %s" % (key, "true" if raw else "false"))
            elif isinstance(raw, (int, float)):
                lines.append("%s: %s" % (key, raw))
            elif isinstance(raw, list):
                lines.append("%s: %s" % (key, json.dumps(raw, ensure_ascii=False)))
            else:
                lines.append(_fm_str(key, raw))
    lines.append("---")
    return "\n".join(lines) + "\n\n" + body

# -*- coding: utf-8 -*-
"""纯文本录入 —— 与「上传 md」同构的第三种录入方式（链接 / 上传 / 文本）。

存储口径与上传件**完全一致**：
    data/uploads/<id>.md   原始文本（与上传 md 的原始文件同一个目录、同一个命名）
    data/done/<id>.md      front-matter + 正文（列表/预览/回收站都走这份）
    data/done/<id>.upload  零字节标记 —— 和上传件共用同一个标记，
                           因此回收站 / 保留策略 / 孤儿清理 / 磁盘兜底 /
                           拉取状态（.pulled）全部自动复用，不需要新分支

和上传件的唯一区别是 front-matter：
    format = "txt"        （上传 md 是 "md"、zip 是 "zip"）
    engine = "text:plain" （上传 md 是 "upload:md"、zip 是 "upload:zip"）
    filename = "<标题>.txt"（上传件保留原始文件名）
其余字段（origin=upload、size、sha256、words）逐字相同。

安全：正文按**纯文本**处理 —— 不执行、也不解释任何 HTML/脚本。前端预览走
既有的 marked + DOMPurify（FORBID_TAGS 禁掉 style/form/iframe/object/embed，
FORBID_ATTR 禁掉 style），后端不做任何 HTML 拼接；front-matter 的值一律
json.dumps 转义（frontmatter._fm_str），换行/引号都进不了元数据。
"""
import hashlib
import os
import re

from . import frontmatter, routes, store  # routes 只用于复用上传临界区锁

# 文本条目在 front-matter 里的两个身份字段
TEXT_FORMAT = "txt"
TEXT_ENGINE = "text:plain"

# 标题上限与上传件一致（300 字符，见 routes._upload_title）
TITLE_MAX = 300

# 标题的字节上限：防止 300 个 emoji（1.2 KB）之类把 front-matter 撑爆。
# 300 字符 × 4 字节 = 1200，留一点余量给 filename 里的 ".txt"。
TITLE_MAX_BYTES = 1280

# 行首的 markdown 标记：标题 #、引用 >、列表 -/*/+ 与有序列表 1.、
# 复选框 [ ]。分隔线单独用 _HR_RE 整行匹配（见 _strip_md）。
_LINE_PREFIX_RE = re.compile(
    r"^(?:#{1,6}\s+|>\s*|[ \t]*[-*+]\s+(?:\[[ xX]\]\s+)?"
    r"|(?:\d+[.)])\s+)")
# 分隔线：整行只有 3 个以上的 = - * _（可含空白）
_HR_RE = re.compile(r"^[=\-*_]{3,}\s*$")
# 行内**成对**强调记号：只剥成对且内部不含换行的，避免把 *args / a*b 吃掉。
# 行内**成对**强调记号：只剥成对且内部不含换行的，避免把 *args / a*b 吃掉。
# 斜体用 [^\W_*] 而不是 [^*]：\W 在 Unicode 下会匹配中文（与 Python \w 的语义），
# 那样 "*参数*" 反而剥不掉；这里要的是"非空白、非星号、非下划线"。
_INLINE_PAIRS = (
    # **粗体**：内部不允许再出现 *，否则 "a*b*c" 会被错配成斜体
    (re.compile(r"\*\*(?=\S)((?:[^*\n])+?)(?<=\S)\*\*"), r"\1"),
    (re.compile(r"__(?=\S)((?:[^_\n])+?)(?<=\S)__"), r"\1"),
    (re.compile(r"~~(?=\S)(.+?)(?<=\S)~~"), r"\1"),
    (re.compile(r"`([^`\n]+)`"), r"\1"),
    # *斜体*：左/右分隔符都要求"前面是空白或行首 / 后面是空白或行尾"
    # （Markdown 的 flanking 规则），内部只允许字母数字和中日韩文字，
    # 且不含空白 —— "a*b*c" 右分隔符后面紧跟字母，不命中；
    # 纯文本里的 *args 只有一个星号，更不会命中。
    (re.compile(r"(?<!\S)\*([\w\u4e00-\u9fff]+?)\*(?!\w)"), r"\1"),
)


class TextError(Exception):
    """文本录入的可恢复错误：code 会原样出现在前端错误提示里。"""

    def __init__(self, code, detail=""):
        Exception.__init__(self, detail or code)
        self.code = code
        self.detail = detail or ""


# ---------------------------------------------------------------- 清洗


def clean_text(raw):
    """统一行尾为 \\n，去掉 BOM、NUL 和落单的代理字符。

    返回清洗后的文本；**判空交给调用方**（reject 需要区分 empty 与 not_text）。
    只做纯文本层面的清洗：不解码、不转义、不执行任何东西。

    ⚠️ NUL 的处理和上传接口**不同**，是有意的：上传接口把含 NUL 的文件当
    二进制拒绝（reason=not_text）；文本录入是用户手打的，偶然夹一个 NUL
    不该整段作废，丢掉这个字符继续存更符合"纯文本录入"的预期。

    ⚠️ 落单的代理字符（\\ud800 之类）在 Python str 里合法、但 encode("utf-8")
    会抛 UnicodeEncodeError → 500。这属于"用户输入不合法"，必须按 400 处理，
    所以在这里用 surrogatepass 编一遍再按 replace 解码，把坏字符换成 U+FFFD；
    ingest 的字节校验会把这种正文判成 not_text。
    """
    text = raw if isinstance(raw, str) else str(raw or "")
    text = text.lstrip("\ufeff")
    if "\x00" in text:
        text = text.replace("\x00", "")
    text = _strip_lone_surrogates(text)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_lone_surrogates(text):
    """把无法编码进 UTF-8 的落单代理字符换成 U+FFFD（可编码占位符）。"""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def reject_reason(text):
    """空/不可用文本 → 稳定枚举字符串；可用返回 None。

    枚举与上传接口 rejection 同一套（前端 UPLOAD_REASON 已有对应文案）：
    empty / not_text。invalid_encoding 对文本接口不会出现——请求体已经是
    JSON 解析后的 str，不存在"解不出来"的情况。
    """
    if not any(line.strip() for line in (text or "").split("\n")):
        return "empty"
    # 只剩无法编码的替换符（落单代理被换成 U+FFFD）也视为不可用文本
    real = [ch for ch in text if ch.strip()]
    if not real or all(ch == "\ufffd" for ch in real):
        return "not_text"
    return None


def _strip_md(line):
    """把一行的行首结构标记剥掉。

    ⚠️ 分隔线（--- / *** / ___）必须**整行匹配**：如果和标题/列表放在同一个
    分支里，"***粗裁*** 之后"会被当成分隔线整行吃掉。
    ⚠️ 行内强调只剥成对且两侧不紧贴单词的记号（见 _INLINE_PAIRS）：
    纯文本里的 *args、a*b 永远不命中，标题保持原样。
    """
    line = (line or "").strip()
    if _HR_RE.match(line):
        return ""
    out = _LINE_PREFIX_RE.sub("", line)
    for pat, repl in _INLINE_PAIRS:
        out = pat.sub(repl, out)
    return out.strip()


def infer_title(body, created=""):
    """标题推断：首个非空行去 markdown 标记 → 兜底用时间。

    created 是条目创建时间（ISO 字符串），用于兜底，例如
    「纯文本 2026-12-08 14:30」。非空行全被标记吃掉时同样走时间兜底。

    ⚠️ "去 markdown 标记"只剥**行首结构标记**（标题井号、引用、列表、分隔线）
    和成对的强调记号（**粗体** / `代码` / *斜体*，且内部不含换行）。
    不成对的 * 一律保留：纯文本里的 *args、a*b 是很常见的正文，
    如果按"所有强调符"通杀，标题会变成 "args 与 ab"。
    """
    for line in (body or "").split("\n"):
        cand = _strip_md(line)
        if cand:
            return cand[:TITLE_MAX]
    stamp = (created or "")[:16].replace("T", " ")
    return ("纯文本 %s" % stamp) if stamp else "纯文本"


def text_filename(title, id_):
    """原始文件对外的文件名：<标题>.txt。

    .txt 而不是 .md 是刻意的：前端「文本」徽标 + 下载下来的文件是纯文本，
    同时按 .txt 进 data/uploads/ 不会和 md 上传件的命名语义混淆
    （两个目录都是 <id>.<ext>，扩展名虽然不同，但清理逻辑只看 <id> 主干）。
    """
    return "%s.txt" % (title or id_)


# ---------------------------------------------------------------- 写入


def ingest(cfg, raw_text, title=""):
    """把一段纯文本写成与上传件同构的条目，返回 accepted 字典。

    流程与 routes.upload_documents 的 md 分支逐条对齐：
        清洗 → 判空 → 字节上限（upload_max_bytes）→ 正文 sha256 →
        锁内（重建 known → 查重 → 分配 id → raw → done md → .upload 标记）

    契约：返回 {"status": "accepted"|"duplicated", ...}
        accepted  : {index, id, title, filename, format, size, origin}
        duplicated: {index, id, filename}（与上传接口字段完全一样）

    异常：TextError(code) 对应 HTTP 400/413，由路由层翻译；
          OSError 表示 I/O 失败（已回滚，没有半截文件）。
    """
    text = clean_text(raw_text)
    # 清洗已经把落单代理换成 U+FFFD（可编码），这里不会抛 UnicodeEncodeError
    data = text.encode("utf-8")
    # 与上传接口同口径：超 upload_max_bytes 一律 too_large（不是截断）。
    if len(data) > cfg.upload_max_bytes:
        raise TextError("too_large")
    reason = reject_reason(text)
    if reason:
        raise TextError(reason)

    body = text if text.endswith("\n") else text + "\n"
    # sha256 是「front-matter 之后的正文」哈希（§5.2）：与上传 md 同口径比较。
    # ⚠️ 唯一差异：文本录入会给没有尾换行的正文补一个 \n（上传不会），
    #    所以"末尾无换行"的同一段文字，走文本接口和走 md 上传算出的 sha 不同，
    #    不会互相判重 —— 这是为了不让同一次录入自己跟自己重复而做的取舍。
    sha = frontmatter.sha256_of_body(body)

    with routes._UPLOAD_LOCK:
        # known 必须在锁内重建：两个并发录入各拿过期快照会各写一份。
        known = store.collect_known_sha(cfg.done_dir)
        if sha in known:
            dup_id = known[sha]
            return {
                "status": "duplicated",
                "index": 0,
                "id": dup_id,
                "filename": _known_filename(cfg, dup_id),
            }

        id_ = _new_unique_id(cfg)
        created = store.id_to_created(id_)
        title_ = (title or "").strip() or infer_title(body, created)
        title_ = title_[:TITLE_MAX]
        filename = text_filename(title_, id_)

        meta = {
            "id": id_,
            "title": title_,
            "source": "",
            "domain": "",
            "created": created,
            "tags": [],
            "tags_manual": False,
            "engine": TEXT_ENGINE,
            "words": frontmatter.count_words(body),
            "sha256": sha,
            "format": TEXT_FORMAT,
            "origin": "upload",
            "filename": filename,
            "size": len(data),
        }

        raw_path = store.upload_path(cfg.uploads_dir, id_, "txt")
        md_path = store.md_path(cfg.done_dir, id_)
        try:
            store.write_atomic(raw_path, data)
            store.write_atomic(md_path, frontmatter.compose(meta, body))
            store.touch_uploaded(cfg.done_dir, id_)
        except OSError:
            # 与上传接口的回滚顺序一致：先删 raw，再删 md/标记。
            store.remove_upload(cfg.uploads_dir, id_)
            store.remove_upload_marker(cfg.done_dir, id_)
            store._remove_file(md_path)
            raise

        return {
            "status": "accepted",
            "index": 0,
            "id": id_,
            "title": title_,
            "filename": filename,
            "format": TEXT_FORMAT,
            "size": len(data),
            "origin": "upload",
        }


def _known_filename(cfg, id_):
    """重复命中时，尽量回填列表里常用的文件名（找不到就按 md 命名）。

    不打开 done md（与 collect_known_sha 同样的成本约束）；只有本函数
    命中 own md path 时才读一次 front-matter 的 filename。
    """
    path = store.md_path(cfg.done_dir, id_)
    try:
        fm = frontmatter.read_frontmatter(path)
    except OSError:
        fm = {}
    name = fm.get("filename") or ""
    if name:
        return name
    raw = store.find_upload(cfg.uploads_dir, id_)
    if raw:
        return os.path.basename(raw)
    return "%s.md" % id_


def _new_unique_id(cfg):
    """生成不和 queue/done/failed/uploads/trash/archives 冲突的 id。

    直接复用 routes 的唯一实现：id 生成散成两份，改一处漏一处就会出现
    文本接口和上传接口各挑中同一个 id 的窗口（两者共用 _UPLOAD_LOCK，
    这里在锁内调用，routes 那边不再加锁）。
    """
    try:
        return routes._new_unique_id(cfg)
    except Exception as e:   # routes 里是 HTTPException(500)，这里翻译成 TextError
        raise TextError("io_error", "生成 id 失败") from e


def sha_of_text(raw_text):
    """调试/测试用：按与 ingest 完全相同的口径算正文 sha256。"""
    text = clean_text(raw_text)
    body = text if text.endswith("\n") else text + "\n"
    return hashlib.sha256(body.encode("utf-8")).hexdigest()

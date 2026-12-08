# -*- coding: utf-8 -*-
"""纯文本录入（POST /api/texts）契约测试。

覆盖：
  0. 配置默认值 / 路由注册
  1. 正常文本：落盘同构（uploads/<id>.txt + done/<id>.md + done/<id>.upload）
  2. 空文本拒绝（400）、纯空白、只有 NUL、标题超长
  3. 超长正文（upload_max_bytes 边界 4096 / 4097）→ 413，且不落盘
  4. UTF-8 / 中文 / emoji / BOM / CRLF / 双向控制字符
  5. 标题自动推断（首个非空行去 markdown 标记）+ 时间兜底 + 手填标题优先
  6. 列表字段（format=txt / origin=upload / filename / size / 待拉取）
  7. 状态流转：待拉取 → pulled → 恢复
  8. 预览：GET /api/items/<id>、/file 强制附件、XSS 正文原样当文本
  9. 去重：同一段正文第二次提交 → duplicated
 10. 删除 / 恢复 / 彻底删除 / 清空回收站，uploads 与 trash 闭环
 11. CSRF：跨站 Sec-Fetch-Site / Origin 不一致 → 403
 12. 维护：孤儿清理 / 保留策略覆盖文本件
 13. I/O 隔离：写盘失败回滚干净（无 .tmp 残留）
 14. 并发去重

用法：
    python test/qa_text.py       # 跑全部
    python test/qa_text.py -v    # 打印每条细节
"""
import os
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_text_")
CFG = os.path.join(TMP, "config.ini")
# 上限刻意调小（4096 字节），不用造 10 MiB 文本也能验证 413 / 边界。
with open(CFG, "w", encoding="utf-8") as f:
    f.write("""[site]
domain = idea.flexpal.com.cn
base_url = https://idea.flexpal.com.cn
[auth]
username = u
password = p
[server]
host = 127.0.0.1
port = 8000
workers = 1
[paths]
data_dir = %s
static_dir = %s
log_dir = %s
tagwords = %s
[limits]
ring_limit = 200
failed_limit = 50
page_size = 200
max_urls = 20
disk_pause_pct = 95
disk_clean_pct = 98
gone_keep_months = 12
trash_keep_days = 30
min_content_chars = 80
max_body_bytes = 5242880
upload_max_bytes = 4096
upload_max_files = 20
upload_max_total_bytes = 40960
upload_max_items = 500
[worker]
poll_interval = 3
[fetch]
allow_private_hosts = false
user_agent = Mozilla/5.0
""" % (os.path.join(TMP, "data").replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))

os.environ["IDEA_CONFIG"] = CFG
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from fastapi.testclient import TestClient  # noqa: E402
from app import frontmatter, maintain, store, textingest  # noqa: E402
from app.config import DEFAULTS, get_config  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402

cfg = get_config()
cfg.ensure_dirs()
client = TestClient(fastapi_app)

RESULTS = []
VERBOSE = "-v" in sys.argv


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    if VERBOSE or not cond:
        print("%s  %s%s" % ("PASS" if cond else "FAIL", name,
                            ("  | " + str(detail)[:400]) if detail else ""))
    return bool(cond)


def section(title):
    print("\n=== %s ===" % title)


def submit(text, title=None, headers=None, client_=None):
    body = {"text": text}
    if title is not None:
        body["title"] = title
    c = client_ or client
    return c.post("/api/texts", json=body, headers=headers or {})


def done_md(id_):
    with open(store.md_path(cfg.done_dir, id_), encoding="utf-8") as f:
        return f.read()


def raw_of(id_):
    return store.find_upload(cfg.uploads_dir, id_)


def snapshot():
    """(done 文件集合, uploads 文件集合, trash 文件集合) —— 用于断言"没有落盘"。"""
    return (set(os.listdir(cfg.done_dir)),
            set(os.listdir(cfg.uploads_dir)),
            set(os.listdir(cfg.trash_dir)))


def gone_text():
    if not os.path.isdir(cfg.gone_dir):
        return ""
    return "".join(open(os.path.join(cfg.gone_dir, n), encoding="utf-8").read()
                   for n in sorted(os.listdir(cfg.gone_dir))
                   if n.endswith(".log"))


# ================================================================ 0. 配置
section("0. 配置默认值与路由")
check("config.py 默认 upload_max_bytes 仍是 10485760",
      DEFAULTS["limits"]["upload_max_bytes"] == "10485760",
      DEFAULTS["limits"].get("upload_max_bytes"))
check("测试配置覆盖生效（4096）", cfg.upload_max_bytes == 4096, cfg.upload_max_bytes)
r = client.get("/api/")
check("API 索引包含 POST /api/texts",
      "POST /api/texts" in (r.json().get("api") or []), r.text[:300])

# ================================================================ 1. 正常文本
section("1. 正常文本：与上传件同构的三件套")
plain = "第一行是正文开头\n第二行补充说明\n"
snap_before = snapshot()
r = submit(plain)
check("POST /api/texts 200", r.status_code == 200, r.text[:300])
d = r.json() if r.status_code == 200 else {}
acc = d.get("accepted") or []
check("accepted 恰好 1 条", len(acc) == 1, d)
check("rejected 为空", (d.get("rejected") or []) == [], d)
first = acc[0] if acc else {}
for k in ("index", "id", "title", "filename", "format", "size", "origin"):
    check("accepted 含 %s" % k, k in first, first)
text_id = first.get("id") or ""
check("format = txt", first.get("format") == "txt", first.get("format"))
check("origin = upload（与上传件同族）", first.get("origin") == "upload",
      first.get("origin"))
check("size = UTF-8 字节数", first.get("size") == len(plain.encode("utf-8")),
      first.get("size"))
check("标题自动推断 = 首个非空行", first.get("title") == "第一行是正文开头",
      first.get("title"))
check("filename = <标题>.txt", first.get("filename") == "第一行是正文开头.txt",
      first.get("filename"))

raw = raw_of(text_id)
check("原始文本写到 uploads/<id>.txt",
      bool(raw) and raw.endswith("%s.txt" % text_id), raw)
check("uploads 里的字节与提交正文完全一致",
      bool(raw) and open(raw, "rb").read() == plain.encode("utf-8"),
      raw)
check("处理稿写到 done/<id>.md",
      bool(text_id) and os.path.exists(store.md_path(cfg.done_dir, text_id)),
      text_id)
marker = os.path.join(cfg.done_dir, "%s.upload" % text_id)
check("零字节状态标记 done/<id>.upload",
      os.path.exists(marker) and os.path.getsize(marker) == 0, text_id)
check("没有 .pulled 标记（刚提交是待拉取）",
      not os.path.exists(os.path.join(cfg.done_dir, "%s.pulled" % text_id)),
      text_id)
check("不进 worker 队列",
      not os.path.exists(os.path.join(cfg.queue_dir, "%s.url" % text_id)),
      text_id)
check("done/ 只多 1 个 md + 1 个 .upload",
      len({n for n in (snapshot()[0] - snap_before[0]) if n.endswith(".md")}) == 1,
      sorted(snapshot()[0] - snap_before[0]))

fm, body = frontmatter.split_frontmatter(done_md(text_id))
check("front-matter format=txt", fm.get("format") == "txt", fm)
check("front-matter engine=text:plain", fm.get("engine") == "text:plain", fm)
check("front-matter origin=upload", fm.get("origin") == "upload", fm)
check("front-matter size 是整数",
      fm.get("size") == len(plain.encode("utf-8")), fm.get("size"))
check("front-matter sha256 与正文口径一致",
      fm.get("sha256") == frontmatter.sha256_of_body(body),
      (fm.get("sha256"), frontmatter.sha256_of_body(body)))
check("正文完整保留且不双层 front-matter",
      body == plain and not body.lstrip().startswith("---"), body[:80])

# ================================================================ 2. 空 / 非法
section("2. 空文本 / 纯空白 / NUL / 标题超长")
snap = snapshot()
for label, payload in (("空字符串", ""), ("纯空白", "   \n\t\n  "),
                       ("纯换行", "\n\n\n"), ("只有 NUL", "\x00\x00")):
    r = submit(payload)
    check("%s → 400" % label, r.status_code == 400, r.status_code)
    check("%s → detail 提到正文不能为空" % label,
          "正文不能为空" in (r.json().get("detail") or ""), r.text[:200])
check("400 的四种空文本都没有落盘", snapshot() == snap,
      (sorted(snapshot()[0]), sorted(snap[0])))
r = client.post("/api/texts", json={})
check("缺 text 字段 → 400（不是 422）", r.status_code == 400, r.status_code)
r = client.post("/api/texts", json={"text": None})
check("text=null 按空文本处理 → 400（不是 422/500）", r.status_code == 400,
      (r.status_code, r.text[:200]))
r = client.post("/api/texts", json={"text": 123})
check("text=数字 → pydantic 强转成字符串，正常入库或 400（不 500）",
      r.status_code in (200, 400, 422), (r.status_code, r.text[:200]))
# 落单代理字符：不能 500（曾因 encode('utf-8') 抛 UnicodeEncodeError）
r = client.post("/api/texts",
                content=b'{"text": "\\ud800\\ud800"}',
                headers={"Content-Type": "application/json"})
check("落单代理字符 → 400（不是 500）", r.status_code == 400,
      (r.status_code, r.text[:200]))
r = client.post("/api/texts",
                content=('{"text": "\\ud800 正常正文\\udc00"}').encode("utf-8"),
                headers={"Content-Type": "application/json"})
check("夹在正文里的落单代理 → 清洗后正常入库（不 500）",
      r.status_code == 200, (r.status_code, r.text[:200]))
# 标题字节上限：300 个 emoji = 1200 字节 > 1280? 不，这里用 400 个
r = submit("正文", title="😀" * 400)
check("标题 400 个 emoji → 400（字数或字节任一超限）", r.status_code == 400,
      (r.status_code, r.text[:200]))
r = submit("正常正文", title="标" * 301)
check("标题 301 字 → 400", r.status_code == 400, r.status_code)
check("标题超长 → 提示最多 300", "300" in (r.json().get("detail") or ""),
      r.text[:200])

# ================================================================ 3. 超长正文
section("3. 超长正文 → 413，且不落盘")
head = "边界"
exact = head + "a" * (4096 - len(head.encode("utf-8")))
over = head + "a" * (4097 - len(head.encode("utf-8")))
check("构造的样本字节数正确",
      len(exact.encode("utf-8")) == 4096 and len(over.encode("utf-8")) == 4097,
      (len(exact.encode("utf-8")), len(over.encode("utf-8"))))
r = submit(exact)
check("恰好 4096 字节 → 200", r.status_code == 200, r.status_code)
r = submit(over)
check("4097 字节 → 413", r.status_code == 413, r.status_code)
check("413 提示提到上限", "上限" in (r.json().get("detail") or ""), r.text[:200])
snap = snapshot()
big_len = str(cfg.upload_max_bytes + 3 * 1024 * 1024)
r = client.post("/api/texts", content=b"{}",
                headers={"Content-Length": big_len,
                         "Content-Type": "application/json"})
check("Content-Length 远超上限 → 413 早拒", r.status_code == 413, r.status_code)
check("超长请求没有落盘", snapshot() == snap, snap)

# ================================================================ 4. UTF-8 / 中文
section("4. UTF-8 / 中文 / emoji / BOM / CRLF")
cn = "中文标题：一段记录\r\n\r\n第二段含 emoji 😀 和全角符号 \u3000。\r\n"
r = submit(cn)
a = (r.json().get("accepted") or [{}])[0] if r.status_code == 200 else {}
cn_id = a.get("id") or ""
check("中文正文 200", r.status_code == 200, r.text[:300])
check("中文标题 = 第一个非空行（去尾部换行）",
      a.get("title") == "中文标题：一段记录", a.get("title"))
cn_fm, cn_body = frontmatter.split_frontmatter(done_md(cn_id)) if cn_id else ({}, "")
check("CRLF 统一成 LF", "\r" not in cn_body, repr(cn_body[:60]))
check("中文与 emoji 原样保留",
      "emoji 😀" in cn_body and "全角符号" in cn_body, cn_body[:80])
check("size 按 UTF-8 字节（不是字符数）",
      cn_fm.get("size") == len(cn.replace("\r\n", "\n").encode("utf-8")),
      cn_fm.get("size"))
r = submit("\ufeffBOM 开头的正文\n")
bom_a = (r.json().get("accepted") or [{}])[0] if r.status_code == 200 else {}
check("BOM 被剥掉且标题正确", bom_a.get("title") == "BOM 开头的正文",
      bom_a.get("title"))
bidi = "# \u202eevil\u202c 反转字符\n\n正文"
r = submit(bidi, title="\u202e反转标题")
bidi_a = (r.json().get("accepted") or [{}])[0] if r.status_code == 200 else {}
bidi_fm = (frontmatter.read_frontmatter(
    store.md_path(cfg.done_dir, bidi_a.get("id") or ""))
    if bidi_a.get("id") else {})
check("标题里的双向控制字符原样存进 front-matter（不破坏元数据解析）",
      bidi_a.get("id") and bidi_fm.get("title") == "\u202e反转标题", bidi_fm)
check("双向控制字符不影响 sha256 / size 字段",
      isinstance(bidi_fm.get("size"), int) and len(bidi_fm.get("sha256") or "") == 64,
      bidi_fm)

# ================================================================ 5. 标题推断
section("5. 标题推断（去 markdown 标记）与手填优先")
cases = [
    ("# 井号标题\n\n正文", "井号标题"),
    ("> 引用开头的标题\n\n正文", "引用开头的标题"),
    ("- 列表开头的标题\n\n正文", "列表开头的标题"),
    ("1. 有序列表标题\n正文", "有序列表标题"),
    ("**加粗标题**\n正文", "加粗标题"),
    ("---\n\n### 第三层\n正文", "第三层"),
    ("\n\n   缩进段落\n", "缩进段落"),
    ("*args 与 a*b 不能被吃光\n", "*args 与 a*b 不能被吃光"),
]
for src, want in cases:
    r = submit(src)
    got = ((r.json().get("accepted") or [{}])[0] or {}).get("title")
    check("推断「%s」→「%s」" % (src.split("\n")[0][:16], want), got == want, got)
check("只由标记组成的正文 → 时间兜底",
      textingest.infer_title("---\n\n***\n", "2026-12-08T14:30:00+08:00")
      == "纯文本 2026-12-08 14:30",
      textingest.infer_title("---\n\n***\n", "2026-12-08T14:30:00+08:00"))
r = submit("正文里有一个默认标题", title="我手填的标题")
hand = (r.json().get("accepted") or [{}])[0] if r.status_code == 200 else {}
check("手填标题优先于推断", hand.get("title") == "我手填的标题",
      hand.get("title"))
check("手填标题进 filename", hand.get("filename") == "我手填的标题.txt",
      hand.get("filename"))
r = submit("正文标题会被覆盖", title="  空白标题前后有空格  ")
trim = (r.json().get("accepted") or [{}])[0] if r.status_code == 200 else {}
check("标题两端空白被去掉", trim.get("title") == "空白标题前后有空格",
      trim.get("title"))
long_line = "长" * 400
r = submit(long_line)
long_t = (r.json().get("accepted") or [{}])[0] if r.status_code == 200 else {}
check("推断出的标题截断到 300 字", len(long_t.get("title") or "") == 300,
      len(long_t.get("title") or ""))

# ================================================================ 6. 列表契约
section("6. 列表字段与待拉取状态")
items = client.get("/api/items?limit=500").json().get("items") or []
item = next((x for x in items if x.get("id") == text_id), {})
check("列表里出现文本条目", bool(item), [x.get("id") for x in items][:3])
check("state=done（待拉取）", item.get("state") == "done", item.get("state"))
check("format=txt", item.get("format") == "txt", item.get("format"))
check("filename 以 .txt 结尾",
      (item.get("filename") or "").endswith(".txt"), item.get("filename"))
check("size = 提交字节数", item.get("size") == len(plain.encode("utf-8")),
      item.get("size"))
check("entries=0（不是压缩包）", item.get("entries") == 0, item)
check("source/domain 为空（没有原网页）",
      item.get("source") == "" and item.get("domain") == "", item)
done_items = client.get("/api/items?state=done&limit=500").json().get("items") or []
check("待拉取筛选包含文本条目",
      any(x.get("id") == text_id for x in done_items), text_id)

# 原文件被删后 format 不能退化成 md（否则前端会当 md 上传件）
raw = raw_of(bidi_a.get("id") or "")
if raw:
    os.remove(raw)
items = client.get("/api/items?limit=500").json().get("items") or []
gone_item = next((x for x in items if x.get("id") == bidi_a.get("id")), {})
check("原文件被删后 format 仍是 txt", gone_item.get("format") == "txt",
      gone_item.get("format"))
check("原文件被删后 filename 仍来自 front-matter",
      gone_item.get("filename") == "\u202e反转标题.txt", gone_item.get("filename"))

# ================================================================ 6b. 老数据：只有 engine 没有 format
section("6b. 只有 engine=text:plain 的老文本件也归为 txt")
eng_id = "20260101-000000-eng1"
eng_body = "老文本正文\n"
store.write_atomic(store.md_path(cfg.done_dir, eng_id), frontmatter.compose({
    "id": eng_id, "title": "老文本", "source": "", "domain": "",
    "created": store.now_iso(), "tags": [], "tags_manual": False,
    "engine": "text:plain", "words": 5,
    "sha256": frontmatter.sha256_of_body(eng_body),
    "origin": "upload", "filename": "老文本.txt", "size": len(eng_body),
}, eng_body))
store.touch_uploaded(cfg.done_dir, eng_id)
items = client.get("/api/items?limit=500").json().get("items") or []
eng_item = next((x for x in items if x.get("id") == eng_id), {})
check("缺少 format 字段时仍按 engine 判成 txt",
      eng_item.get("format") == "txt", eng_item.get("format"))
check("缺少 format 字段时 filename/origin 仍正确",
      (eng_item.get("filename") or "").endswith(".txt")
      and eng_item.get("origin") == "upload", eng_item)
# 清理，免得影响后面的快照比对
client.delete("/api/items/%s" % eng_id)
client.delete("/api/trash/%s" % eng_id)

# ================================================================ 7. 状态流转
section("7. 待拉取 → 已拉取")
r = client.post("/api/items/%s/pulled" % text_id)
check("pulled 200", r.status_code == 200, r.text[:200])
check("写了 .pulled 标记",
      os.path.exists(os.path.join(cfg.done_dir, "%s.pulled" % text_id)), text_id)
check("_index.tsv 追加了该 id",
      text_id in (open(os.path.join(cfg.done_dir, "_index.tsv"),
                       encoding="utf-8").read()), text_id)
pulled_items = client.get("/api/items?state=pulled&limit=500").json().get("items") or []
check("已拉取筛选里 state=pulled",
      any(x.get("id") == text_id and x.get("state") == "pulled"
          for x in pulled_items), text_id)
done_items = client.get("/api/items?state=done&limit=500").json().get("items") or []
check("待拉取筛选不再包含它",
      all(x.get("id") != text_id for x in done_items), text_id)
check(".upload 标记在 pulled 之后仍在",
      os.path.exists(marker), text_id)

# ================================================================ 8. 预览
section("8. 预览与 /file")
xss = ('<script>window.__pwned=1</script>\n'
       '<img src=x onerror="window.__pwned=2">\n'
       '<style>body{display:none}</style>\n'
       '正文结束')
r = submit(xss, title="XSS 文本")
x_id = ((r.json().get("accepted") or [{}])[0] or {}).get("id") or ""
r = client.get("/api/items/%s" % x_id)
check("GET /api/items/<id> 200", r.status_code == 200, r.status_code)
check("预览返回 text/markdown",
      "text/markdown" in (r.headers.get("content-type") or ""),
      r.headers.get("content-type"))
x_fm, x_body = frontmatter.split_frontmatter(r.text)
check("脚本/HTML 原样存成纯文本（不转义、不执行）",
      "<script>window.__pwned=1</script>" in x_body
      and "<img src=x onerror=" in x_body, x_body[:120])
check("预览只有一层 front-matter", r.text.startswith("---\n")
      and r.text.count("\n---\n") == 1, r.text[:60])
r = client.get("/api/items/%s/file" % x_id)
check("/file 200", r.status_code == 200, r.status_code)
check("/file 内容 == 原始文本", r.content == xss.encode("utf-8"), r.content[:80])
check("/file 强制附件（txt 不内联预览）",
      "attachment" in (r.headers.get("content-disposition") or ""),
      r.headers.get("content-disposition"))
check("/file 文件名带 .txt",
      ".txt" in (r.headers.get("content-disposition") or ""),
      r.headers.get("content-disposition"))
r = client.get("/api/items/%s?dl=1" % x_id)
check("?dl=1 带 attachment", "attachment" in
      (r.headers.get("content-disposition") or ""),
      r.headers.get("content-disposition"))
r = client.get("/api/items/%s/entries" % x_id)
check("文本条目没有压缩包条目 → 404", r.status_code == 404, r.status_code)
r = client.get("/api/items/notexist-text/file")
check("不存在的 id → 404", r.status_code == 404, r.status_code)
r = client.get("/api/items/..%2F..%2Fetc/file")
check("路径穿越 id → 404（静态层先吃掉，不落到文件端点）",
      r.status_code == 404, r.status_code)
r = client.get("/api/items/..%2F..%2Fetc")
check("路径穿越正文端点 → 404", r.status_code == 404, r.status_code)
r = client.get("/api/trash/../texts")
check("回收站路径穿越 → 404/405（不会命中别的路由）",
      r.status_code in (404, 405), r.status_code)

# ================================================================ 9. 去重
section("9. 正文 sha256 去重")
before = snapshot()
r = submit(plain)
dup = r.json().get("duplicated") or []
check("同一段正文再次提交 → duplicated",
      r.status_code == 200 and len(dup) == 1, r.text[:300])
check("duplicated 指向第一次的 id", bool(dup) and dup[0].get("id") == text_id, dup)
check("duplicated 的 filename 与第一次一致",
      bool(dup) and dup[0].get("filename") == "第一行是正文开头.txt", dup)
check("重复提交不再写文件（done/uploads 集合不变）", snapshot() == before,
      sorted(snapshot()[0] ^ before[0])[:5])
r = submit(plain + "   \n", title="换个标题")
check("标题不同但正文相同（仅尾部空白差异）→ 不算重复",
      len(r.json().get("accepted") or []) == 1, r.text[:200])
r = client.post("/api/uploads", files=[
    ("files", ("同文.md", plain.encode("utf-8"), "text/markdown"))])
check("先录文本再上传同一正文 → 上传命中同一个 duplicated id",
      len(r.json().get("duplicated") or []) == 1
      and r.json()["duplicated"][0].get("id") == text_id, r.text[:300])

# ================================================================ 10. 回收站闭环
section("10. 删除 / 恢复 / 彻底删除 / 清空")
check("删除前原文件存在", bool(raw_of(text_id)), text_id)
r = client.delete("/api/items/%s" % text_id)
check("移入回收站 200", r.status_code == 200, r.text[:200])
check("uploads/ 不留原文件", not raw_of(text_id), text_id)
check("trash 有处理稿 + 原文件 + 标记",
      os.path.exists(store.md_path(cfg.trash_dir, text_id))
      and bool(store.find_trash_upload(cfg.trash_dir, text_id))
      and os.path.exists(os.path.join(cfg.trash_dir, "%s.upload" % text_id)),
      sorted(n for n in os.listdir(cfg.trash_dir) if text_id in n))
titem = next((x for x in (client.get("/api/trash?limit=500")
                          .json().get("items") or [])
              if x.get("id") == text_id), {})
check("回收站项 format/origin/filename/size 完整",
      titem.get("format") == "txt" and titem.get("origin") == "upload"
      and titem.get("filename") == "第一行是正文开头.txt"
      and titem.get("size") == len(plain.encode("utf-8")), titem)
check("回收站项 pulled=true（删的是已拉取的）", titem.get("pulled") is True, titem)
r = client.post("/api/trash/%s/restore" % text_id)
check("恢复 200 且 state=pulled", r.status_code == 200
      and r.json().get("state") == "pulled", r.text[:200])
check("恢复后原文件回到 uploads/", bool(raw_of(text_id)), text_id)
check("恢复后原始文件仍是 <id>.txt（扩展名没被白名单改成 md）",
      (raw_of(text_id) or "").endswith("%s.txt" % text_id), raw_of(text_id))
check("恢复后 .upload / .pulled 标记都在",
      os.path.exists(marker)
      and os.path.exists(os.path.join(cfg.done_dir, "%s.pulled" % text_id)),
      text_id)
r = client.get("/api/items/%s/file" % text_id)
check("恢复后 /file 能读到原字节",
      r.status_code == 200 and r.content == plain.encode("utf-8"),
      r.status_code)
client.delete("/api/items/%s" % text_id)
r = client.delete("/api/trash/%s" % text_id)
check("彻底删除 200", r.status_code == 200, r.text[:200])
check("彻底删除后 done/uploads/trash 都不留",
      not os.path.exists(store.md_path(cfg.done_dir, text_id))
      and not raw_of(text_id)
      and not store.find_trash_upload(cfg.trash_dir, text_id)
      and not os.path.exists(store.md_path(cfg.trash_dir, text_id)),
      text_id)
check("gone 日志记录了这次彻底删除", text_id in gone_text(),
      gone_text()[-160:])

r = submit("回收站清空用例", title="待清空")
e_id = ((r.json().get("accepted") or [{}])[0] or {}).get("id") or ""
client.delete("/api/items/%s" % e_id)
r = client.delete("/api/trash")
check("清空回收站 200 且带走文本件原文件",
      r.status_code == 200 and not store.find_trash_upload(cfg.trash_dir, e_id)
      and not os.path.exists(store.md_path(cfg.trash_dir, e_id)),
      (r.status_code, r.text[:120]))

# ================================================================ 11. CSRF
section("11. CSRF：跨站写请求被拒")
snap = snapshot()
r = submit("跨站文本", headers={"Sec-Fetch-Site": "cross-site"})
check("Sec-Fetch-Site: cross-site → 403", r.status_code == 403, r.status_code)
check("403 是 JSON detail=跨站请求被拒绝",
      r.headers.get("content-type", "").startswith("application/json")
      and (r.json() or {}).get("detail") == "跨站请求被拒绝", r.text[:200])
r = submit("跨站文本", headers={"Origin": "https://evil.example"})
check("Origin 与 Host 不一致 → 403", r.status_code == 403, r.status_code)
r = submit("跨站文本", headers={"Origin": "https://evil.example",
                                "Sec-Fetch-Site": "same-origin"})
check("Origin 不一致优先于 same-origin → 403", r.status_code == 403,
      r.status_code)
check("三次跨站尝试都没落盘", snapshot() == snap, snap)
r = submit("同源文本", headers={"Origin": "http://testserver"})
check("同源 Origin 放行", r.status_code == 200, r.status_code)
r = submit("同源文本", headers={"Sec-Fetch-Site": "same-origin"})
check("同源 Sec-Fetch-Site 放行（其余 200 均属这条）", r.status_code == 200,
      r.status_code)

# ================================================================ 12. 维护
section("12. 孤儿清理 / 保留策略覆盖文本件")
snap = snapshot()
orphan_raw = store.upload_path(cfg.uploads_dir, "20260101-000000-orp1", "txt")
keep_id = "20260101-000001-kee1"
store.write_atomic(orphan_raw, b"orphan text")
store.write_atomic(store.upload_path(cfg.uploads_dir, keep_id, "txt"), b"keep")
store.write_atomic(store.md_path(cfg.done_dir, keep_id),
                   "# keep\n\nkeep body\n")
store.touch_uploaded(cfg.done_dir, keep_id)
import time  # noqa: E402
ts = time.time() - 2 * 86400
os.utime(orphan_raw, (ts, ts))
removed = store.cleanup_orphan_uploads(cfg.uploads_dir, cfg.done_dir)
check("无 done md 的 <id>.txt 被当孤儿清掉",
      not os.path.exists(orphan_raw) and orphan_raw in removed, removed)
check("有 md+标记的 <id>.txt 保留",
      os.path.exists(store.upload_path(cfg.uploads_dir, keep_id, "txt")),
      keep_id)
for p in (store.upload_path(cfg.uploads_dir, keep_id, "txt"),
          store.md_path(cfg.done_dir, keep_id),
          os.path.join(cfg.done_dir, "%s.upload" % keep_id)):
    try:
        os.remove(p)
    except OSError:
        pass

# 保留策略：文本件和 md/zip 上传件一起计入 upload_max_items
old_limit = cfg.upload_max_items
cfg.upload_max_items = 0
try:
    before_dirs = snapshot()
    pruned = maintain.enforce_upload_limit(cfg, dry_run=True)
finally:
    cfg.upload_max_items = old_limit
check("upload_max_items=0 时 dry_run 会列出所有上传件（含文本件）",
      bool(pruned), len(pruned))
check("dry_run 不动磁盘", snapshot() == before_dirs, before_dirs)
uploaded = store.state_of_done(cfg.done_dir)[2]
missing = [i for i in uploaded
           if not os.path.exists(os.path.join(cfg.done_dir, "%s.upload" % i))]
check("每个上传集合里的 id 都有 .upload 标记", not missing, missing)
txt_ids = [i for i in uploaded if (raw_of(i) or "").endswith(".txt")]
check("上传集合里混有文本件（.txt 原文件 + .upload 标记）",
      bool(txt_ids), (sorted(uploaded)[:5], txt_ids))
check("文本件 id 同时出现在保留策略候选里",
      all(i in pruned for i in txt_ids),
      [i for i in txt_ids if i not in pruned])

# ================================================================ 13. I/O 隔离
section("13. 写盘失败 → 回滚干净（含 .tmp）")
r = submit("IOFAIL-TEXT 正文", title="IOFAIL-TEXT")
ok_id = ((r.json().get("accepted") or [{}])[0] or {}).get("id") or ""
check("回滚用例先成功录入一条", bool(ok_id), r.text[:200])
real_write = store.write_atomic


def flaky_write(path, content, encoding="utf-8"):
    """模拟"写到一半失败"：只对 IOFAIL-TEXT 的 done md 触发。

    模拟点选在 raw 已落盘之后 —— 这正是回滚路径里最危险的一步：
    只删 md/标记不删 raw，uploads/ 就会永久留下一个孤儿。
    """
    blob = content if isinstance(content, bytes) else content.encode(encoding)
    if path.startswith(cfg.done_dir) and b"IOFAIL-TEXT" in blob:
        raise OSError("simulated disk failure")
    return real_write(path, content, encoding)


snap = snapshot()
store.write_atomic = flaky_write
try:
    raw_before = len(snap[1])
    r = submit("IOFAIL-TEXT 第二份正文", title="IOFAIL-TEXT-2")
finally:
    store.write_atomic = real_write
check("写盘失败 → 500（不是半成品 200）", r.status_code == 500, r.status_code)
check("回滚后 uploads/ 没多出任何文件", len(snapshot()[1]) == raw_before,
      sorted(snapshot()[1])[-3:])
# 回滚必须连 done md 和 .upload 标记一起撤：漏一个就会留下"有 md 没原文件"
# 的畸形条目（列表里看得见，/file 永远 404）。
new_done = snapshot()[0] - snap[0]
check("回滚后 done/ 没留下 md 或 .upload 标记", not new_done, sorted(new_done))
check("回滚后 trash/ 也没多出东西", snapshot()[2] == snap[2],
      sorted(snapshot()[2] ^ snap[2]))
check("回滚后没有 .tmp 残留",
      not [n for n in os.listdir(cfg.uploads_dir) if n.startswith(".")]
      and not [n for n in os.listdir(cfg.done_dir)
               if n.startswith(".") and n.endswith(".tmp")],
      ([n for n in os.listdir(cfg.uploads_dir) if n.startswith(".")],
       [n for n in os.listdir(cfg.done_dir) if n.startswith(".")]))
leak = [n for n in os.listdir(cfg.done_dir) if n.endswith(".md.keep")]
for n in leak:
    os.remove(os.path.join(cfg.done_dir, n))

# 原始文件写盘失败（raw 那一步就挂）：也要 500 且不留任何东西
real_write_raw = store.write_atomic


def flaky_raw(path, content, encoding="utf-8"):
    blob = content if isinstance(content, bytes) else content.encode(encoding)
    if path.startswith(cfg.uploads_dir) and b"IOFAIL-RAW" in blob:
        raise OSError("simulated raw write failure")
    return real_write_raw(path, content, encoding)


snap = snapshot()
store.write_atomic = flaky_raw
try:
    r = submit("IOFAIL-RAW 正文", title="IOFAIL-RAW")
finally:
    store.write_atomic = real_write_raw
check("原始文件写盘失败 → 500", r.status_code == 500, r.status_code)
check("原始文件写盘失败后磁盘完全不变", snapshot() == snap,
      (sorted(snapshot()[0] ^ snap[0]), sorted(snapshot()[1] ^ snap[1])))

# 上传接口（md 分支）复用同一个写入助手：同样回滚 raw 和 .tmp
real_write_md = store.write_atomic


def flaky_md(path, content, encoding="utf-8"):
    blob = content if isinstance(content, bytes) else content.encode(encoding)
    if path.startswith(cfg.done_dir) and b"IOFAIL-UPLOAD" in blob:
        # 故意先按真实写入留下 .tmp，模拟 fsync 之后 replace 之前挂掉
        tmp = os.path.join(os.path.dirname(os.path.abspath(path)),
                           ".%s.tmp" % os.path.basename(path))
        with open(tmp, "wb") as f:
            f.write(blob)
        raise OSError("simulated md write failure")
    return real_write_md(path, content, encoding)


snap = snapshot()
store.write_atomic = flaky_md
try:
    r = client.post("/api/uploads", files=[
        ("files", ("io-fail.md", b"# IOFAIL-UPLOAD\n\nbody\n",
                   "text/markdown"))])
finally:
    store.write_atomic = real_write_md
rej = r.json().get("rejected") or []
check("上传 md 写盘失败 → rejected reason=io_error",
      r.status_code == 200 and len(rej) == 1
      and rej[0].get("reason") == "io_error", r.text[:200])
check("上传 md 回滚后 uploads/done 与 .tmp 都干净", snapshot() == snap,
      ([n for n in os.listdir(cfg.uploads_dir) if n.startswith(".")],
       sorted(snapshot()[1] ^ snap[1])))

# 正文里夹 NUL：不 500、不落盘 NUL（clean_text 的 NUL 分支）
r = submit("前\x00后", title="夹 NUL")
nul_id = (((r.json().get("accepted") or [{}])[0] or {}).get("id")
          if r.status_code == 200 else "")
check("正文夹 NUL → 200", r.status_code == 200, r.status_code)
check("夹 NUL 的正文落盘字节不含 NUL",
      bool(nul_id) and b"\x00" not in open(raw_of(nul_id), "rb").read(),
      nul_id)
check("夹 NUL 的正文被保留为「前后」（NUL 被丢掉）",
      bool(nul_id) and open(raw_of(nul_id), "rb").read() == "前后".encode("utf-8"),
      bool(nul_id) and open(raw_of(nul_id), "rb").read())

# 标题上限按**字符**算：300 个 emoji（1200 字节）应通过，301 个应拒绝
r = submit("正文", title="😀" * 300)
check("标题 300 个 emoji（1200 字节）→ 200", r.status_code == 200,
      (r.status_code, r.text[:120]))
r = submit("正文", title="😀" * 301)
check("标题 301 个 emoji → 400", r.status_code == 400, r.status_code)

# ================================================================ 14. 并发去重
section("14. 并发录入同一段正文")
conc = "并发录入的同一段正文\n"
barrier = threading.Barrier(2)
conc_results = [None, None]
conc_errors = []


def _conc(idx):
    try:
        c = TestClient(fastapi_app)
        barrier.wait(timeout=10)
        resp = c.post("/api/texts", json={"text": conc})
        conc_results[idx] = (resp.status_code, resp.json())
    except Exception as e:  # noqa: BLE001
        conc_errors.append("%s: %s" % (type(e).__name__, e))


threads = [threading.Thread(target=_conc, args=(i,)) for i in range(2)]
for t in threads:
    t.start()
for t in threads:
    t.join(20)
check("并发线程无异常", not conc_errors, conc_errors)
check("两个请求都 200", all(x and x[0] == 200 for x in conc_results),
      conc_results)
acc_all, dup_all = [], []
for item in conc_results:
    if item:
        acc_all += item[1].get("accepted") or []
        dup_all += item[1].get("duplicated") or []
check("恰好 1 accepted + 1 duplicated",
      len(acc_all) == 1 and len(dup_all) == 1, (acc_all, dup_all))
check("duplicated 指向 accepted 的 id",
      len(acc_all) == 1 and len(dup_all) == 1
      and dup_all[0].get("id") == acc_all[0].get("id"), (acc_all, dup_all))

# ================================================================ 汇总
print("\n" + "=" * 64)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("TEXT: %d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    print("\n失败明细：")
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:240]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

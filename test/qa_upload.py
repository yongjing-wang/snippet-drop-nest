# -*- coding: utf-8 -*-
"""上传文档（POST /api/uploads）契约测试。

覆盖：
  * 成功上传 / 多文件 / .markdown 扩展名
  * 超限 / 类型拒绝 / 空文件 / 非 UTF-8 / 二进制
  * 正文 sha256 去重（同批 + 已存在 done/）
  * 列表字段 format/origin/filename/size + done/pulled 状态、上传件可 pulled
  * GET /api/items/<id>/file 原文件与 ?dl=1
  * 回收站删除 → 恢复 → 彻底删除 → 清空，uploads/ 原始文件闭环

用法：
    python test/qa_upload.py          # 跑全部
    python test/qa_upload.py -v       # 打印每条细节
"""
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_upload_")
CFG = os.path.join(TMP, "config.ini")
# 上限刻意调小（4096 字节），不用真的造 10 MiB 文件也能验证 too_large。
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
[worker]
poll_interval = 3
[tagger]
threshold = 3.0
max_tags = 2
min_ratio = 0.6
title_bonus = 6.0
lead_bonus = 2.0
max_tag_chars = 100000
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
from app import frontmatter, maintain, store  # noqa: E402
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


def upload(files):
    """files: [(filename, bytes)] → response。"""
    parts = [("files", (name, data, "text/markdown"))
             for name, data in files]
    return client.post("/api/uploads", files=parts)


def uploads_of(id_):
    return store.find_upload(cfg.uploads_dir, id_)


def done_md(id_):
    with open(store.md_path(cfg.done_dir, id_), encoding="utf-8") as f:
        return f.read()


def make_url_item(id_, source="https://example.com/a"):
    import datetime
    fm = {
        "id": id_, "title": "URL 条目", "source": source,
        "domain": "example.com",
        "created": datetime.datetime.now().astimezone().replace(
            microsecond=0).isoformat(),
        "tags": [], "tags_manual": False, "engine": "fetch:trafilatura",
        "words": 10, "sha256": "url-sha-%s" % id_,
    }
    store.write_atomic(store.md_path(cfg.done_dir, id_),
                       frontmatter.compose(fm, "# URL 正文\n\n内容。\n"))


# ================================================================ 0. 配置默认值
section("0. 配置默认值")
check("config.py 默认 upload_max_bytes = 10485760",
      DEFAULTS["limits"]["upload_max_bytes"] == "10485760",
      DEFAULTS["limits"].get("upload_max_bytes"))
check("测试配置覆盖生效", cfg.upload_max_bytes == 4096, cfg.upload_max_bytes)
r = client.post("/api/uploads")
check("没有 files 字段 → 400（不是 422）", r.status_code == 400, r.status_code)

queue_before = set(store.list_queue_ids(cfg.queue_dir))

# ================================================================ 1. 成功上传
section("1. 成功上传 + 标题优先级")
plain_body = "# 一级标题\n\n这是上传的正文，包含一点内容。\n"
r = upload([("我的笔记.md", plain_body.encode("utf-8"))])
check("上传 200", r.status_code == 200, r.text[:300])
d = r.json() if r.status_code == 200 else {}
acc = (d.get("accepted") or [])
check("accepted 1 条", len(acc) == 1, d)
first = acc[0] if acc else {}
for k in ("id", "title", "filename", "format", "size"):
    check("accepted 含 %s" % k, k in first, first)
check("标题取正文第一个 H1", first.get("title") == "一级标题", first.get("title"))
check("format = md", first.get("format") == "md", first.get("format"))
check("size = 原始字节数", first.get("size") == len(plain_body.encode("utf-8")),
      first.get("size"))
plain_id = first.get("id") or ""
check("原始文件写到 uploads/<id>.md",
      bool(plain_id) and os.path.exists(store.upload_path(cfg.uploads_dir, plain_id, "md")),
      uploads_of(plain_id) if plain_id else "-")
check("处理稿写到 done/<id>.md",
      bool(plain_id) and os.path.exists(store.md_path(cfg.done_dir, plain_id)),
      plain_id)

fm, body = frontmatter.split_frontmatter(done_md(plain_id)) if plain_id else ({}, "")
check("front-matter format=md", fm.get("format") == "md", fm)
check("front-matter origin=upload", fm.get("origin") == "upload", fm)
check("front-matter filename 保留原名", fm.get("filename") == "我的笔记.md", fm)
check("front-matter size 是整数", fm.get("size") == len(plain_body.encode("utf-8")),
      fm.get("size"))
check("正文没有被套两层 front-matter",
      body.startswith("# 一级标题") and not body.lstrip().startswith("---"),
      body[:80])
check("上传不进 worker 队列", set(store.list_queue_ids(cfg.queue_dir)) == queue_before,
      store.list_queue_ids(cfg.queue_dir))
check("上传没有 .pulled 标记",
      not os.path.exists(os.path.join(cfg.done_dir, "%s.pulled" % plain_id)),
      plain_id)

# 文件名兜底
no_title = "没有任何一级标题的正文。\n"
r = upload([("文件名兜底.md", no_title.encode("utf-8"))])
stem_id = (r.json().get("accepted") or [{}])[0].get("id", "")
check("无 H1 时标题取文件名去扩展名",
      (r.json().get("accepted") or [{}])[0].get("title") == "文件名兜底",
      r.text[:200])

# 自带 front-matter：title 优先、正文不双层
own = ('---\ntitle: "自带标题"\ntags: ["AI", "上传"]\n---\n\n'
       '# 正文一级标题\n\n自带 front-matter 的正文。\n')
r = upload([("自带头.markdown", own.encode("utf-8"))])
own_acc = (r.json().get("accepted") or [])
check(".markdown 扩展名也接受", len(own_acc) == 1, r.text[:300])
own_id = own_acc[0]["id"] if own_acc else ""
check("自带 front-matter 的 title 优先",
      own_acc and own_acc[0].get("title") == "自带标题",
      own_acc[0].get("title") if own_acc else r.text[:200])
own_fm, own_body = frontmatter.split_frontmatter(done_md(own_id)) if own_id else ({}, "")
check("自带 front-matter 后正文不重复 --- 头",
      own_body.startswith("# 正文一级标题") and "title:" not in own_body[:40],
      own_body[:100])
check("自带 tags 被保留", own_fm.get("tags") == ["AI", "上传"], own_fm.get("tags"))

# ================================================================ 2. 多文件
section("2. 一次多文件")
r = upload([
    ("多文件一.md", "# 多文件一\n\n第一篇正文。\n".encode("utf-8")),
    ("多文件二.md", "# 多文件二\n\n第二篇正文。\n".encode("utf-8")),
])
multi = r.json().get("accepted") or []
check("一次上传两个文件 accepted 2", r.status_code == 200 and len(multi) == 2,
      r.text[:300])

# ================================================================ 3. 逐文件拒绝
section("3. 逐文件拒绝（稳定 reason 枚举）")
uploads_before_reject = set(os.listdir(cfg.uploads_dir))
r = upload([
    ("太大.md", b"# big\n" + b"a" * 5000),
    ("图片.pdf", b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"),
    ("空.md", b""),
    ("坏编码.md", b"# bad\n\xff\xfe\n"),
    ("二进制.md", b"# bin\n\x00\x01\x02\n"),
])
rej = r.json().get("rejected") or []
check("混合上传 200", r.status_code == 200, r.text[:300])
check("全部被拒：accepted 为空", not (r.json().get("accepted") or []), r.text[:200])
reasons = {x.get("filename"): x.get("reason") for x in rej}
check("超限 → too_large", reasons.get("太大.md") == "too_large", reasons)
check("PDF → unsupported_type", reasons.get("图片.pdf") == "unsupported_type", reasons)
check("空文件 → empty", reasons.get("空.md") == "empty", reasons)
check("非 UTF-8 → invalid_encoding", reasons.get("坏编码.md") == "invalid_encoding",
      reasons)
check("二进制（NUL）→ not_text", reasons.get("二进制.md") == "not_text",
      reasons)
check("被拒文件没有落盘（uploads/ 集合完全不变）",
      set(os.listdir(cfg.uploads_dir)) == uploads_before_reject,
      (sorted(uploads_before_reject), sorted(os.listdir(cfg.uploads_dir))))
check("rejected 项不带 id（只有 filename/reason）",
      all("id" not in x for x in rej), rej)

# ================================================================ 4. 去重
section("4. 正文 sha256 去重")
done_before_dup = set(os.listdir(cfg.done_dir))
r = upload([("重复.md", plain_body.encode("utf-8"))])
dup = r.json().get("duplicated") or []
check("已存在 done/ 的正文 → duplicated",
      r.status_code == 200 and len(dup) == 1 and dup[0].get("id") == plain_id,
      r.text[:300])
check("duplicated[0].filename 正确",
      bool(dup) and dup[0].get("filename") == "重复.md", dup)
check("重复不再写新 done 文件（done/ 集合完全不变）",
      set(os.listdir(cfg.done_dir)) == done_before_dup,
      (sorted(done_before_dup), sorted(os.listdir(cfg.done_dir))))

batch = "# 同批重复\n\n这一段只应该落一份。\n"
r = upload([("同批一.md", batch.encode("utf-8")),
            ("同批二.md", batch.encode("utf-8"))])
d = r.json()
check("同批重复：accepted 1 + duplicated 1",
      len(d.get("accepted") or []) == 1 and len(d.get("duplicated") or []) == 1,
      d)

# ================================================================ 5. 列表契约
section("5. GET /api/items 字段与 done/pulled 状态")
make_url_item("20260101-000000-url1")
r = client.get("/api/items?limit=500")
items = r.json().get("items") or []
item = next((x for x in items if x.get("id") == plain_id), {})
check("列表里出现上传文档", bool(item), [x.get("id") for x in items][:5])
for k in ("format", "origin", "filename", "size"):
    check("上传项含 %s" % k, k in item, item)
check("上传项 state=done（待拉取）", item.get("state") == "done", item.get("state"))
check("上传项 origin=upload", item.get("origin") == "upload", item.get("origin"))
check("上传项 filename 正确", item.get("filename") == "我的笔记.md",
      item.get("filename"))
check("md 上传项 entries=0", item.get("entries") == 0, item.get("entries"))

url_item = next((x for x in items if x.get("id") == "20260101-000000-url1"), {})
check("URL 项默认 format=md", url_item.get("format") == "md", url_item.get("format"))
check("URL 项默认 origin=url", url_item.get("origin") == "url", url_item.get("origin"))
check("URL 项 filename 为空", url_item.get("filename") == "", url_item.get("filename"))
check("URL 项 size 固定 0", url_item.get("size") == 0, url_item.get("size"))
check("URL 项 state 仍为 done", url_item.get("state") == "done",
      url_item.get("state"))

# 兼容别名仍可筛上传件，但对外 state 不得再是 uploaded
r = client.get("/api/items?state=uploaded&limit=500")
d = r.json()
check("state=uploaded 兼容别名只筛上传件且 state 为 done",
      bool(d.get("items"))
      and all(x.get("origin") == "upload" and x.get("state") == "done"
              for x in d["items"]),
      [(x.get("id"), x.get("state")) for x in d.get("items", [])])

r = client.get("/api/items?state=done&limit=500")
d = r.json()
check("state=done 包含上传件和 URL 条目",
      all(x.get("state") == "done" for x in d.get("items", []))
      and any(x.get("id") == plain_id for x in d.get("items", []))
      and any(x.get("id") == "20260101-000000-url1" for x in d.get("items", [])),
      [(x.get("id"), x.get("origin"), x.get("state")) for x in d.get("items", [])])
done_total = d.get("total", 0)

r = client.get("/api/health")
h = r.json()
check("health 不再有 uploaded 计数", "uploaded" not in h, h)
check("health.done 包含上传件", h.get("done") == done_total, h)
r = client.get("/api/stats")
s = r.json()
check("stats 不再有 uploaded 计数", "uploaded" not in s, s)
check("stats.done 包含上传件", s.get("done") == done_total, s)

# ================================================================ 6. 原始文件端点
section("6. GET /api/items/<id>/file")
r = client.get("/api/items/%s/file" % plain_id)
check("原始文件 200", r.status_code == 200, r.status_code)
check("原始文件内容一致", r.content == plain_body.encode("utf-8"),
      r.content[:80])
check("media type 是 markdown",
      "markdown" in (r.headers.get("content-type") or ""),
      r.headers.get("content-type"))
r = client.get("/api/items/%s/file?dl=1" % plain_id)
check("dl=1 有 attachment 头",
      "attachment" in (r.headers.get("content-disposition") or ""),
      r.headers.get("content-disposition"))
r = client.get("/api/items/20260101-000000-url1/file")
check("URL 条目没有原始文件 → 404", r.status_code == 404, r.status_code)
r = client.get("/api/items/notexist/file")
check("不存在 id → 404", r.status_code == 404, r.status_code)

# ================================================================ 7. 回收站闭环
section("7. 回收站：删除 → 恢复 → 彻底删除")
raw_before = uploads_of(plain_id)
check("删除前原始文件存在", bool(raw_before) and os.path.exists(raw_before), raw_before)

r = client.delete("/api/items/%s" % plain_id)
check("移入回收站 200", r.status_code == 200, r.text[:200])
check("删除后 uploads/ 不留原文件", not uploads_of(plain_id), uploads_of(plain_id))
check("回收站里有原始文件", bool(store.find_trash_upload(cfg.trash_dir, plain_id)),
      os.listdir(cfg.trash_dir))
check("回收站里有处理稿",
      os.path.exists(store.md_path(cfg.trash_dir, plain_id)),
      os.listdir(cfg.trash_dir))

r = client.get("/api/trash?limit=500")
trash_items = r.json().get("items") or []
titem = next((x for x in trash_items if x.get("id") == plain_id), {})
check("回收站项含 format/origin/filename/size（原字节）",
      titem.get("format") == "md" and titem.get("origin") == "upload"
      and titem.get("filename") == "我的笔记.md"
      and titem.get("size") == len(plain_body.encode("utf-8")), titem)

r = client.get("/api/items?state=done&limit=500")
check("删除后 done 列表不含该条",
      all(x.get("id") != plain_id for x in (r.json().get("items") or [])),
      plain_id)

r = client.post("/api/trash/%s/restore" % plain_id)
check("恢复 200 且 state=done",
      r.status_code == 200 and r.json().get("state") == "done", r.text[:200])
check("恢复后原始文件回到 uploads/",
      bool(uploads_of(plain_id)) and os.path.exists(uploads_of(plain_id)),
      uploads_of(plain_id))
r = client.get("/api/items/%s/file" % plain_id)
check("恢复后 /file 又能读到原字节",
      r.status_code == 200 and r.content == plain_body.encode("utf-8"),
      r.status_code)

r = client.delete("/api/items/%s" % plain_id)
check("再次移入回收站 200", r.status_code == 200, r.status_code)
r = client.delete("/api/trash/%s" % plain_id)
check("彻底删除 200", r.status_code == 200, r.text[:200])
check("彻底删除后 uploads/ 无原文件", not uploads_of(plain_id), uploads_of(plain_id))
check("彻底删除后 trash/ 无原文件",
      not store.find_trash_upload(cfg.trash_dir, plain_id),
      os.listdir(cfg.trash_dir))
check("彻底删除后 done/ 无处理稿",
      not os.path.exists(store.md_path(cfg.done_dir, plain_id)), plain_id)
gone_files = [n for n in os.listdir(cfg.gone_dir) if n.endswith(".log")] \
    if os.path.isdir(cfg.gone_dir) else []
gone_text = "".join(open(os.path.join(cfg.gone_dir, n), encoding="utf-8").read()
                    for n in gone_files)
check("gone 日志照旧记录该 id", plain_id in gone_text, gone_text[:200])

# 清空回收站也要带走原文件
r = upload([("待清空.md", "# 待清空\n\n清空回收站测试。\n".encode("utf-8"))])
empty_id = (r.json().get("accepted") or [{}])[0].get("id", "")
check("清空用例上传成功", bool(empty_id), r.text[:200])
client.delete("/api/items/%s" % empty_id)
check("清空前 uploads/ 已无原文件", not uploads_of(empty_id), empty_id)
r = client.delete("/api/trash")
check("清空回收站 200", r.status_code == 200, r.text[:200])
check("清空后原文件没有残留", not store.find_trash_upload(cfg.trash_dir, empty_id),
      empty_id)

# ================================================================ 8. 预览端点 + BOM/CRLF
section("8. 预览端点与 BOM/CRLF")
hr_body = "---\n先说一句话。\n---\n\n# 真标题\n\n正文保留。\n"
r = upload([("hr.md", hr_body.encode("utf-8"))])
hr_acc = r.json().get("accepted") or []
hr_id = hr_acc[0]["id"] if hr_acc else ""
check("正文水平线块不被误当 front-matter",
      len(hr_acc) == 1 and hr_acc[0].get("title") == "真标题", r.text[:300])
hr_fm, hr_b = frontmatter.split_frontmatter(done_md(hr_id)) if hr_id else ({}, "")
check("水平线块正文完整保留（含“先说一句话”）",
      hr_b.startswith("---\n先说一句话。") and "# 真标题" in hr_b, hr_b[:120])
r = client.get("/api/items/%s" % hr_id)
check("预览也保留水平线块正文",
      "先说一句话。" in r.text and "# 真标题" in r.text, r.text[:200])
preview_body = "# 预览标题\n\n预览正文。\n"
r = upload([("preview.md", preview_body.encode("utf-8"))])
preview_id = (r.json().get("accepted") or [{}])[0].get("id", "")
check("预览用例上传成功", bool(preview_id), r.text[:200])
r = client.get("/api/items/%s" % preview_id)
check("GET /api/items/<id> 200", r.status_code == 200, r.status_code)
md = r.text
check("预览正文以 front-matter 开头", md.startswith("---\n"), md[:40])
check("预览正文只有一层 ---（分隔符恰好 2 个）", md.count("---") == 2,
      md[:200])
preview_fm, preview_b = frontmatter.split_frontmatter(md)
check("预览 body 以首个 H1 开头", preview_b.startswith("# 预览标题"), preview_b[:80])
check("预览 front-matter title 正确", preview_fm.get("title") == "预览标题",
      preview_fm.get("title"))
r = client.get("/api/items/%s?dl=1" % preview_id)
check("预览 ?dl=1 带 attachment",
      "attachment" in (r.headers.get("content-disposition") or ""),
      r.headers.get("content-disposition"))

bom = b"\xef\xbb\xbf# T\r\n\r\nbody\r\n"
r = upload([("bom.md", bom)])
bom_acc = r.json().get("accepted") or []
bom_id = bom_acc[0]["id"] if bom_acc else ""
check("BOM+CRLF 上传成功", len(bom_acc) == 1, r.text[:300])
check("BOM+CRLF 标题 = T", bom_acc and bom_acc[0].get("title") == "T",
      bom_acc[0].get("title") if bom_acc else r.text[:200])
bom_done = done_md(bom_id) if bom_id else ""
bom_fm, bom_body = frontmatter.split_frontmatter(bom_done) if bom_id else ({}, "")
check("BOM 入库前剥掉", not bom_done.startswith("\ufeff"), repr(bom_done[:10]))
check("正文行尾统一为 LF", "\r" not in bom_done, repr(bom_done[:120]))
check("BOM+CRLF 正文 = # T\\n\\nbody\\n", bom_body == "# T\n\nbody\n",
      repr(bom_body))
r = client.get("/api/items/%s/file" % bom_id)
check("GET /file 原字节返回（保留 BOM+CRLF）", r.content == bom, r.content[:80])

r = upload([("lf.md", b"# T\n\nbody\n")])
lf_dup = r.json().get("duplicated") or []
check("LF 版本命中同一个 duplicated id",
      len(lf_dup) == 1 and lf_dup[0].get("id") == bom_id, r.text[:300])

# ================================================================ 9. 体积边界 + 混批
section("9. 体积边界与混批")
head = b"# boundary\n\n"
exact = head + b"a" * (4096 - len(head))
over = head + b"a" * (4097 - len(head))
check("构造的边界样本长度正确", len(exact) == 4096 and len(over) == 4097,
      (len(exact), len(over)))
r = upload([("exact.md", exact)])
check("恰好 4096 字节 → accepted", len(r.json().get("accepted") or []) == 1,
      r.text[:300])
r = upload([("over.md", over)])
over_rej = r.json().get("rejected") or []
check("4097 字节 → too_large",
      len(over_rej) == 1 and over_rej[0].get("reason") == "too_large", r.text[:300])

g1 = b"# mixed-one\n\nfirst good\n"
g2 = b"# mixed-two\n\nsecond good\n"
bad = b"# mixed-bad\n\n" + b"x" * 5000
r = upload([("mixed-one.md", g1), ("mixed-bad.md", bad), ("mixed-two.md", g2)])
d = r.json()
check("混批 2 accepted + 1 rejected",
      len(d.get("accepted") or []) == 2 and len(d.get("rejected") or []) == 1
      and d["rejected"][0].get("reason") == "too_large", d)
for a in d.get("accepted") or []:
    check("混批好文件 %s 真落盘" % a.get("filename"),
          os.path.exists(store.upload_path(cfg.uploads_dir, a["id"], "md"))
          and os.path.exists(store.md_path(cfg.done_dir, a["id"])), a)

# ================================================================ 10. 并发去重
section("10. 并发去重（1 accepted + 1 duplicated）")
conc_body = b"# concurrent\n\nsame body from two threads\n"
done_before_conc = set(os.listdir(cfg.done_dir))
uploads_before_conc = set(os.listdir(cfg.uploads_dir))
barrier = threading.Barrier(2)
conc_results = [None, None]
conc_errors = []


def _conc_worker(idx):
    try:
        c = TestClient(fastapi_app)
        barrier.wait(timeout=10)
        resp = c.post("/api/uploads", files=[
            ("files", ("并发.md", conc_body, "text/markdown")),
        ])
        conc_results[idx] = (resp.status_code, resp.json())
    except Exception as e:  # noqa: BLE001
        conc_errors.append("%s: %s" % (type(e).__name__, e))


threads = [threading.Thread(target=_conc_worker, args=(i,)) for i in range(2)]
for t in threads:
    t.start()
for t in threads:
    t.join(20)

check("并发线程都结束", all(not t.is_alive() for t in threads), threads)
check("并发线程无异常", not conc_errors, conc_errors)
check("并发两请求都是 200",
      all(x and x[0] == 200 for x in conc_results), conc_results)
acc_all = []
dup_all = []
for item in conc_results:
    if item:
        acc_all += item[1].get("accepted") or []
        dup_all += item[1].get("duplicated") or []
check("并发结果恰好 1 accepted", len(acc_all) == 1,
      [r for r in conc_results])
check("并发结果恰好 1 duplicated", len(dup_all) == 1,
      [r for r in conc_results])
check("duplicated 指向 accepted 的 id",
      len(acc_all) == 1 and len(dup_all) == 1
      and dup_all[0].get("id") == acc_all[0].get("id"),
      (acc_all, dup_all))
check("并发后 done/ 只多 1 个 md",
      len({n for n in (set(os.listdir(cfg.done_dir)) - done_before_conc)
           if n.endswith(".md")}) == 1,
      sorted(set(os.listdir(cfg.done_dir)) - done_before_conc))
check("并发后 uploads/ 只多 1 个原文件",
      len(set(os.listdir(cfg.uploads_dir)) - uploads_before_conc) == 1,
      sorted(set(os.listdir(cfg.uploads_dir)) - uploads_before_conc))

# ================================================================ 11. 孤儿清理 + 保留策略基础设施
section("11. cleanup_orphan_uploads / maintain.run_all")

def _old(path, days=2):
    ts = time.time() - days * 86400
    os.utime(path, (ts, ts))


old_orphan = os.path.join(cfg.uploads_dir, "orphan-old.md")
new_orphan = os.path.join(cfg.uploads_dir, "orphan-new.md")
keep_id = "20260102-000000-keep1"
keep_upload = store.upload_path(cfg.uploads_dir, keep_id, "md")
keep_done = store.md_path(cfg.done_dir, keep_id)
dot_tmp = os.path.join(cfg.uploads_dir, ".orphan-dot.md.tmp")

store.write_atomic(old_orphan, b"orphan old")
store.write_atomic(new_orphan, b"orphan new")
store.write_atomic(keep_upload, b"keep")
store.write_atomic(keep_done, "# keep\n")
store.write_atomic(dot_tmp, b"tmp")
_old(old_orphan)
_old(dot_tmp)

removed = store.cleanup_orphan_uploads(cfg.uploads_dir, cfg.done_dir)
removed_set = set(removed)
check("孤儿清理：无 md + mtime>1天 → 删除", not os.path.exists(old_orphan), removed)
check("孤儿清理：返回值包含被删路径", old_orphan in removed_set, removed)
check("孤儿清理：无 md + mtime<1天 → 保留", os.path.exists(new_orphan)
      and new_orphan not in removed_set, removed)
check("孤儿清理：有 md → 保留", os.path.exists(keep_upload)
      and os.path.exists(keep_done) and keep_upload not in removed_set, removed)
check("孤儿清理：点开头 .tmp 不误判", os.path.exists(dot_tmp)
      and dot_tmp not in removed_set, removed)

# 清掉本段手工文件，避免影响下面的 run_all 计数
for p in (new_orphan, keep_upload, keep_done, dot_tmp):
    try:
        os.remove(p)
    except OSError:
        pass

dry1 = os.path.join(cfg.uploads_dir, "dry-old-1.md")
dry2 = os.path.join(cfg.uploads_dir, "dry-old-2.md")
keep2_id = "20260102-000000-keep2"
keep2_upload = store.upload_path(cfg.uploads_dir, keep2_id, "md")
keep2_done = store.md_path(cfg.done_dir, keep2_id)
for p in (dry1, dry2, keep2_upload, keep2_done):
    store.write_atomic(p, b"x")
_old(dry1)
_old(dry2)

before_dry = set(os.listdir(cfg.uploads_dir))
_old_tls = maintain.tls_days_left
maintain.tls_days_left = lambda *a, **k: None
try:
    dry_summary = maintain.run_all(cfg, dry_run=True)
    check("maintain dry_run=True：一个原文件都不删",
          set(os.listdir(cfg.uploads_dir)) == before_dry,
          (sorted(before_dry), sorted(os.listdir(cfg.uploads_dir))))
    check("maintain dry_run=True：也报告将删的孤儿",
          {os.path.basename(p) for p in
           (dry_summary.get("upload_orphans_removed") or [])}
          == {"dry-old-1.md", "dry-old-2.md"},
          dry_summary.get("upload_orphans_removed"))

    before_real = set(os.listdir(cfg.uploads_dir))
    real_summary = maintain.run_all(cfg, dry_run=False)
    after_real = set(os.listdir(cfg.uploads_dir))
finally:
    maintain.tls_days_left = _old_tls

returned = real_summary.get("upload_orphans_removed") or []
returned_names = {os.path.basename(p) for p in returned}
check("maintain 实际删除了两个旧孤儿",
      not os.path.exists(dry1) and not os.path.exists(dry2), (dry1, dry2))
check("maintain 保留了有 md 的原文件", os.path.exists(keep2_upload)
      and os.path.exists(keep2_done), (keep2_upload, keep2_done))
check("maintain 返回值与磁盘变化完全一致",
      returned_names == (before_real - after_real), (returned_names,
                                                     before_real - after_real))
check("maintain 返回的路径确实都不存在",
      all(not os.path.exists(p) for p in returned), returned)

# ================================================================ 12. 上传状态标记
section("12. done/<id>.upload 标记与状态")
r = upload([("marker.md", b"# marker\n\nmarker body\n")])
marker_id = (r.json().get("accepted") or [{}])[0].get("id", "")
marker_path = os.path.join(cfg.done_dir, "%s.upload" % marker_id)
check("上传成功写零字节 .upload 标记",
      bool(marker_id) and os.path.exists(marker_path)
      and os.path.getsize(marker_path) == 0, marker_id)
check("state_of_done 返回 uploaded 集合",
      marker_id in store.state_of_done(cfg.done_dir)[2],
      store.state_of_done(cfg.done_dir)[2])

r = client.delete("/api/items/%s" % marker_id)
check("删除后 done 标记移走",
      not os.path.exists(marker_path), marker_id)
check("删除后 trash 有标记",
      os.path.exists(os.path.join(cfg.trash_dir, "%s.upload" % marker_id)),
      os.listdir(cfg.trash_dir))
r = client.post("/api/trash/%s/restore" % marker_id)
check("恢复后标记回来", r.status_code == 200 and os.path.exists(marker_path),
      r.text[:200])

# 上传件和链接一样可以被同步脚本标记 pulled
r = client.post("/api/items/%s/pulled" % marker_id)
check("上传件 pulled 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items?state=pulled&limit=500")
item = next((x for x in (r.json().get("items") or [])
             if x.get("id") == marker_id), {})
check("上传件进入 pulled 状态", item.get("state") == "pulled", item)
check("上传件写了 .pulled 标记",
      os.path.exists(os.path.join(cfg.done_dir, "%s.pulled" % marker_id)),
      marker_id)
check("上传件不再出现在 done 筛选",
      all(x.get("id") != marker_id
          for x in (client.get("/api/items?state=done&limit=500")
                    .json().get("items") or [])), marker_id)

# 原文件消失后，标记仍让条目保持 pulled；/file 返回 404
raw = uploads_of(marker_id)
if raw:
    os.remove(raw)
r = client.get("/api/items?state=pulled&limit=500")
item = next((x for x in (r.json().get("items") or [])
             if x.get("id") == marker_id), {})
check("删掉 raw 后 state 仍 pulled", item.get("state") == "pulled", item)
r = client.get("/api/items/%s/file" % marker_id)
check("标记存在但 raw 缺失 → /file 404", r.status_code == 404, r.status_code)

# 清理：再删一次并彻底删除，确认 trash 标记/raw 都不留
client.delete("/api/items/%s" % marker_id)
client.delete("/api/trash/%s" % marker_id)
check("彻底删除后 done/trash 标记都不留",
      not os.path.exists(marker_path)
      and not os.path.exists(os.path.join(cfg.trash_dir, "%s.upload" % marker_id)),
      marker_id)

# ================================================================ 汇总
print("\n" + "=" * 64)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("UPLOAD: %d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    print("\n失败明细：")
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:240]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

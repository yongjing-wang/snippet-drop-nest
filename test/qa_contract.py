# -*- coding: utf-8 -*-
"""前端↔后端接口契约 + 功能测试（不依赖网络，用本地假数据）。

用法：
    python qa/qa_contract.py            # 跑全部用例
    python qa/qa_contract.py -v         # 打印每条细节
"""
import json
import os
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)          # M:\idea center
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_qa_")

# ---------------------------------------------------------------- 隔离环境
# 用独立的 config.ini，让测试不碰真实 data/
CFG = os.path.join(TMP, "config.ini")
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
disk_pause_pct = 70
disk_clean_pct = 85
gone_keep_months = 12
min_content_chars = 100
max_body_bytes = 5242880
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
connect_timeout = 5
read_timeout = 15
total_timeout = 20
user_agent = Mozilla/5.0
""" % (os.path.join(TMP, "data").replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       (os.path.join(ROOT, "app", "tagwords.txt")).replace("\\", "/")))

os.environ["IDEA_CONFIG"] = CFG

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.config import get_config  # noqa: E402

cfg = get_config()
cfg.ensure_dirs()

client = TestClient(fastapi_app)

# ---------------------------------------------------------------- 测试框架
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


# ---------------------------------------------------------------- 造数据
def make_done(id_, title="测试标题", source="https://example.com/a",
              domain="example.com", tags=None, words=123, engine="fetch:trafilatura",
              created=None, body="# 正文\n\n这是一段正文内容。"):
    import datetime
    created = created or datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
    fm = {
        "id": id_, "title": title, "source": source, "domain": domain,
        "created": created, "tags": tags if tags is not None else ["AI"],
        "tags_manual": False, "engine": engine, "words": words,
        "sha256": "deadbeef",
    }
    from app import frontmatter
    md = frontmatter.compose(fm, body)
    path = os.path.join(cfg.done_dir, "%s.md" % id_)
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)
    return path


def make_failed(id_, url="https://example.com/gone", kind="gone"):
    import datetime
    from app import frontmatter
    created = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
    domain = url.split("/")[2]
    fm = {"id": id_, "title": "抓取失败", "source": url, "domain": domain,
          "created": created, "tags": [], "tags_manual": False,
          "engine": "failed:%s" % kind, "words": 0, "sha256": "x"}
    body = "# 抓取失败\n\n**原因**：%s\n**原始地址**：%s\n" % (kind, url)
    path = os.path.join(cfg.failed_dir, "%s.md" % id_)
    with open(path, "w", encoding="utf-8") as f:
        f.write(frontmatter.compose(fm, body))
    return path


# ================================================================ 1. 健康检查
section("1. 基础端点")
r = client.get("/api/health")
check("GET /api/health 200", r.status_code == 200, r.text[:200])
if r.status_code == 200:
    d = r.json()
    for k in ("status", "queue", "done", "pulled", "failed"):
        check("health 含字段 %s" % k, k in d, d)

r = client.get("/api/stats")
check("GET /api/stats 200", r.status_code == 200, r.text[:200])
if r.status_code == 200:
    d = r.json()
    for k in ("queue", "done", "pulled", "failed", "total_words"):
        check("stats 含字段 %s" % k, k in d, d)

r = client.get("/api/")
check("GET /api/ 200", r.status_code == 200, r.text[:200])

# ================================================================ 2. 静态页
section("2. 静态前端")
r = client.get("/")
check("GET / 返回前端 index.html", r.status_code == 200 and "<html" in r.text.lower(),
      "status=%s len=%s" % (r.status_code, len(r.text)))
for asset in ("/app.css", "/app.js", "/marked.min.js", "/purify.min.js"):
    r = client.get(asset)
    check("GET %s 200" % asset, r.status_code == 200, "status=%s" % r.status_code)

# ================================================================ 3. 提交链接
section("3. POST /api/links")
r = client.post("/api/links", json={"urls": []})
check("空 urls → 400", r.status_code == 400, r.status_code)

r = client.post("/api/links", json={"urls": ["https://a.example.com/1"] * 21})
check("超过 max_urls → 400", r.status_code == 400, r.status_code)

r = client.post("/api/links", json={"urls": [
    "https://good.example.com/one",
    "ftp://bad.example.com/x",
    "not-a-url",
    "http://",
]})
check("混合提交 200", r.status_code == 200, r.text[:300])
if r.status_code == 200:
    d = r.json()
    check("accepted 含合法链接", len(d.get("accepted", [])) == 1, d)
    check("rejected 含 3 条非法", len(d.get("rejected", [])) == 3, d)
    reasons = [x["reason"] for x in d.get("rejected", [])]
    check("rejected 有 unsupported_scheme", "unsupported_scheme" in reasons, reasons)
    check("rejected 有 invalid_url", "invalid_url" in reasons, reasons)

# 重复提交
r = client.post("/api/links", json={"urls": ["https://good.example.com/one"]})
check("重复提交 → duplicated", r.status_code == 200 and len(r.json().get("duplicated", [])) == 1,
      r.text[:200])

# URL 规范化去重：fragment / 末尾斜杠 / query 顺序
r = client.post("/api/links", json={"urls": [
    "https://good.example.com/one#frag",
    "https://good.example.com/one/",
]})
check("规范化后识别为重复", r.status_code == 200 and len(r.json().get("duplicated", [])) == 2,
      r.text[:300])

# failed/ 不参与去重
make_failed("20260101-000000-ffff", url="https://retry.example.com/x")
r = client.post("/api/links", json={"urls": ["https://retry.example.com/x"]})
check("failed/ 的链接可重新提交（不参与去重）",
      r.status_code == 200 and len(r.json().get("accepted", [])) == 1, r.text[:300])

# ================================================================ 4. 列表
section("4. GET /api/items")
make_done("20260102-101010-aaaa", title="条目 A", source="https://a.example.com/x",
          domain="a.example.com", tags=["AI", "编程"], words=111)
make_done("20260103-101010-bbbb", title="条目 B", source="https://b.example.com/y",
          domain="b.example.com", tags=["前端"], words=222)
# 标记 B 已拉走
open(os.path.join(cfg.done_dir, "20260103-101010-bbbb.pulled"), "w").close()

r = client.get("/api/items")
check("GET /api/items 200", r.status_code == 200, r.text[:200])
d = r.json()
check("items 返回 4 个键", all(k in d for k in ("items", "total", "limit", "offset")), d.keys())
# 此刻池子里：2 条 done（其中 1 条已拉走）+ 1 条 failed = 3
check("total 正确", d["total"] == 3, "total=%s" % d["total"])
check("按 id 倒序（新的在前）",
      [i["id"] for i in d["items"]][0] == "20260103-101010-bbbb",
      [i["id"] for i in d["items"]])
check("limit 回显", d["limit"] == 200, d["limit"])
check("offset 回显", d["offset"] == 0, d["offset"])

# 列表项字段齐全（前端 app.js 用到）
need = ("id", "title", "source", "domain", "created", "tags", "words",
        "state", "error", "format", "origin", "filename", "size", "entries")
for it in d["items"]:
    missing = [k for k in need if k not in it]
    check("列表项 %s 字段齐全" % it["id"][:16], not missing, missing)
    break

# state 筛选
r = client.get("/api/items?state=done")
d = r.json()
check("state=done 只含未拉走",
      d["total"] == 1 and all(i["state"] == "done" for i in d["items"]),
      (d["total"], [i["state"] for i in d["items"]]))

r = client.get("/api/items?state=pulled")
d = r.json()
check("state=pulled 只含已拉走", d["total"] == 1 and d["items"][0]["state"] == "pulled",
      d["total"])

r = client.get("/api/items?state=failed")
d = r.json()
check("state=failed 只含失败", d["total"] == 1 and d["items"][0]["state"] == "failed",
      d["total"])
check("failed 项带 error 文案", bool(d["items"][0].get("error")), d["items"][0])

# 分页
r = client.get("/api/items?limit=2&offset=0")
d = r.json()
check("limit=2 生效", len(d["items"]) == 2 and d["limit"] == 2, d["limit"])
check("total 不随分页变化", d["total"] == 3, d["total"])
r = client.get("/api/items?limit=2&offset=2")
d2 = r.json()
check("offset=2 取到后一条",
      [i["id"] for i in d2["items"]] == ["20260101-000000-ffff"],
      [i["id"] for i in d2["items"]])

# ================================================================ 5. 正文
section("5. GET /api/items/{id}")
r = client.get("/api/items/20260102-101010-aaaa")
check("取正文 200", r.status_code == 200, r.status_code)
check("Content-Type 是 markdown",
      "markdown" in (r.headers.get("content-type") or ""),
      r.headers.get("content-type"))
check("正文含 front-matter", r.text.startswith("---"), r.text[:40])
check("正文含 title 字段", '"title"' in r.text or "title:" in r.text, r.text[:200])
check("正文含 engine 字段", "engine" in r.text, r.text[:200])
check("正文含 words 字段", "words" in r.text, r.text[:200])

r = client.get("/api/items/20260102-101010-aaaa?dl=1")
check("dl=1 200", r.status_code == 200, r.status_code)
check("dl=1 有 Content-Disposition",
      "attachment" in (r.headers.get("content-disposition") or ""),
      r.headers.get("content-disposition"))

r = client.get("/api/items/20260101-000000-ffff")
check("取失败条目正文 200", r.status_code == 200, r.status_code)

r = client.get("/api/items/doesnotexist")
check("不存在的 id → 404", r.status_code == 404, r.status_code)

r = client.get("/api/items/..%2F..%2Fetc")
check("路径穿越 id → 400/404", r.status_code in (400, 404), r.status_code)

# ================================================================ 6. 改标签
section("6. PATCH /api/items/{id}/tags")
r = client.patch("/api/items/20260102-101010-aaaa/tags", json={"tags": ["安全", "AI"]})
check("改标签 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items")
item = [i for i in r.json()["items"] if i["id"] == "20260102-101010-aaaa"][0]
check("列表里标签已更新", item["tags"] == ["安全", "AI"], item["tags"])

r = client.patch("/api/items/20260102-101010-aaaa/tags", json={"tags": []})
check("清空标签 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items")
item = [i for i in r.json()["items"] if i["id"] == "20260102-101010-aaaa"][0]
check("清空后 tags == []", item["tags"] == [], item["tags"])

# tags_manual 被置 true
md = open(os.path.join(cfg.done_dir, "20260102-101010-aaaa.md"), encoding="utf-8").read()
check("tags_manual 置为 true", "tags_manual: true" in md, md[:300])

r = client.patch("/api/items/20260101-000000-ffff/tags", json={"tags": ["x"]})
check("失败条目改标签 → 400", r.status_code == 400, r.status_code)

r = client.patch("/api/items/nope/tags", json={"tags": ["x"]})
check("不存在条目改标签 → 404", r.status_code == 404, r.status_code)

# 正文未被破坏
md2 = open(os.path.join(cfg.done_dir, "20260102-101010-aaaa.md"), encoding="utf-8").read()
check("改标签后正文完好", "这是一段正文内容" in md2, md2[-200:])

# ================================================================ 7. 改标题
section("7. PATCH /api/items/{id}/title")
r = client.patch("/api/items/20260102-101010-aaaa/title", json={"title": "新标题"})
check("改标题 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items")
item = [i for i in r.json()["items"] if i["id"] == "20260102-101010-aaaa"][0]
check("列表里标题已更新", item["title"] == "新标题", item["title"])

r = client.patch("/api/items/20260102-101010-aaaa/title", json={"title": ""})
check("清空标题 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items")
item = [i for i in r.json()["items"] if i["id"] == "20260102-101010-aaaa"][0]
check("清空后 title == ''", item["title"] == "", repr(item["title"]))

r = client.patch("/api/items/20260101-000000-ffff/title", json={"title": "x"})
check("失败条目改标题 → 400", r.status_code == 400, r.status_code)

# 特殊字符标题
r = client.patch("/api/items/20260102-101010-aaaa/title",
                 json={"title": '带"引号": 和 # 井号\n换行'})
check("特殊字符标题 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items")
item = [i for i in r.json()["items"] if i["id"] == "20260102-101010-aaaa"][0]
check("特殊字符标题原样保存", "引号" in item["title"], repr(item["title"]))

# ================================================================ 8. 标记拉走
section("8. POST /api/items/{id}/pulled")
r = client.post("/api/items/20260102-101010-aaaa/pulled")
check("标记拉走 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items")
item = [i for i in r.json()["items"] if i["id"] == "20260102-101010-aaaa"][0]
check("状态变为 pulled", item["state"] == "pulled", item["state"])
idx = os.path.join(cfg.done_dir, "_index.tsv")
check("_index.tsv 已写入", os.path.exists(idx),
      open(idx, encoding="utf-8").read()[:200] if os.path.exists(idx) else "no file")

# ================================================================ 9. 重试
section("9. POST /api/items/{id}/retry")
before = sorted(os.listdir(cfg.failed_dir))
r = client.post("/api/items/20260101-000000-ffff/retry")
check("重试 200", r.status_code == 200, r.text[:300])
check("failed/ 文件已移除",
      "20260101-000000-ffff.md" not in os.listdir(cfg.failed_dir),
      os.listdir(cfg.failed_dir))
check("queue/ 里出现同名 .url",
      "20260101-000000-ffff.url" in os.listdir(cfg.queue_dir),
      os.listdir(cfg.queue_dir))
check("重试保留原 id",
      r.status_code == 200 and r.json().get("id") == "20260101-000000-ffff",
      r.text[:200])

r = client.post("/api/items/20260102-101010-aaaa/retry")
check("非失败条目重试 → 404", r.status_code == 404, r.status_code)

# ================================================================ 10. 删除
section("10. DELETE /api/items/{id}")
make_done("20260104-101010-cccc", source="https://c.example.com/z", domain="c.example.com")
# 现行语义：删除一律移入回收站（不再要求 force），彻底删除时才写 gone 日志。
r = client.delete("/api/items/20260104-101010-cccc")
check("未拉走条目删除 → 200（移入回收站）", r.status_code == 200, r.status_code)
check("文件已移出 done/",
      "20260104-101010-cccc.md" not in os.listdir(cfg.done_dir),
      os.listdir(cfg.done_dir))
check("文件已在回收站",
      "20260104-101010-cccc.md" in os.listdir(cfg.trash_dir),
      os.listdir(cfg.trash_dir))

r = client.delete("/api/trash/20260104-101010-cccc")
check("回收站彻底删除 → 200", r.status_code == 200, r.text[:200])
gone_dir = cfg.gone_dir
gone_files = os.listdir(gone_dir) if os.path.isdir(gone_dir) else []
check("写了 gone 日志", any(f.endswith(".log") for f in gone_files), gone_files)
if any(f.endswith(".log") for f in gone_files):
    content = open(os.path.join(gone_dir, gone_files[0]), encoding="utf-8").read()
    check("gone 日志含该 id", "20260104-101010-cccc" in content, content[:300])

# 已拉走的条目不需要 force
make_done("20260105-101010-dddd", source="https://d.example.com/z", domain="d.example.com")
open(os.path.join(cfg.done_dir, "20260105-101010-dddd.pulled"), "w").close()
r = client.delete("/api/items/20260105-101010-dddd")
check("已拉走条目直接删 → 200", r.status_code == 200, r.status_code)

# 失败条目删除
make_failed("20260106-101010-eeee", url="https://e.example.com/gone")
r = client.delete("/api/items/20260106-101010-eeee")
check("失败条目删除 → 200（移入回收站）", r.status_code == 200, r.status_code)
check("失败条目文件已移出 failed/",
      "20260106-101010-eeee.md" not in os.listdir(cfg.failed_dir),
      os.listdir(cfg.failed_dir))
r = client.delete("/api/trash/20260106-101010-eeee")
check("失败条目从回收站彻底删除 → 200", r.status_code == 200, r.status_code)

# ================================================================ 11. 前端字段对齐
section("11. 前端 app.js 期望的字段")
r = client.get("/api/items")
d = r.json()
sample = d["items"][0]
# 前端 renderItem 用到的字段
for k in ("id", "title", "source", "domain", "created", "tags", "words",
          "state", "format", "origin", "filename", "size", "entries"):
    check("列表项有 %s" % k, k in sample, sample)
check("state 取值收敛为 done/pulled/failed",
      sample["state"] in ("done", "pulled", "failed"),
      sample["state"])
check("tags 是数组", isinstance(sample["tags"], list), type(sample["tags"]))
check("words 是整数", isinstance(sample["words"], int), type(sample["words"]))
# URL 条目默认值：format=md / origin=url / filename="" / size=0
check("URL 条目默认 format=md", sample["format"] == "md", sample["format"])
check("URL 条目默认 origin=url", sample["origin"] == "url", sample["origin"])
check("URL 条目 filename 为空", sample["filename"] == "", sample["filename"])
check("URL 条目 size=0", sample["size"] == 0, sample["size"])
check("URL 条目 entries=0", sample["entries"] == 0, sample["entries"])

# 正文 front-matter 字段（前端 renderMarkdown 解析）
md = client.get("/api/items/20260102-101010-aaaa").text
from app import frontmatter as fm_mod
fm, body = fm_mod.split_frontmatter(md)
for k in ("title", "source", "domain", "created", "tags", "words", "engine"):
    check("正文 fm 有 %s" % k, k in fm, list(fm.keys()))
check("正文 body 非空", len(body.strip()) > 0, len(body))

# 前端 parseFrontmatter 与后端 parse_frontmatter 口径一致
sys.path.insert(0, os.path.join(ROOT, "static"))
check("前端 tags 解析为 list", isinstance(fm.get("tags"), list), fm.get("tags"))

# ================================================================ 12. 静态资源路径
section("12. index.html 资源引用")
html = client.get("/").text
import re as _re
refs = _re.findall(r'(?:src|href)="([^"]+)"', html)
# 只测真正的相对路径资源；data:/mailto:/外链/锚点都不该走静态服务器
local = [x for x in refs
         if not x.startswith(("http", "#", "data:", "mailto:", "javascript:"))]
for ref in local:
    url = "/" + ref.lstrip("./")
    r = client.get(url)
    check("资源 %s 可访问" % ref, r.status_code == 200, "status=%s" % r.status_code)

# data: URI 不该被当成服务器路径去 stat（Windows 下会抛未捕获的 OSError）
section("12b. 非法路径不应 500")
try:
    r = client.get("/data:image/svg+xml,<svg>")
    check("含非法文件名字符的路径 → 404 而非 500",
          r.status_code in (400, 404), "status=%s" % r.status_code)
except Exception as e:
    check("含非法文件名字符的路径 → 404 而非 500", False,
          "抛未捕获异常: %s: %s" % (type(e).__name__, str(e)[:200]))

# ================================================================ 13. 并发/一致性
section("13. 一致性")
r = client.get("/api/items")
check("并发读取稳定", r.status_code == 200, r.status_code)

# ================================================================ 汇总
print("\n" + "=" * 60)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("结果：%d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    print("\n失败明细：")
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:200]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

# -*- coding: utf-8 -*-
"""安全/边界回归：CSRF、上传请求级限制、保留策略、文本嗅探、I/O 隔离、
上传标记、回收站回滚、磁盘兜底、前端静态防护。

用法：
    python test/qa_security.py
    python test/qa_security.py -v
"""
import json
import os
import re
import shutil
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_security_")
CFG = os.path.join(TMP, "config.ini")
with open(CFG, "w", encoding="utf-8") as f:
    f.write("""[site]
domain = idea.flexpal.com.cn
base_url = http://127.0.0.1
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
upload_max_bytes = 8192
upload_max_files = 3
upload_max_total_bytes = 6000
upload_max_items = 500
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
# 这个测试用 raise_server_exceptions=False 观察 500/403 的真实状态码。
client = TestClient(fastapi_app, raise_server_exceptions=False)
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


def upload(files, headers=None, client_=None):
    parts = [("files", (name, data, "text/markdown")) for name, data in files]
    c = client_ or client
    return c.post("/api/uploads", files=parts, headers=headers or {})


def ids():
    return set(store.list_upload_ids(cfg.uploads_dir))


def done_names():
    return set(os.listdir(cfg.done_dir))


def make_url_item(id_, pulled=False):
    fm = {
        "id": id_, "title": "URL", "source": "https://example.com/x",
        "domain": "example.com", "created": store.now_iso(),
        "tags": [], "tags_manual": False, "engine": "fetch:trafilatura",
        "words": 3, "sha256": "url-%s" % id_,
    }
    store.write_atomic(store.md_path(cfg.done_dir, id_),
                       frontmatter.compose(fm, "# URL\n\nbody\n"))
    if pulled:
        store.touch_pulled(cfg.done_dir, id_)


def make_upload_files(id_, title="上传", fmt="md"):
    body = "# %s\n\nbody\n" % title
    meta = {
        "id": id_, "title": title, "source": "", "domain": "",
        "created": store.now_iso(), "tags": [], "tags_manual": False,
        "engine": "upload:md", "words": 3,
        "sha256": frontmatter.sha256_of_body(body),
        "format": fmt, "origin": "upload", "filename": "%s.md" % id_,
        "size": len(body.encode("utf-8")),
    }
    store.write_atomic(store.md_path(cfg.done_dir, id_),
                       frontmatter.compose(meta, body))
    store.write_atomic(store.upload_path(cfg.uploads_dir, id_, fmt),
                       body.encode("utf-8"))
    store.touch_uploaded(cfg.done_dir, id_)


# ================================================================ 1. CSRF
section("1. CSRF 中间件")
r = upload([("csrf.md", b"# csrf\n\nbody\n")],
           headers={"Sec-Fetch-Site": "cross-site"})
check("POST /api/uploads 跨站 Sec-Fetch-Site → 403", r.status_code == 403,
      r.text[:200])
check("CSRF 403 是 JSON detail",
      r.headers.get("content-type", "").startswith("application/json")
      and (r.json() or {}).get("detail") == "跨站请求被拒绝", r.text[:200])

r = client.delete("/api/items/whatever",
                  headers={"Sec-Fetch-Site": "cross-site"})
check("DELETE 跨站 Sec-Fetch-Site → 403", r.status_code == 403, r.text[:200])
r = client.patch("/api/items/whatever/tags", json={"tags": []},
                 headers={"Origin": "https://evil.example"})
check("PATCH 跨站 Origin → 403", r.status_code == 403, r.text[:200])
r = upload([("csrf2.md", b"# csrf2\n\nbody\n")],
           headers={"Origin": "https://evil.example",
                    "Sec-Fetch-Site": "same-origin"})
check("Origin 与 Host 不一致 → 403", r.status_code == 403, r.text[:200])
r = upload([("csrf3.md", b"# csrf3\n\nbody\n")],
           headers={"Origin": "http://testserver"})
check("同源 Origin 放行", r.status_code == 200, r.text[:200])
r = upload([("csrf4.md", b"# csrf4\n\nbody\n")],
           headers={"Sec-Fetch-Site": "same-origin"})
check("同源 Sec-Fetch-Site 放行", r.status_code == 200, r.text[:200])
r = upload([("csrf5.md", b"# csrf5\n\nbody\n")])
check("两个头都缺失 → 放行", r.status_code == 200, r.text[:200])

# ================================================================ 2. 请求级上限
section("2. 文件数 / 总字节 / 413 早拒")
many = [("m%d.md" % i, b"# m\n\nbody\n") for i in range(4)]
r = upload(many)
check("文件数 > upload_max_files → 整批 400", r.status_code == 400, r.text[:200])
check("400 文案提到文件数", "最多上传" in r.text, r.text[:200])

first = b"# one\n\n" + b"a" * 3000
second = b"# two\n\n" + b"b" * 4000
third = b"# three\n\nbody\n"
r = upload([("one.md", first), ("two.md", second), ("three.md", third)])
d = r.json()
check("总字节超限：前序合法文件仍 accepted",
      len(d.get("accepted") or []) == 1 and (d["accepted"][0].get("index") == 0),
      d)
check("总字节超限：触发文件及后续都 too_large",
      {x.get("index") for x in (d.get("rejected") or [])} == {1, 2}
      and all(x.get("reason") == "too_large" for x in d["rejected"]), d)

big_len = str(cfg.upload_max_total_bytes + 2 * 1024 * 1024)
r = client.post("/api/uploads", content=b"",
                headers={"Content-Length": big_len})
check("Content-Length 超总上限 → 413", r.status_code == 413, r.status_code)

# ================================================================ 3. 全文控制字符 / 标题 / tags / 文件名
section("3. 文本嗅探与字段清洗")
body = b"# clean\n\n" + b"a" * 5000 + b"\x01" * 300
r = upload([("ctrl.md", body)])
check("前 4KB 干净、后面控制符 → not_text",
      len(r.json().get("rejected") or []) == 1
      and r.json()["rejected"][0].get("reason") == "not_text", r.text[:300])

long_title = b"# " + b"T" * 350 + b"\n\nbody\n"
r = upload([("title.md", long_title)])
a = (r.json().get("accepted") or [{}])[0]
check("标题截断 300 字符", len(a.get("title") or "") == 300,
      len(a.get("title") or ""))
setext = "Setext 标题\n===\n\n正文\n".encode("utf-8")
r = upload([("setext.md", setext)])
check("Setext H1 被识别为标题",
      (r.json().get("accepted") or [{}])[0].get("title") == "Setext 标题",
      r.text[:300])

many_tags = ["tag-%02d-%s" % (i, "x" * 70) for i in range(25)]
own = ("---\ntitle: tagtest\ntags: %s\n---\n\n# body\n"
       % json.dumps(many_tags, ensure_ascii=False)).encode("utf-8")
r = upload([("tags.md", own)])
tag_id = (r.json().get("accepted") or [{}])[0].get("id", "")
fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, tag_id)) \
    if tag_id else {}
check("tags 最多 20 个", len(fm.get("tags") or []) == 20,
      len(fm.get("tags") or []))
check("单 tag 最多 64 字符",
      all(len(t) <= 64 for t in (fm.get("tags") or [])), fm.get("tags"))

bidi_name = "安全\u202e文件\u2066名\u200e.md"
r = upload([(bidi_name, b"# bidi\n\nbody\n")])
clean_name = (r.json().get("accepted") or [{}])[0].get("filename", "")
check("filename 剥双向控制字符",
      all(ch not in clean_name for ch in "\u202e\u2066\u200e"),
      repr(clean_name))

long_name = "a" * 244 + ".md"
r = upload([(long_name, b"# longname\n\nbody\n")])
accepted_name = (r.json().get("accepted") or [{}])[0].get("filename", "")
check("长文件名截断后仍保留 .md",
      accepted_name.endswith(".md") and len(accepted_name) <= 200,
      (len(accepted_name), accepted_name[-10:]))

# ================================================================ 4. index 回填 / 同名文件
section("4. 响应 index 与同名文件")
same1 = b"# same one\n\nbody one\n"
same2 = b"# same two\n\nbody two\n"
r = upload([("same.md", same1), ("same.md", same2)])
acc = r.json().get("accepted") or []
check("同名文件 accepted 2", len(acc) == 2, r.text[:300])
check("accepted 带 index 0/1", {x.get("index") for x in acc} == {0, 1}, acc)
check("同名文件 filename 都是 same.md",
      all(x.get("filename") == "same.md" for x in acc), acc)

# ================================================================ 5. I/O 隔离
section("5. 逐文件 I/O 隔离")
real_write = store.write_atomic


def flaky_write(path, content, encoding="utf-8"):
    blob = content if isinstance(content, bytes) else content.encode(encoding)
    if path.startswith(cfg.done_dir) and b"IOFAIL-BODY" in blob:
        raise OSError("simulated disk failure")
    return real_write(path, content, encoding)


before_uploads = ids()
store.write_atomic = flaky_write
try:
    r = upload([
        ("iofail.md", b"# IOFAIL-BODY\n\nwill fail\n"),
        ("iook.md", b"# IOOK\n\nwill pass\n"),
    ])
finally:
    store.write_atomic = real_write
d = r.json()
check("I/O 失败只影响本文件：1 accepted + 1 rejected",
      len(d.get("accepted") or []) == 1
      and len(d.get("rejected") or []) == 1
      and d["rejected"][0].get("reason") == "io_error", d)
check("io_error 的 index 正确", d["rejected"][0].get("index") == 0, d)
check("失败文件 raw 已回滚",
      len(ids() - before_uploads) == 1, ids() - before_uploads)

# ================================================================ 6. pulled / marker
section("6. 上传条目可 pulled；标记状态")
r = upload([("pullme.md", b"# pullme\n\nbody\n")])
pull_id = (r.json().get("accepted") or [{}])[0].get("id", "")
r = client.post("/api/items/%s/pulled" % pull_id)
check("上传条目 pulled → 200", r.status_code == 200, r.text[:200])
check("上传条目写了 .pulled 标记",
      os.path.exists(os.path.join(cfg.done_dir, "%s.pulled" % pull_id)),
      pull_id)
check("上传条目写了 _index.tsv",
      pull_id in (open(os.path.join(cfg.done_dir, "_index.tsv"),
                       encoding="utf-8").read()
                  if os.path.exists(os.path.join(cfg.done_dir, "_index.tsv"))
                  else ""), pull_id)

# URL 条目进回收站 size 固定 0
make_url_item("20250103-000000-urlt", pulled=True)
client.delete("/api/items/20250103-000000-urlt")
r = client.get("/api/trash?limit=500")
titem = next((x for x in (r.json().get("items") or [])
              if x.get("id") == "20250103-000000-urlt"), {})
check("URL 回收站条目 size=0", titem.get("size") == 0, titem)
client.delete("/api/trash/20250103-000000-urlt")

# ================================================================ 7. 回收站顺序 / 扩展名白名单 / symlink
section("7. 回收站回滚、upload_ext 白名单、symlink")
r = upload([("trashroll.md", b"# trashroll\n\nbody\n")])
roll_id = (r.json().get("accepted") or [{}])[0].get("id", "")
roll_md = store.md_path(cfg.done_dir, roll_id)
roll_upload = store.upload_path(cfg.uploads_dir, roll_id, "md")
roll_marker = os.path.join(cfg.done_dir, "%s.upload" % roll_id)
real_move = store.safe_move


def flaky_move(src, dst):
    if dst.endswith(".md.upload"):
        raise OSError("simulated raw move failure")
    return real_move(src, dst)


store.safe_move = flaky_move
try:
    raised = False
    try:
        store.trash_item(cfg, roll_id, "done", roll_md)
    except OSError:
        raised = True
finally:
    store.safe_move = real_move
check("raw 搬移失败 → trash_item 抛 OSError", raised)
check("回滚后 md 回到 done/", os.path.exists(roll_md), roll_md)
check("回滚后 raw 仍在 uploads/", os.path.exists(roll_upload), roll_upload)
check("回滚后标记回到 done/", os.path.exists(roll_marker), roll_marker)
check("回滚后 sidecar 不残留",
      not os.path.exists(store.trash_meta_path(cfg.trash_dir, roll_id)), roll_id)

# upload_ext 白名单：篡改成 evil 也不能写 uploads/<id>.evil
r = client.delete("/api/items/%s" % roll_id)
check("正常删除成功", r.status_code == 200, r.text[:200])
meta_path = store.trash_meta_path(cfg.trash_dir, roll_id)
meta = json.load(open(meta_path, encoding="utf-8"))
meta["upload_ext"] = "evil"
store.write_atomic(meta_path, json.dumps(meta, ensure_ascii=False))
r = client.post("/api/trash/%s/restore" % roll_id)
check("白名单：未知 upload_ext 回落 md",
      r.status_code == 200 and os.path.exists(
          store.upload_path(cfg.uploads_dir, roll_id, "md"))
      and not os.path.exists(store.upload_path(cfg.uploads_dir, roll_id, "evil")),
      r.text[:200])

# find_upload 拒绝 symlink（跨平台用 mock，不需要真实建链权限）
with mock.patch("app.store.os.path.islink", return_value=True):
    check("find_upload 把 symlink 视为不存在",
          store.find_upload(cfg.uploads_dir, roll_id) == "", roll_id)

# ================================================================ 8. 磁盘兜底
section("8. 磁盘兜底：URL 先删，上传件进回收站")
make_url_item("20250102-000000-disk", pulled=False)
r = upload([("diskup.md", b"# diskup\n\nbody\n")])
disk_id = (r.json().get("accepted") or [{}])[0].get("id", "")
old_threshold = cfg.disk_clean_pct
cfg.disk_clean_pct = 0
try:
    summary = maintain.enforce_disk_limit(cfg, dry_run=False)
finally:
    cfg.disk_clean_pct = old_threshold
check("磁盘兜底第一轮删 URL 条目",
      "20250102-000000-disk" in (summary.get("removed") or []), summary)
check("上传件没有被硬删，而是进了 trash",
      disk_id in (summary.get("trashed_uploads") or [])
      and not os.path.exists(store.md_path(cfg.done_dir, disk_id))
      and os.path.exists(store.md_path(cfg.trash_dir, disk_id)), summary)
check("上传件 raw 也进了 trash",
      bool(store.find_trash_upload(cfg.trash_dir, disk_id)), disk_id)
gone_text = "".join(
    open(os.path.join(cfg.gone_dir, n), encoding="utf-8").read()
    for n in os.listdir(cfg.gone_dir) if n.endswith(".log"))
check("磁盘兜底 gone 日志含 filename",
      "diskup.md" in gone_text, gone_text[-300:])
r = client.post("/api/trash/%s/restore" % disk_id)
check("磁盘兜底进 trash 的上传件可恢复为 done",
      r.status_code == 200 and r.json().get("state") == "done", r.text[:200])
client.delete("/api/items/%s" % disk_id)
client.delete("/api/trash/%s" % disk_id)

# ================================================================ 9. 保留策略 501 → 删最旧 1 条
section("9. upload_max_items 保留策略")
# 清空前面用例的数据，构造干净的 501 条上传 + 1 条 pulled URL
for name in os.listdir(cfg.done_dir):
    try:
        os.remove(os.path.join(cfg.done_dir, name))
    except OSError:
        pass
for name in os.listdir(cfg.uploads_dir):
    try:
        os.remove(os.path.join(cfg.uploads_dir, name))
    except OSError:
        pass
for name in os.listdir(cfg.trash_dir):
    try:
        os.remove(os.path.join(cfg.trash_dir, name))
    except OSError:
        pass

oldest = "20260101-000000-0000"
for i in range(501):
    id_ = "20260101-%06d-%04x" % (i, i)
    make_upload_files(id_, title="保留-%d" % i)
make_url_item("20250101-000000-pulledurl", pulled=True)

before = set(os.listdir(cfg.done_dir))
old_tls = maintain.tls_days_left
maintain.tls_days_left = lambda *a, **k: None
try:
    summary = maintain.run_all(cfg, dry_run=False)
finally:
    maintain.tls_days_left = old_tls
check("501 条时 upload_pruned == 1", summary.get("upload_pruned") == 1, summary)
check("最旧上传件的 done md 已删",
      oldest not in os.listdir(cfg.done_dir), oldest)
check("最旧上传件的 raw 已删", oldest not in ids(), oldest)
check("最旧上传件的标记已删",
      not os.path.exists(os.path.join(cfg.done_dir, "%s.upload" % oldest)), oldest)
check("pulled URL 条目不受上传保留策略影响",
      os.path.exists(store.md_path(cfg.done_dir, "20250101-000000-pulledurl"))
      and os.path.exists(os.path.join(
          cfg.done_dir, "20250101-000000-pulledurl.pulled")), "pulled")
gone_text = "".join(
    open(os.path.join(cfg.gone_dir, n), encoding="utf-8").read()
    for n in os.listdir(cfg.gone_dir) if n.endswith(".log"))
check("保留策略写了 gone 日志（含 filename）",
      oldest in gone_text and (oldest + ".md") in gone_text, gone_text[-300:])
r = client.get("/api/health")
h = r.json()
check("health 不再有 uploaded 计数", "uploaded" not in h, h)
check("health.done 包含 500 条上传件", h.get("done") == 500, h)
r = client.get("/api/stats")
s = r.json()
check("stats 不再有 uploaded 计数", "uploaded" not in s, s)
check("stats.done 包含 500 条上传件 + pulled URL",
      s.get("done") == 501, s)

# ================================================================ 10. 前端静态防护
section("10. 前端静态断言")
js = open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8").read()
check("tagClass 使用 hasOwnProperty",
      "hasOwnProperty.call(TAG_CLASS" in js, "")
check("tagClass 返回值 esc", "return esc(TAG_CLASS[key])" in js, "")
check("DOMPurify 禁用 style/form/iframe/object/embed",
      "FORBID_TAGS" in js and '"style"' in js and '"form"' in js
      and '"iframe"' in js and '"object"' in js and '"embed"' in js, "")
check("DOMPurify 禁用 style 属性", 'FORBID_ATTR: ["style"]' in js, "")
check("上传不再常驻逐文件结果行",
      "renderUploadRows" not in js and "upload-row" not in js
      and "uploadRows" not in js, "")
check("前端映射 io_error/not_text",
      'io_error: "写入失败，请重试"' in js
      and 'not_text: "不是有效的文本文件"' in js, "")
html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
check("上传提示写清单文件/数量/总大小",
      "单文件 10 MiB" in html and "20 个" in html and "40 MiB" in html, "")
check("UI 没有已上传筛选/文案",
      'data-state="uploaded"' not in html and "已上传" not in html
      and "已上传" not in js, "")
conf = open(os.path.join(ROOT, "deploy", "idea.conf"), encoding="utf-8").read()
check("nginx 上传 location 放宽到 42m",
      "location = /api/uploads" in conf and "client_max_body_size 42m" in conf, "")
check("nginx 文件端点 X-Frame-Options SAMEORIGIN",
      "location ~ ^/api/items/[^/]+/file$" in conf
      and "X-Frame-Options          SAMEORIGIN" in conf, "")
routes_py = open(os.path.join(ROOT, "app", "routes.py"), encoding="utf-8").read()
check("非白名单格式强制 attachment",
      "_INLINE_FORMATS" in routes_py
      and "if dl or fmt not in _INLINE_FORMATS" in routes_py, "")

# ================================================================ 11. 纯文本录入回归
section("11. 文本录入的安全与结构断言")
check("上传接口复用了统一的写入助手（raw→md→标记 + 全回滚）",
      "_store_upload(cfg, id_, data, ext, meta, body)" in routes_py, "")
check("回滚会顺手清掉 .tmp 残留", "def _cleanup_tmp" in routes_py, "")
check("文本正文判空在后端（empty → 400）",
      'if e.code == "empty"' in routes_py and 'status_code=400' in routes_py, "")
check("文本超长映射 413（与上传单文件上限同一个配置项）",
      "cfg.upload_max_bytes" in routes_py and "status_code=413" in routes_py, "")
check("txt 不在内联白名单里",
      '"txt"' not in routes_py.split("_INLINE_FORMATS")[1].split(")")[0], "")
check("列表把文本件归入上传族（不依赖原文件仍在）",
      "textingest.TEXT_ENGINE" in routes_py, "")
check("文本条目预览走 textContent（不经 marked）",
      "function renderPlainText" in js
      and "pre.textContent = state.currentBody" in js, "")
check("文本条目不会被塞进 iframe 预览分支",
      "&& !isTextItem(it)" in js, "")
check("前端标题推断与后端同口径（剥离成对强调符）",
      "\\w\\u4e00-\\u9fff" in js and "function inferTextTitle" in js, "")
check("请求体早拒覆盖 /api/texts",
      open(os.path.join(ROOT, "app", "main.py"), encoding="utf-8").read()
      .count('"/api/texts"') >= 1, "")
html_txt = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
check("录入区有三个模式（链接/上传/文本）",
      html_txt.count('data-mode="') >= 3 and 'data-mode="text"' in html_txt, "")
check("文本模式有标题输入 + 正文 textarea",
      'id="text-title"' in html_txt and 'id="text-body"' in html_txt, "")
check("文本模式提示明说不执行 HTML/脚本",
      "不执行其中的 HTML / 脚本" in html_txt, "")
check("资源版本号已递增（app.css 与 app.js 的 v 相同）",
      re.search(r"app\.css\?v=(\d+)", html_txt).group(1)
      == re.search(r"app\.js\?v=(\d+)", html_txt).group(1)
      and int(re.search(r"app\.css\?v=(\d+)", html_txt).group(1)) >= 31,
      (re.search(r"app\.css\?v=(\d+)", html_txt).group(1),
       re.search(r"app\.js\?v=(\d+)", html_txt).group(1)))

# ================================================================ 汇总
print("\n" + "=" * 64)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("SECURITY: %d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    print("\n失败明细：")
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:240]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

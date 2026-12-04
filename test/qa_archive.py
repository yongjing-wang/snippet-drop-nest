# -*- coding: utf-8 -*-
"""ZIP 上传/解压/预览/回收站/保留策略测试。

用法：
    python test/qa_archive.py
    python test/qa_archive.py -v
"""
import io
import os
import shutil
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_archive_")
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
upload_max_bytes = 2097152
upload_max_files = 20
upload_max_total_bytes = 41943040
upload_max_items = 500
archive_max_files = 3
archive_max_uncompressed_bytes = 1500
archive_max_entry_bytes = 1024
archive_max_path_depth = 3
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


def make_zip(entries):
    """entries: [(name, bytes)]。目录由 name 以 / 结尾自动处理。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
    return buf.getvalue()


def upload_zip(filename, data):
    return client.post("/api/uploads", files=[
        ("files", (filename, data, "application/zip")),
    ])


def accepted(resp):
    return (resp.json().get("accepted") or [{}])[0]


def rejected_reason(resp):
    rej = resp.json().get("rejected") or []
    return rej[0].get("reason") if rej else None


def gbk_zip(name, data):
    """模拟常见中文 zip：文件名是 GBK 字节但没置 UTF-8 标志。

    先用等长 ASCII 文件名生成 zip（flag=0），再把原始字节替换成 GBK。
    """
    raw = name.encode("gb18030")
    placeholder = ("Z" * len(raw)).encode("ascii")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr(placeholder.decode("ascii"), data)
    return buf.getvalue().replace(placeholder, raw)


def encrypt_flags(data):
    """把 zip 的 local/central header 加密位打开（不实际加密内容）。"""
    buf = bytearray(data)
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        pos = 0
        while True:
            i = buf.find(sig, pos)
            if i < 0:
                break
            flags = int.from_bytes(buf[i + off:i + off + 2], "little") | 1
            buf[i + off:i + off + 2] = flags.to_bytes(2, "little")
            pos = i + 4
    return bytes(buf)


# ================================================================ 0. 配置
section("0. 配置默认值")
for key, val in (("archive_max_files", "200"),
                 ("archive_max_uncompressed_bytes", "104857600"),
                 ("archive_max_entry_bytes", "20971520"),
                 ("archive_max_path_depth", "20")):
    check("config.py 默认 %s=%s" % (key, val),
          DEFAULTS["limits"].get(key) == val, DEFAULTS["limits"].get(key))
check("测试用小上限生效",
      cfg.archive_max_files == 3 and cfg.archive_max_entry_bytes == 1024
      and cfg.archive_max_uncompressed_bytes == 1500, cfg.archive_max_files)

# ================================================================ 1. 成功上传
section("1. ZIP 成功上传：md / 非 md / 嵌套 / 中文 / 垃圾条目")
md1 = "# 中文笔记\n\n第一段中文正文。\n".encode("utf-8")
md2 = "# 嵌套说明\n\n第二段正文。\n".encode("utf-8")
png = b"\x89PNG\r\n\x1a\nfake"
zdata = make_zip([
    ("中文笔记.md", md1),
    ("docs/说明.markdown", md2),
    ("assets/pic.png", png),
    ("__MACOSX/._junk.md", b"junk"),
    (".DS_Store", b"junk"),
])
r = upload_zip("资料包.zip", zdata)
check("zip 上传 200", r.status_code == 200, r.text[:300])
a = accepted(r)
zip_id = a.get("id") or ""
check("zip accepted format=zip", a.get("format") == "zip", a)
check("zip size=原始字节", a.get("size") == len(zdata), a.get("size"))
check("zip 原始文件写到 uploads/<id>.zip",
      bool(zip_id) and os.path.exists(store.upload_path(cfg.uploads_dir, zip_id, "zip")),
      zip_id)
check("解压目录 data/archives/<id>/files 存在",
      bool(zip_id) and os.path.isdir(store.archive_files_dir(cfg.archives_dir, zip_id)),
      zip_id)
check("磁盘只用索引文件名（没有中文）",
      sorted(os.listdir(store.archive_files_dir(cfg.archives_dir, zip_id))) ==
      ["0", "1", "2"],
      os.listdir(store.archive_files_dir(cfg.archives_dir, zip_id)))
man = store.read_archive_manifest(cfg.archives_dir, zip_id)
check("manifest 条目数 3（垃圾跳过）", len(man.get("items") or []) == 3, man)
check("manifest 中文名保留",
      sorted(x["name"] for x in man["items"]) ==
      sorted(["中文笔记.md", "docs/说明.markdown", "assets/pic.png"]), man)

fm, body = frontmatter.split_frontmatter(
    open(store.md_path(cfg.done_dir, zip_id), encoding="utf-8").read())
check("front-matter format=zip", fm.get("format") == "zip", fm)
check("front-matter origin=upload", fm.get("origin") == "upload", fm)
check("front-matter entries=3", fm.get("entries") == 3, fm)
check("front-matter engine=upload:zip", fm.get("engine") == "upload:zip", fm)
check("front-matter sha256=zip 字节哈希",
      fm.get("sha256") == __import__("hashlib").sha256(zdata).hexdigest(), fm)
check("顶层索引正文含文件名", "中文笔记.md" in body and "压缩包内容" in body,
      body[:160])

# ================================================================ 2. 列表 / entries
section("2. 列表与 entries 接口")
r = client.get("/api/items?limit=500")
item = next((x for x in (r.json().get("items") or []) if x.get("id") == zip_id), {})
check("列表 zip 条目出现", bool(item), [x.get("id") for x in (r.json().get("items") or [])][:4])
check("列表 format=zip", item.get("format") == "zip", item.get("format"))
check("列表 entries=3", item.get("entries") == 3, item.get("entries"))
check("列表 state=done（待拉取）", item.get("state") == "done", item.get("state"))

r = client.get("/api/items/%s/entries" % zip_id)
d = r.json()
check("entries 接口 200", r.status_code == 200, r.text[:200])
check("entries archive.entries=3", (d.get("archive") or {}).get("entries") == 3, d)
check("entries items 3 条", len(d.get("items") or []) == 3, d)
by_name = {x["name"]: x for x in d.get("items") or []}
check("entries 保留嵌套路径", "docs/说明.markdown" in by_name, list(by_name))
check("entries md/non-md 标记",
      by_name["中文笔记.md"]["is_md"] and not by_name["assets/pic.png"]["is_md"],
      by_name)
check("entries mime 正确",
      by_name["中文笔记.md"]["mime"].startswith("text/markdown")
      and by_name["assets/pic.png"]["mime"] == "image/png", by_name)

# zip 上传件与链接一样参与 pulled
r = client.post("/api/items/%s/pulled" % zip_id)
check("zip 上传件 pulled 200", r.status_code == 200, r.text[:200])
r = client.get("/api/items?state=pulled&limit=500")
item = next((x for x in (r.json().get("items") or []) if x.get("id") == zip_id), {})
check("zip 上传件进入 pulled", item.get("state") == "pulled", item)
check("zip 上传件不在 done 筛选",
      all(x.get("id") != zip_id
          for x in (client.get("/api/items?state=done&limit=500")
                    .json().get("items") or [])), zip_id)

# ================================================================ 3. 条目/整包下载
section("3. md 预览、非 md 415、条目/整包下载")
md_i = by_name["中文笔记.md"]["index"]
png_i = by_name["assets/pic.png"]["index"]
r = client.get("/api/items/%s/file?entry=%d" % (zip_id, md_i))
check("md 条目预览 200", r.status_code == 200, r.status_code)
check("md 条目内容一致", r.content == md1, r.content[:80])
check("md 条目 media type", "markdown" in (r.headers.get("content-type") or ""),
      r.headers.get("content-type"))
r = client.get("/api/items/%s/file?entry=%d" % (zip_id, png_i))
check("非 md 不预览 → 415", r.status_code == 415, r.status_code)
check("415 detail 可下载", "不支持预览" in (r.json() or {}).get("detail", ""),
      r.text[:160])
r = client.get("/api/items/%s/file?entry=%d&dl=1" % (zip_id, png_i))
check("非 md dl=1 200 + attachment",
      r.status_code == 200 and r.content == png
      and "attachment" in (r.headers.get("content-disposition") or ""),
      (r.status_code, r.headers.get("content-disposition")))
r = client.get("/api/items/%s/file?dl=1" % zip_id)
check("整包下载 200 + 原字节",
      r.status_code == 200 and r.content == zdata
      and "attachment" in (r.headers.get("content-disposition") or ""),
      (r.status_code, r.headers.get("content-disposition")))
r = client.get("/api/items/%s" % zip_id)
check("顶层预览含索引", "压缩包内容" in r.text and "中文笔记.md" in r.text,
      r.text[:180])

# ================================================================ 4. 编码
section("4. UTF-8 与 GBK 文件名")
r = upload_zip("gbk名字.zip", gbk_zip("中文目录/说明.md", b"# GBK\n\ncontent\n"))
gbk_id = accepted(r).get("id") if r.status_code == 200 else ""
r = client.get("/api/items/%s/entries" % gbk_id)
names = [x["name"] for x in (r.json().get("items") or [])]
check("GBK 文件名正确恢复", names == ["中文目录/说明.md"], names)

# ================================================================ 5. 安全拒绝
section("5. zip-slip / 加密 / 空包 / 上限")
cases = [
    ("../evil.md", "archive_unsafe_path"),
    ("/abs.md", "archive_unsafe_path"),
    ("C:\\evil.md", "archive_unsafe_path"),
    ("a/b/c/d.md", "archive_unsafe_path"),
]
for name, reason in cases:
    data = make_zip([(name, b"# evil\n")])
    r = upload_zip("bad.zip", data)
    check("危险路径 %r → %s" % (name, reason),
          r.status_code == 200 and rejected_reason(r) == reason, r.text[:200])

r = upload_zip("encrypted.zip", encrypt_flags(make_zip([("a.md", b"x")])))
check("加密 zip → archive_encrypted", rejected_reason(r) == "archive_encrypted",
      r.text[:200])
r = upload_zip("invalid.zip", b"not a zip")
check("非 zip → archive_invalid", rejected_reason(r) == "archive_invalid",
      r.text[:200])
r = upload_zip("empty.zip", make_zip([]))
check("空 zip → archive_empty", rejected_reason(r) == "archive_empty", r.text[:200])

r = upload_zip("many.zip", make_zip([
    ("a.md", b"a"), ("b.md", b"b"), ("c.md", b"c"), ("d.md", b"d")]))
check("条目数超限 → archive_too_many_files",
      rejected_reason(r) == "archive_too_many_files", r.text[:200])
r = upload_zip("bigentry.zip", make_zip([("a.md", b"x" * 1025)]))
check("单条目超限 → archive_too_large",
      rejected_reason(r) == "archive_too_large", r.text[:200])
r = upload_zip("bigtotal.zip", make_zip([
    ("a.md", b"x" * 800), ("b.md", b"y" * 800)]))
check("解压总字节超限 → archive_too_large",
      rejected_reason(r) == "archive_too_large", r.text[:200])

# ================================================================ 6. 整包去重
section("6. 整包 sha256 去重")
r = upload_zip("again.zip", zdata)
dup = r.json().get("duplicated") or []
check("同 zip 字节 → duplicated 同一 id",
      len(dup) == 1 and dup[0].get("id") == zip_id, r.text[:200])

# ================================================================ 7. 回收站闭环
section("7. zip 回收站：删除 → 恢复 → 彻底删除")
check("删除前 raw/archive 存在",
      bool(store.find_upload(cfg.uploads_dir, zip_id))
      and os.path.isdir(store.archive_dir(cfg.archives_dir, zip_id)), zip_id)
r = client.delete("/api/items/%s" % zip_id)
check("zip 移入回收站 200", r.status_code == 200, r.text[:200])
check("zip raw 不在 uploads/", not store.find_upload(cfg.uploads_dir, zip_id), zip_id)
check("zip archives/ 目录已移走",
      not os.path.isdir(store.archive_dir(cfg.archives_dir, zip_id)), zip_id)
check("zip 解压目录在 trash",
      os.path.isdir(store.archive_trash_path(cfg.trash_dir, zip_id)), zip_id)
check("zip raw 在 trash", bool(store.find_trash_upload(cfg.trash_dir, zip_id)), zip_id)
r = client.get("/api/trash?limit=500")
titem = next((x for x in (r.json().get("items") or []) if x.get("id") == zip_id), {})
check("回收站 zip 保留 entries",
      titem.get("format") == "zip" and titem.get("entries") == 3, titem)

r = client.post("/api/trash/%s/restore" % zip_id)
check("恢复 zip 200 且回到 pulled",
      r.status_code == 200 and r.json().get("state") == "pulled",
      r.text[:200])
check("恢复后 archives/ 目录回来",
      os.path.isdir(store.archive_dir(cfg.archives_dir, zip_id)), zip_id)
check("恢复后 entries 可读", client.get("/api/items/%s/entries" % zip_id).status_code
      == 200)
check("恢复后 raw 回来", bool(store.find_upload(cfg.uploads_dir, zip_id)), zip_id)

client.delete("/api/items/%s" % zip_id)
r = client.delete("/api/trash/%s" % zip_id)
check("彻底删除 zip 200", r.status_code == 200, r.text[:200])
check("彻底删除后 raw/archive/trash 都无",
      not store.find_upload(cfg.uploads_dir, zip_id)
      and not os.path.isdir(store.archive_dir(cfg.archives_dir, zip_id))
      and not os.path.isdir(store.archive_trash_path(cfg.trash_dir, zip_id)), zip_id)
gone = "".join(open(os.path.join(cfg.gone_dir, n), encoding="utf-8").read()
               for n in os.listdir(cfg.gone_dir) if n.endswith(".log"))
check("zip gone 日志含 filename", "资料包.zip" in gone, gone[-200:])

# ================================================================ 8. 保留上限 + 孤儿目录
section("8. 上传保留上限清理 zip 与 archives/")
# 清理旧数据，构造两个可排序的 zip 上传
for d in (cfg.done_dir, cfg.uploads_dir, cfg.trash_dir):
    for n in os.listdir(d):
        try:
            p = os.path.join(d, n)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        except OSError:
            pass
for n in os.listdir(cfg.archives_dir):
    shutil.rmtree(os.path.join(cfg.archives_dir, n), ignore_errors=True)

r1 = upload_zip("old.zip", make_zip([("old.md", b"# old\n")]))
old_id = accepted(r1).get("id", "")
time.sleep(1.05)
r2 = upload_zip("new.zip", make_zip([("new.md", b"# new\n")]))
new_id = accepted(r2).get("id", "")
check("保留用例两次上传成功", bool(old_id and new_id) and old_id != new_id,
      (r1.text[:100], r2.text[:100]))
old_limit = cfg.upload_max_items
cfg.upload_max_items = 1
try:
    pruned = maintain.enforce_upload_limit(cfg)
finally:
    cfg.upload_max_items = old_limit
check("保留上限删最旧 zip", pruned == [old_id], pruned)
check("最旧 zip raw/md/archive/标记都删",
      not os.path.exists(store.md_path(cfg.done_dir, old_id))
      and not store.find_upload(cfg.uploads_dir, old_id)
      and not os.path.isdir(store.archive_dir(cfg.archives_dir, old_id))
      and not os.path.exists(os.path.join(cfg.done_dir, "%s.upload" % old_id)),
      old_id)
check("新 zip 不受影响",
      os.path.exists(store.md_path(cfg.done_dir, new_id))
      and os.path.isdir(store.archive_dir(cfg.archives_dir, new_id)), new_id)
gone = "".join(open(os.path.join(cfg.gone_dir, n), encoding="utf-8").read()
               for n in os.listdir(cfg.gone_dir) if n.endswith(".log"))
check("保留上限 gone 含 zip filename", "old.zip" in gone, gone[-200:])

# 孤儿 archive 目录：旧删 / 新留 / 有 md 留
orphan_old = os.path.join(cfg.archives_dir, "orphan-old")
orphan_new = os.path.join(cfg.archives_dir, "orphan-new")
keep_orphan = os.path.join(cfg.archives_dir, "keep-orphan")
for p in (orphan_old, orphan_new, keep_orphan):
    os.makedirs(os.path.join(p, "files"), exist_ok=True)
old_ts = time.time() - 2 * 86400
os.utime(orphan_old, (old_ts, old_ts))
# keep-orphan 有 done md，必须保留
store.write_atomic(store.md_path(cfg.done_dir, "keep-orphan"), "# keep\n")
removed = store.cleanup_orphan_archives(cfg.archives_dir, cfg.done_dir)
check("孤儿 archive 旧目录删除", not os.path.isdir(orphan_old), removed)
check("孤儿 archive 新目录保留", os.path.isdir(orphan_new), removed)
check("有 md 的 archive 保留", os.path.isdir(keep_orphan), removed)

# ================================================================ 汇总
print("\n" + "=" * 64)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("ARCHIVE: %d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    print("\n失败明细：")
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:240]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

# -*- coding: utf-8 -*-
"""worker / 目录自愈回归测试。

覆盖用户现网故障：data/ 中途被删后，queue 有任务但 done/ 不存在，
worker 不能再用 WinError 3 失败；queue/failed/retry 路径也必须自愈。
"""
import os
import shutil
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_worker_")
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
min_content_chars = 10
max_body_bytes = 5242880
upload_max_bytes = 2097152
upload_max_files = 20
upload_max_total_bytes = 41943040
upload_max_items = 500
archive_max_files = 200
archive_max_uncompressed_bytes = 104857600
archive_max_entry_bytes = 20971520
archive_max_path_depth = 20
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
allow_private_hosts = true
user_agent = Mozilla/5.0
""" % (os.path.join(TMP, "data").replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))

os.environ["IDEA_CONFIG"] = CFG
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from fastapi.testclient import TestClient  # noqa: E402
from app import frontmatter, store, worker  # noqa: E402
from app.adapters.base import ExtractResult  # noqa: E402
from app.config import get_config  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402

cfg = get_config()
cfg.ensure_dirs()
client = TestClient(fastapi_app, raise_server_exceptions=False)
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print("%s  %s%s" % ("PASS" if cond else "FAIL", name,
                        ("  | " + str(detail)[:300]) if detail else ""))


def section(title):
    print("\n=== %s ===" % title)


def reset_dirs():
    shutil.rmtree(cfg.data_dir, ignore_errors=True)
    cfg.ensure_dirs()


def fake_ok(url, **kwargs):
    return ExtractResult(
        title="本地测试标题",
        messages=[("user", "这是一段足够长的本地测试正文，用来验证队列移动。")],
        engine="fetch:test",
    )


def run_tick_success():
    w = worker.Worker(cfg, logger=lambda _m: None)
    with mock.patch.object(worker.convert, "extract", fake_ok):
        return w.tick()


# ================================================================ a. done 目录缺失
section("a. data/done 被删后，queue 任务仍能进 done")
reset_dirs()
id_a = "20261204-160000-aa01"
store.write_queue_url(cfg.queue_dir, id_a, "http://local.test/a")
shutil.rmtree(cfg.done_dir, ignore_errors=True)
worked = run_tick_success()
check("worker.tick 处理了任务", worked is True, worked)
check("done 目录自动重建", os.path.isdir(cfg.done_dir), cfg.done_dir)
check("条目进入 done/<id>.md",
      os.path.exists(store.md_path(cfg.done_dir, id_a)), id_a)
check("没有产生 failed/<id>.md",
      not os.path.exists(store.md_path(cfg.failed_dir, id_a)), id_a)
check("done 内容不含 WinError 3",
      "WinError 3" not in open(store.md_path(cfg.done_dir, id_a),
                              encoding="utf-8").read(), "")

# ================================================================ b. queue 目录缺失
section("b. data/queue 被删后，POST /api/links 自动重建")
reset_dirs()
shutil.rmtree(cfg.queue_dir, ignore_errors=True)
r = client.post("/api/links", json={"urls": ["https://local.test/b"]})
check("POST /api/links 不因 queue 缺失失败", r.status_code == 200, r.text[:200])
accepted = (r.json().get("accepted") or [])
check("accepted 有 1 条", len(accepted) == 1, r.text[:200])
if accepted:
    qpath = os.path.join(cfg.queue_dir, "%s.url" % accepted[0]["id"])
    check("queue 目录和 .url 自动重建", os.path.exists(qpath), qpath)

# ================================================================ c. failed 目录缺失
section("c. data/failed 被删后，失败路径自动重建")
reset_dirs()
id_c = "20261204-160001-bb02"
store.write_queue_url(cfg.queue_dir, id_c, "https://local.test/c")


def fake_fail(url, **kwargs):
    raise worker.FetchError("模拟提取失败", kind="fetch_error")


w = worker.Worker(cfg, logger=lambda _m: None)
shutil.rmtree(cfg.failed_dir, ignore_errors=True)
with mock.patch.object(worker.convert, "extract", fake_fail):
    w.tick()
check("failed 目录自动重建", os.path.isdir(cfg.failed_dir), cfg.failed_dir)
check("失败说明写入 failed/<id>.md",
      os.path.exists(store.md_path(cfg.failed_dir, id_c)), id_c)
failed_md = open(store.md_path(cfg.failed_dir, id_c),
                 encoding="utf-8").read() if os.path.exists(
                     store.md_path(cfg.failed_dir, id_c)) else ""
check("失败 detail 不含 WinError 3", "WinError 3" not in failed_md,
      failed_md[:300])
check("失败 detail 是真实提取错误", "模拟提取失败" in failed_md,
      failed_md[:400])

# ================================================================ d. 重试
section("d. failed 重试后能真正进 done")
r = client.post("/api/items/%s/retry" % id_c)
check("retry 200", r.status_code == 200, r.text[:200])
check("failed md 已移除",
      not os.path.exists(store.md_path(cfg.failed_dir, id_c)), id_c)
check("retry 把 .url 放回 queue",
      os.path.exists(os.path.join(cfg.queue_dir, "%s.url" % id_c)), id_c)
worked = run_tick_success()
check("retry 后 worker 处理成功", worked is True, worked)
check("retry 后进入 done",
      os.path.exists(store.md_path(cfg.done_dir, id_c)), id_c)
check("retry 后没有再次失败",
      not os.path.exists(store.md_path(cfg.failed_dir, id_c)), id_c)

# ================================================================ e. data 整体缺失时读接口
section("e. data 整体缺失时列表/health 不 500")
shutil.rmtree(cfg.data_dir, ignore_errors=True)
r = client.get("/api/items")
check("data 缺失时 GET /api/items 200", r.status_code == 200, r.status_code)
r = client.get("/api/health")
check("data 缺失时 GET /api/health 200", r.status_code == 200, r.status_code)
r = client.get("/api/stats")
check("data 缺失时 GET /api/stats 200", r.status_code == 200, r.status_code)

# ================================================================ 汇总
print("\n" + "=" * 64)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("WORKER: %d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:240]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

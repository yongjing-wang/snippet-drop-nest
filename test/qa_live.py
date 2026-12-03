# -*- coding: utf-8 -*-
"""真实 uvicorn 服务 + 真实 HTTP 请求的端到端测试。

比 TestClient 更接近部署形态：真的起进程、真的走 HTTP、真的静态文件。

用法：
    python test/qa_live.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="idea_live_")
DATA = os.path.join(TMP, "data")
LOGS = os.path.join(TMP, "logs")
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
poll_interval = 1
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
""" % (DATA.replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       LOGS.replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print("%s  %s%s" % ("PASS" if cond else "FAIL", name,
                        ("  | " + str(detail)[:300]) if detail else ""))
    return bool(cond)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
BASE = "http://127.0.0.1:%d" % PORT

env = dict(os.environ)
env["IDEA_CONFIG"] = CFG
env["PYTHONIOENCODING"] = "utf-8"

print("启动 uvicorn :%d ..." % PORT)
proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app",
     "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
    cwd=ROOT, env=env,
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
)


def http(method, path, body=None, headers=None, raw=False):
    url = BASE + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = r.read()
            hdrs = {k.lower(): v for k, v in r.headers.items()}
            return r.status, hdrs, (payload if raw else payload.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        payload = e.read()
        hdrs = {k.lower(): v for k, v in e.headers.items()}
        return e.code, hdrs, (payload if raw else payload.decode("utf-8", "replace"))
    except Exception as e:
        return 0, {}, str(e)


# 等服务起来
up = False
for _ in range(80):
    if proc.poll() is not None:
        break
    s, _h, _t = http("GET", "/api/health")
    if s == 200:
        up = True
        break
    time.sleep(0.25)

if not up:
    print("\n服务没起来，输出如下：")
    try:
        proc.stdout.close()
    except Exception:
        pass
    proc.terminate()
    try:
        out = proc.stdout.read()
    except Exception:
        out = ""
    print(out[:3000] if out else "(无输出)")
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(2)

print("服务已就绪\n")

try:
    # ---------------------------------------------------------- 静态前端
    print("=== 静态前端（真实 HTTP）===")
    s, h, t = http("GET", "/", raw=True)
    check("GET / 返回 index.html", s == 200 and b"<html" in t.lower(), "status=%s" % s)
    check("Content-Type 是 html", "text/html" in h.get("content-type", ""),
          h.get("content-type"))
    for asset in ("/app.css", "/app.js", "/marked.min.js", "/purify.min.js"):
        s, h, _t = http("GET", asset, raw=True)
        check("GET %s 200" % asset, s == 200, "status=%s" % s)
    s, _h, _t = http("GET", "/nope.html")
    check("不存在的静态文件 → 404", s == 404, "status=%s" % s)

    # ---------------------------------------------------------- API 基本
    print("\n=== API 基本 ===")
    s, _h, t = http("GET", "/api/health")
    check("GET /api/health 200", s == 200, t[:200])
    s, _h, t = http("GET", "/api/")
    check("GET /api/ 200（路由顺序）", s == 200, "status=%s body=%s" % (s, t[:120]))
    s, _h, t = http("GET", "/api/stats")
    check("GET /api/stats 200", s == 200, t[:200])

    # ---------------------------------------------------------- 提交 + 队列
    print("\n=== 提交链接 → 进队列 ===")
    s, _h, t = http("POST", "/api/links", {"urls": ["https://example.org/article-1"]})
    check("POST /api/links 200", s == 200, t[:200])
    d = json.loads(t)
    check("accepted 1 条", len(d.get("accepted", [])) == 1, d)
    item_id = d["accepted"][0]["id"]
    check("queue/ 里生成 .url",
          os.path.exists(os.path.join(DATA, "queue", "%s.url" % item_id)),
          os.listdir(os.path.join(DATA, "queue")))

    # 队列里的条目应该在列表里吗？—— done/failed 才进列表
    s, _h, t = http("GET", "/api/items")
    check("列表接口可用", s == 200, t[:200])

    # ---------------------------------------------------------- 失败条目
    print("\n=== 失败条目（无效地址）===")
    s, _h, t = http("POST", "/api/links", {"urls": ["https://this-host-does-not-exist-xyz123.invalid/p"]})
    d = json.loads(t)
    check("无效域名被接受进队列（等 worker 处理）",
          len(d.get("accepted", [])) == 1, d)

    # 等 worker 跑完
    print("等待 worker 处理（最多 60 秒）...")
    deadline = time.time() + 60
    failed_id = None
    while time.time() < deadline:
        s, _h, t = http("GET", "/api/items?state=failed")
        try:
            d = json.loads(t)
        except Exception:
            d = {"items": []}
        if d.get("items"):
            failed_id = d["items"][0]["id"]
            break
        time.sleep(1)
    check("worker 把抓不到的链接放进 failed/", failed_id is not None,
          "等待超时，failed 列表为空")

    if failed_id:
        s, _h, t = http("GET", "/api/items?state=failed")
        d = json.loads(t)
        it = d["items"][0]
        check("失败条目有 error 说明", bool(it.get("error")), it)
        check("失败条目 state=failed", it["state"] == "failed", it)
        s, _h, t = http("GET", "/api/items/%s" % failed_id)
        check("失败条目能取到说明正文", s == 200 and "抓取失败" in t, t[:200])

        # 删除（必须在 retry 之前做：retry 会把条目挪进 queue/）
        s, _h, t = http("DELETE", "/api/items/%s?force=1" % failed_id)
        check("失败条目 force 删除 200", s == 200, t[:200])

        # 重新造一条失败条目用于测重试
        s, _h, t = http("POST", "/api/links",
                        {"urls": ["https://another-dead-host-xyz789.invalid/q"]})
        rid = json.loads(t)["accepted"][0]["id"]
        deadline2 = time.time() + 60
        while time.time() < deadline2:
            if os.path.exists(os.path.join(DATA, "failed", "%s.md" % rid)):
                break
            time.sleep(1)
        check("第二条失败条目进入 failed/",
              os.path.exists(os.path.join(DATA, "failed", "%s.md" % rid)),
              os.listdir(os.path.join(DATA, "failed")))

        # 重试
        s, _h, t = http("POST", "/api/items/%s/retry" % rid)
        check("失败条目重试 200", s == 200, t[:200])
        check("重试后从 failed/ 移到 queue/",
              os.path.exists(os.path.join(DATA, "queue", "%s.url" % rid))
              and not os.path.exists(os.path.join(DATA, "failed", "%s.md" % rid)),
              (os.listdir(os.path.join(DATA, "queue")),
               os.listdir(os.path.join(DATA, "failed"))))
        check("重试保留原 id 与原始提交时间",
              s == 200 and json.loads(t).get("id") == rid, t[:200])

    # ---------------------------------------------------------- 前后端字段对齐
    print("\n=== 前后端字段对齐（真实响应）===")
    s, _h, t = http("GET", "/api/items")
    d = json.loads(t)
    check("列表响应是对象", isinstance(d, dict) and "items" in d, list(d) if isinstance(d, dict) else type(d))
    if d["items"]:
        it = d["items"][0]
        for k in ("id", "title", "source", "domain", "created", "tags", "words", "state", "error"):
            check("列表项含 %s" % k, k in it, list(it))
        # 前端 JS 的 parseFrontmatter 能否解析后端写的 front-matter
        s2, _h2, md = http("GET", "/api/items/%s" % it["id"])
        check("正文可取", s2 == 200, s2)
        head = md.split("---")[1] if md.startswith("---") else ""
        fm = {}
        for line in head.split("\n"):
            m = __import__("re").match(r"^([a-zA-Z0-9_]+):\s*(.*)$", line.strip())
            if m:
                fm[m[1]] = m[2]
        for k in ("title", "source", "domain", "created", "tags", "words", "engine"):
            check("front-matter 含 %s" % k, k in fm, list(fm))
        check("tags 是 JSON 数组形式", fm.get("tags", "").startswith("["), fm.get("tags"))
        check("words 是纯数字", fm.get("words", "").isdigit(), fm.get("words"))
        check("created 是 ISO", "T" in fm.get("created", ""), fm.get("created"))

finally:
    print("\n--- 服务日志 ---")
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()
    try:
        out = proc.stdout.read()
    except Exception:
        out = ""
    tail = out[-1500:] if out else ""
    if tail.strip():
        print(tail)
    print("--- 结束 ---")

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

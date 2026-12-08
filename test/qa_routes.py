# -*- coding: utf-8 -*-
"""验证 main.py 的路由顺序与 OSError 兜底（用 UTF-8 文件输出，绕开控制台编码）。"""
import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_rt_")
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
[worker]
poll_interval = 3
[fetch]
allow_private_hosts = true
""" % (os.path.join(TMP, "data").replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))
os.environ["IDEA_CONFIG"] = CFG

from fastapi.testclient import TestClient          # noqa: E402
from app.main import app                            # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), str(detail)[:200]))


client = TestClient(app, raise_server_exceptions=False)

# 1) 静态挂载不能遮蔽 /api/*
r = client.get("/api/")
check("GET /api/ -> 200", r.status_code == 200, r.status_code)
check("GET /api/ 是 JSON", "application/json" in (r.headers.get("content-type") or ""),
      r.headers.get("content-type"))
try:
    body = r.json()
    api = body.get("api", [])
    check("GET /api/ 至少列出 16 个接口", len(api) >= 16, len(api))
    check("API 索引包含 POST /api/uploads",
          "POST /api/uploads" in api, api)
    check("API 索引包含 GET /api/items/<id>/file",
          "GET /api/items/<id>/file" in api, api)
    check("API 索引包含 POST /api/texts",
          "POST /api/texts" in api, api)
except Exception as e:
    check("GET /api/ 是 JSON", False, "%s: %s" % (type(e).__name__, e))

# 2) 核心接口都还在
for path, method in [("/api/items", "GET"), ("/api/health", "GET"),
                      ("/api/stats", "GET")]:
    r = client.request(method, path)
    check("%s %s -> 200" % (method, path), r.status_code == 200, r.status_code)

r = client.post("/api/links", json={"urls": ["https://x.example.com/a"]})
check("POST /api/links -> 200", r.status_code == 200, r.status_code)

# 纯文本录入：空正文 400，正常文本 200 且与上传件同构
r = client.post("/api/texts", json={"text": ""})
check("POST /api/texts 空正文 -> 400", r.status_code == 400, r.status_code)
r = client.post("/api/texts", json={"text": "qa_routes 文本正文\n"})
check("POST /api/texts -> 200", r.status_code == 200, r.status_code)
acc = (r.json().get("accepted") or [])
check("文本录入返回 accepted + id",
      len(acc) == 1 and bool(acc[0].get("id")), r.text[:200])

# 3) 非法路径 → 404 而不是 500
r = client.get("/data:image/svg+xml,<svg>")
check("非法路径 -> 404/400（不是 500）", r.status_code in (400, 404), r.status_code)

r = client.get("/..%2F..%2Fetc%2Fpasswd")
check("路径穿越 -> 404/400", r.status_code in (400, 404), r.status_code)

# 4) 静态页仍然能访问
r = client.get("/")
check("GET / -> 200", r.status_code == 200, r.status_code)
r = client.get("/app.js")
check("GET /app.js -> 200", r.status_code == 200, r.status_code)
r = client.get("/app.css")
check("GET /app.css -> 200", r.status_code == 200, r.status_code)
r = client.get("/marked.min.js")
check("GET /marked.min.js -> 200", r.status_code == 200, r.status_code)
r = client.get("/purify.min.js")
check("GET /purify.min.js -> 200", r.status_code == 200, r.status_code)

# 5) 不存在的静态资源 → 404
r = client.get("/nope.js")
check("不存在的静态文件 -> 404", r.status_code == 404, r.status_code)

# 6) 路由表顺序：所有 /api/* 都在静态 Mount 之前
api_idx, mount_idx = None, None
for i, rt in enumerate(app.routes):
    p = getattr(rt, "path", "")
    if p == "/api/" and api_idx is None:
        api_idx = i
    if getattr(rt, "name", "") == "static" and mount_idx is None:
        mount_idx = i
check("/api/ 排在 static Mount 之前", api_idx is not None and mount_idx is not None
      and api_idx < mount_idx, "api=%s mount=%s" % (api_idx, mount_idx))

passed = len([1 for _, ok, _ in RESULTS if ok])
failed = [(n, d) for n, ok, d in RESULTS if not ok]

lines = ["%s  %s%s" % ("OK  " if ok else "FAIL", n, ("" if ok else "   -> " + d))
         for n, ok, d in RESULTS]
lines.append("")
lines.append("RESULT: %d / %d passed, %d failed" % (passed, len(RESULTS), len(failed)))
io.open("_rt_out.txt", "w", encoding="utf-8").write("\n".join(lines))
print("wrote _rt_out.txt: %d/%d passed" % (passed, len(RESULTS)))
sys.exit(1 if failed else 0)

# -*- coding: utf-8 -*-
"""后端探针：把 BUG-1 / BUG-2 精确定位到根因，并验证修复方案。

1. BUG-1：mount("/") 在 @app.get("/api/") 之前注册 → mount 吞掉所有路径。
   在临时目录里造一个同构 app，验证「把 @app.get 放到 mount 之前」能修好。
2. BUG-2：Starlette lookup_path 只捕 FileNotFoundError/NotADirectoryError，
   Windows 上 os.stat() 遇非法字符抛 OSError(WinError 123) → 500。
   验证 NUL 字节（跨平台）是否同样 500，以及 500 响应体是否泄漏内部信息。
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="idea_be_probe_")
CFG = os.path.join(TMP, "config.ini")
with open(CFG, "w", encoding="utf-8") as f:
    f.write("[paths]\ndata_dir = %s\nstatic_dir = %s\nlog_dir = %s\ntagwords = %s\n"
            "[worker]\npoll_interval = 1\n"
            % (os.path.join(TMP, "data").replace("\\", "/"),
               os.path.join(ROOT, "static").replace("\\", "/"),
               os.path.join(TMP, "logs").replace("\\", "/"),
               os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))

env = dict(os.environ)
env["IDEA_CONFIG"] = CFG
env["PYTHONIOENCODING"] = "utf-8"

s = socket.socket()
s.bind(("127.0.0.1", 0))
PORT = s.getsockname()[1]
s.close()
BASE = "http://127.0.0.1:%d" % PORT

LOG = os.path.join(TMP, "server.log")
logfh = open(LOG, "w", encoding="utf-8", errors="replace")
proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app",
     "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "info"],
    cwd=ROOT, env=env, stdout=logfh, stderr=subprocess.STDOUT)


def raw_get(raw_path, timeout=8):
    """按原始字节发请求（不能用 quote，否则 NUL 会被编码掉）。"""
    try:
        req = urllib.request.Request(BASE + raw_path)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()[:400].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:400].decode("utf-8", "replace")
    except Exception as e:
        return 0, "%s: %s" % (type(e).__name__, str(e)[:120])


def wait_up():
    for _ in range(80):
        if proc.poll() is not None:
            return False
        if raw_get("/api/health")[0] == 200:
            return True
        time.sleep(0.25)
    return False


print("服务启动:", "OK" if wait_up() else "FAILED")
print("端口:", PORT)

print("\n" + "=" * 66)
print("【BUG-1】路由注册顺序")
print("=" * 66)
st, body = raw_get("/api/")
print("  GET /api/            -> %s  %s" % (st, body[:120]))
print("  期望: 200 + JSON API 索引")
print("  实际: %s" % ("404（mount('/') 在 @app.get('/api/') 之前注册，吞掉了路径）"
                      if st == 404 else st))
# 对照：其它 /api/* 路由是否正常
for p in ("/api/health", "/api/stats"):
    st, _b = raw_get(p)
    print("  GET %-16s -> %s（include_router 在 mount 之前，所以正常）" % (p, st))

print("\n" + "=" * 66)
print("【BUG-2】静态目录非法路径")
print("=" * 66)
CASES = [
    ("/data:image/svg+xml,<svg>", "index.html 第 9 行 favicon 的 data: URI"),
    ("/a%3Cb%3Ec", "编码后的非法字符 <>"),
    ("/a|b", "管道符 |"),
    ("/a%00b", "NUL 字节（跨平台都会抛异常）"),
    ("/a%22b", "双引号 \""),
    ("/..%5C..%5Capp%5Cconfig.ini", "反斜杠穿越"),
]
for p, note in CASES:
    st, body = raw_get(p)
    leaked = "Traceback" in body or "File \"" in body or "site-packages" in body
    print("  %-32s -> %-4s  %s" % (p[:32], st, note))
    if st == 500:
        print("      响应体前 200 字: %s" % body[:200].replace("\n", " | "))
        print("      泄漏内部信息: %s" % leaked)

print("\n  --- 触发 500 后服务是否还活着 ---")
st2, _ = raw_get("/api/health")
print("  GET /api/health -> %s  （服务本身不挂）" % st2)

proc.terminate()
try:
    proc.wait(timeout=8)
except Exception:
    proc.kill()
logfh.close()

print("\n" + "=" * 66)
print("【服务端回溯】")
print("=" * 66)
log = open(LOG, encoding="utf-8", errors="replace").read()
lines = log.splitlines()
# 找出所有异常块的结尾（错误类型）
errs = [l.strip() for l in lines
        if "Error" in l or "Exception" in l or "Traceback" in l]
seen = set()
for l in errs:
    if l not in seen and "Warning" not in l:
        seen.add(l)
        print("  " + l[:180])

print("\n" + "=" * 66)
print("【BUG-1 修复方案验证】在临时目录造同构 app")
print("=" * 66)
FIXDIR = os.path.join(TMP, "fixapp")
os.makedirs(FIXDIR, exist_ok=True)
with open(os.path.join(FIXDIR, "fix_app.py"), "w", encoding="utf-8") as f:
    f.write('''
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI()


@app.get("/api/")
def api_root():
    """API 索引 —— 放在 mount 之前注册"""
    return JSONResponse({"name": "idea", "api": ["/api/links"]})


@app.get("/api/health")
def health():
    return {"status": "ok"}


# 静态挂载放在最后
app.mount("/", StaticFiles(directory=r"%s", html=True), name="static")
''' % os.path.join(ROOT, "static").replace("\\", "/"))

s2 = socket.socket()
s2.bind(("127.0.0.1", 0))
PORT2 = s2.getsockname()[1]
s2.close()
LOG2 = os.path.join(TMP, "fix.log")
lf2 = open(LOG2, "w", encoding="utf-8", errors="replace")
proc2 = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "fix_app:app",
     "--host", "127.0.0.1", "--port", str(PORT2), "--log-level", "warning"],
    cwd=FIXDIR, env=env, stdout=lf2, stderr=subprocess.STDOUT)

BASE2 = "http://127.0.0.1:%d" % PORT2


def raw_get2(p):
    try:
        req = urllib.request.Request(BASE2 + p)
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, r.read()[:200].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200].decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)[:100]


for _ in range(60):
    if proc2.poll() is not None:
        break
    if raw_get2("/api/health")[0] == 200:
        break
    time.sleep(0.25)

st, body = raw_get2("/api/")
print("  修正后 GET /api/  -> %s  %s" % (st, body[:100]))
print("  结论: %s" % ("✔ 把 @app.get('/api/') 移到 mount 之前即可修复 BUG-1"
                      if st == 200 else "✘ 该方案无效"))
st, _ = raw_get2("/api/health")
print("  修正后 /api/health -> %s（其它路由不受影响）" % st)

proc2.terminate()
try:
    proc2.wait(timeout=6)
except Exception:
    proc2.kill()
lf2.close()

shutil.rmtree(TMP, ignore_errors=True)

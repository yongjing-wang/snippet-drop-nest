# -*- coding: utf-8 -*-
"""验证后端新增的 OSError 处理器行为正确：
   - 路径类 errno（ENOENT/ENOTDIR/EINVAL/ENAMETOOLONG）→ 404
   - 真实磁盘故障（EACCES 等）→ 仍应是 500，不能被伪装成 404
"""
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
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = tempfile.mkdtemp(prefix="idea_oserr_")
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


def get(path):
    try:
        req = urllib.request.Request(BASE + path)
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()[:300].decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300].decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)[:120]


for _ in range(80):
    if proc.poll() is not None:
        break
    if get("/api/health")[0] == 200:
        break
    time.sleep(0.25)

print("服务端口:", PORT)
print("\n=== A. 路径类 errno → 应为 404 ===")
for p, note in [("/data:image/svg+xml,<svg>", "非法字符"),
                ("/a%00b", "NUL 字节"),
                ("/x%2fy", "含反斜杠"),
                ("/nonexistent-xyz.css", "不存在的文件")]:
    st, body = get(p)
    print("  %-28s -> %-4s  %s  %s" % (p[:28], st, note, body[:70].replace("\n", " ")))

print("\n=== B. 真实磁盘故障 → 应保持 500，不能伪装成 404 ===")
# 把 static 目录里的某个文件权限改掉，触发 EACCES（Windows 上用别的方式）
# 这里直接测：静态目录整体不可读时 StaticFiles 抛什么
target = os.path.join(ROOT, "static", "app.css")
# 先记下原始权限
orig = os.stat(target).st_mode
try:
    os.chmod(target, 0o000)
    st, body = get("/app.css")
    print("  权限置 0 后 GET /app.css -> %s  %s" % (st, body[:80].replace("\n", " ")))
    if st == 404:
        print("    ⚠ EACCES 被伪装成 404（真实磁盘故障被掩盖）")
    elif st == 500:
        print("    ✔ EACCES 仍走 500，未被掩盖")
    else:
        print("    ? 返回 %s" % st)
except Exception as e:
    print("  chmod 失败（Windows 上属正常）:", e)
finally:
    try:
        os.chmod(target, orig)
    except Exception:
        pass

print("\n=== C. 服务健壮性 ===")
st, _ = get("/api/health")
print("  GET /api/health -> %s（异常请求后服务仍活着）" % st)
st, body = get("/api/")
print("  GET /api/ -> %s  %s" % (st, body[:60]))

proc.terminate()
try:
    proc.wait(timeout=8)
except Exception:
    proc.kill()
logfh.close()

print("\n=== 服务端异常回溯（应为空或只有 OSError 已被 handler 拦下） ===")
log = open(LOG, encoding="utf-8", errors="replace").read()
tb = [l for l in log.splitlines() if "Traceback" in l]
print("  Traceback 数量:", len(tb))
if tb:
    print("\n".join("  " + l for l in log.splitlines()[-25:]))

shutil.rmtree(TMP, ignore_errors=True)

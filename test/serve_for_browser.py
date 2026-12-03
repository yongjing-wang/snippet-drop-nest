# -*- coding: utf-8 -*-
"""为浏览器端到端测试启动一个隔离的本地服务（独立 data 目录，不碰真实数据）。

用法：
    python test/serve_for_browser.py 8765        # 前台阻塞运行
浏览器访问 http://127.0.0.1:8765/
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
TMP = os.environ.get("IDEA_BROWSERTMP") or os.path.join(ROOT, "test", ".browser_env")
os.makedirs(TMP, exist_ok=True)
STATE = os.path.join(TMP, "port.txt")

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
port = %d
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
min_content_chars = 80
max_body_bytes = 5242880
[worker]
poll_interval = 2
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
user_agent = Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36
allow_private_hosts = true
""" % (PORT,
       os.path.join(TMP, "data").replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))

env = dict(os.environ)
env["IDEA_CONFIG"] = CFG
env["PYTHONIOENCODING"] = "utf-8"

if "--check" in sys.argv:
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % PORT, timeout=3) as r:
            print("ALIVE", r.read().decode("utf-8", "replace")[:200])
        sys.exit(0)
    except Exception as e:
        print("DEAD", type(e).__name__, str(e)[:100])
        sys.exit(1)

print("启动 uvicorn 127.0.0.1:%d  (data=%s)" % (PORT, os.path.join(TMP, "data")))
with open(STATE, "w") as f:
    f.write(str(PORT))

proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app",
     "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "info"],
    cwd=ROOT, env=env)

try:
    for _ in range(120):
        if proc.poll() is not None:
            print("进程退出，code=", proc.returncode)
            break
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % PORT, timeout=2) as r:
                print("READY", r.read().decode("utf-8", "replace")[:200])
                break
        except Exception:
            time.sleep(0.5)
    proc.wait()
except KeyboardInterrupt:
    proc.terminate()

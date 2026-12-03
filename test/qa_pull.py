# -*- coding: utf-8 -*-
"""验证 sync/idea-pull.py 与后端的配合（真起一个本地服务器）。

要点：
  1. 本地算的 sha256 必须和服务器给的**完全一致**（口径统一）
  2. 第 1 趟：先落盘、后报告（pulled）
  3. 跳过下载 ≠ 跳过报告（本地已有同 sha256 → 照样调 pulled）
  4. 第 2 趟：服务器改标签 → 本地被覆盖；不调 pulled
  5. 网络不通 → 不调任何写接口
"""
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "sync"))

import importlib.util  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "idea_pull", os.path.join(ROOT, "sync", "idea-pull.py"))
idea_pull = importlib.util.module_from_spec(spec)
spec.loader.exec_module(idea_pull)

R = []


def check(name, cond, detail=""):
    R.append((name, bool(cond), str(detail)[:300]))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


TMP = tempfile.mkdtemp(prefix="idea_pull_")
PORT = free_port()
BASE = "http://127.0.0.1:%d" % PORT

DATA = os.path.join(TMP, "data")
CFG = os.path.join(TMP, "config.ini")
with open(CFG, "w", encoding="utf-8") as f:
    f.write("""[site]
domain = localhost
base_url = %s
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
worker_poll = 3
[worker]
poll_interval = 3
[fetch]
allow_private_hosts = true
""" % (BASE, PORT,
       DATA.replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))

env = dict(os.environ)
env["IDEA_CONFIG"] = CFG
proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app",
     "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
    cwd=ROOT, env=env,
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    encoding="utf-8", errors="replace")

server_up = False
for _ in range(120):
    if proc.poll() is not None:
        break
    try:
        with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
            if r.status == 200:
                server_up = True
                break
    except Exception:
        time.sleep(0.25)

check("本地服务器启动", server_up)

# ---------------------------------------------------------------- 准备 2 条
if server_up:
    import base64
    hdr = base64.b64encode(b"u:p").decode()
    req = urllib.request.Request(
        BASE + "/api/links",
        data=json.dumps({"urls": [
            "https://docs.python.org/3/library/asyncio.html",
            "https://www.doubao.com/thread/xKWXWAsHtUD6DytV1",
        ]}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Basic " + hdr},
        method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        accepted = json.loads(r.read().decode("utf-8"))["accepted"]
    check("提交 2 条链接", len(accepted) == 2, accepted)

    # 等 worker 抓完
    ids = []
    for _ in range(120):
        time.sleep(1.0)
        with urllib.request.urlopen(BASE + "/api/items?state=done&limit=200", timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
        ids = [it["id"] for it in data.get("items", [])]
        if len(ids) >= 2:
            break
    check("worker 抓到 2 条", len(ids) == 2, ids)

# ---------------------------------------------------------------- 建本地仓库
REPO = os.path.join(TMP, "repo")
SRC = os.path.join(REPO, "ref-data", "idea")
PULL = os.path.join(REPO, "ref-data", "pull")
os.makedirs(SRC, exist_ok=True)
os.makedirs(PULL, exist_ok=True)

PULL_CFG = os.path.join(PULL, "config.ini")
with open(PULL_CFG, "w", encoding="utf-8") as f:
    f.write("[site]\nbase_url = %s\n[auth]\nusername = u\npassword = p\n" % BASE)

# 复制脚本到 pull/（模拟真实安装位置）
shutil.copy(os.path.join(ROOT, "sync", "idea-pull.py"),
            os.path.join(PULL, "idea-pull.py"))


def run_pull(extra=None):
    cmd = [sys.executable, os.path.join(PULL, "idea-pull.py")]
    if extra:
        cmd.extend(extra)
    # 强制子进程用 UTF-8 输出，否则 stdout 是 cp936 字节，测试里解不出来
    child_env = dict(os.environ)
    child_env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(cmd, cwd=PULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, env=child_env)
    return p.returncode, p.stdout.decode("utf-8", "replace")


# ================================================================ 0) dry-run 必须只读
#   （回归：曾经 --dry-run 会下载落盘并调 POST /pulled，把条目消费掉）
if server_up and ids:
    done_dir = os.path.join(DATA, "done")
    ledger_dir = os.path.join(REPO, "ref-data", ".ledger")
    rc, out = run_pull(["--dry-run"])
    check("dry-run 退出码 0", rc == 0, out[-600:])
    check("dry-run 不下载落盘", not [f for f in os.listdir(SRC) if f.endswith(".md")],
          os.listdir(SRC))
    with urllib.request.urlopen(BASE + "/api/items?state=done&limit=200", timeout=10) as r:
        dry_done = json.loads(r.read().decode())["items"]
    check("dry-run 不改服务器状态（仍全 done）", len(dry_done) == len(ids),
          [it["id"] for it in dry_done])
    check("dry-run 不调 /pulled（无 .pulled 标记）",
          not [n for n in os.listdir(done_dir) if n.endswith(".pulled")],
          os.listdir(done_dir))
    check("dry-run 不写清单", not os.path.exists(os.path.join(ledger_dir, "idea.now.tsv")),
          os.path.exists(ledger_dir))
    check("dry-run 不写拉取日志", not [f for f in os.listdir(PULL) if f.endswith(".log")],
          [f for f in os.listdir(PULL) if f.endswith(".log")])


# ================================================================ 1) 第 1 趟
if server_up and ids:
    rc, out = run_pull()
    check("第 1 趟退出码 0", rc == 0, out[-600:])

    files = sorted(os.listdir(SRC))
    check("第 1 趟拉到 2 个 md", len(files) == 2, files)
    check("文件名 = 服务器 id",
          all(f[:-3] in ids for f in files), files)

    # sha256 口径一致：本地算的 == 服务器给的
    with urllib.request.urlopen(BASE + "/api/items?limit=200", timeout=10) as r:
        server_items = {it["id"]: it["sha256"] for it in json.loads(r.read().decode())["items"]}
    mismatch = []
    for f in files:
        md = open(os.path.join(SRC, f), encoding="utf-8").read()
        local_sha = idea_pull.sha_of(md)
        if local_sha != server_items.get(f[:-3]):
            mismatch.append((f[:-3], local_sha, server_items.get(f[:-3])))
    check("本地 sha256 与服务器一致", not mismatch, mismatch)

    # 顺序：服务器现在应该全是 pulled
    with urllib.request.urlopen(BASE + "/api/items?state=pulled&limit=200", timeout=10) as r:
        pulled = json.loads(r.read().decode())["items"]
    check("第 1 趟后服务器标记 pulled", len(pulled) == 2,
          [it["id"] for it in pulled])
    with urllib.request.urlopen(BASE + "/api/items?state=done&limit=200", timeout=10) as r:
        still_done = json.loads(r.read().decode())["items"]
    check("第 1 趟后没有残留 done", not still_done, still_done)

    # ============================================================ 2) 第 2 趟：标签
    target = ids[0]
    req = urllib.request.Request(
        BASE + "/api/items/" + target + "/tags",
        data=json.dumps({"tags": ["同步测试", "AI"]}).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="PATCH")
    with urllib.request.urlopen(req, timeout=10) as r:
        r.read()
    check("服务器改标签成功", r.status == 200, r.status)

    # 记录 _index.tsv 行数（第 2 趟不该加新行）
    idx = os.path.join(DATA, "done", "_index.tsv")
    before = len(open(idx, encoding="utf-8").read().strip().splitlines()) if os.path.exists(idx) else 0

    rc, out = run_pull()
    check("第 2 趟退出码 0", rc == 0, out[-600:])

    md = open(os.path.join(SRC, target + ".md"), encoding="utf-8").read()
    fm, _body = idea_pull.split_frontmatter(md)
    check("本地文件拿到新标签", set(idea_pull.as_tags(fm.get("tags"))) == {"同步测试", "AI"},
          fm.get("tags"))

    after = len(open(idx, encoding="utf-8").read().strip().splitlines()) if os.path.exists(idx) else 0
    check("第 2 趟不新增 _index.tsv 行", after == before, "%d -> %d" % (before, after))

    # ============================================================ 3) 幂等：再跑一次
    rc, out = run_pull()
    check("第 3 次跑退出码 0（幂等）", rc == 0, out[-600:])
    check("文件数不变", len(os.listdir(SRC)) == 2, os.listdir(SRC))
    after2 = len(open(idx, encoding="utf-8").read().strip().splitlines()) if os.path.exists(idx) else 0
    check("第 3 次跑仍不新增 _index.tsv 行", after2 == before, "%d -> %d" % (before, after2))

    # ============================================================ 4) 清单 + 日志
    ledger = os.path.join(REPO, "ref-data", ".ledger", "idea.now.tsv")
    check("生成清单 .ledger/idea.now.tsv", os.path.exists(ledger), ledger)
    if os.path.exists(ledger):
        rows = open(ledger, encoding="utf-8").read().strip().splitlines()
        check("清单两行两列结构正确", len(rows) == 2
              and all(len(r.split("\t")) == 3 for r in rows), rows)
    logs = [f for f in os.listdir(PULL) if f.endswith(".log")]
    check("生成拉取日志", len(logs) >= 1, logs)
    if logs:
        txt = open(os.path.join(PULL, sorted(logs)[-1]), encoding="utf-8").read()
        check("日志含批次号", "批次号:" in txt, txt[:200])
        check("日志含本地现有条数", "本地目录现有:" in txt, txt[:300])

# ================================================================ 5) 网络不通
if server_up:
    # 把 config 指向一个没人监听的端口 → 网络不通
    bad_cfg = os.path.join(TMP, "bad.ini")
    with open(bad_cfg, "w", encoding="utf-8") as f:
        f.write("[site]\nbase_url = http://127.0.0.1:1\n[auth]\nusername = u\npassword = p\n")
    p = subprocess.run(
        [sys.executable, os.path.join(PULL, "idea-pull.py"), "--config", bad_cfg],
        cwd=PULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    out = p.stdout.decode("utf-8", "replace")
    check("网络不通 → 退出码 2", p.returncode == 2, "%s\n%s" % (p.returncode, out[-300:]))
    check("网络不通 → 提示未调用写接口", "未调用任何写接口" in out, out[-300:])

# ---------------------------------------------------------------- 收尾
try:
    proc.terminate()
    proc.communicate(timeout=10)
except Exception:
    proc.kill()

passed = len([1 for _, ok, _ in R if ok])
failed = [(n, d) for n, ok, d in R if not ok]
lines = ["%s  %s%s" % ("OK  " if ok else "FAIL", n, ("" if ok else "   -> " + d))
         for n, ok, d in R]
lines.append("")
lines.append("PULL: %d / %d passed, %d failed" % (passed, len(R), len(failed)))
io.open(os.path.join(ROOT, "test", "_pull_out.txt"), "w",
        encoding="utf-8").write("\n".join(lines))
print("wrote _pull_out.txt: %d/%d" % (passed, len(R)))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)

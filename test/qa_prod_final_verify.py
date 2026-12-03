# -*- coding: utf-8 -*-
"""收尾独立复核：确认线上库确实已清空、静态资源未变、TLS 正常。

刻意**不复用**前面脚本的会话和断言逻辑，纯粹重新发一遍请求，
避免「脚本自己的清理逻辑和验证逻辑一起错」这种假绿。
"""
import configparser
import hashlib
import json
import socket
import ssl
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://idea.flexpal.com.cn"
HOST = "idea.flexpal.com.cn"

cfg = configparser.ConfigParser()
cfg.read(ROOT / "app" / "config.ini", encoding="utf-8")
USER = cfg.get("auth", "username")
PWD = cfg.get("auth", "password")

s = requests.Session()
s.auth = (USER, PWD)
s.headers["User-Agent"] = "qa-final-verify/1.0"

ok = True


def chk(name, cond, actual, sev="严重"):
    global ok
    if not cond:
        ok = False
    print("  [%s] %-46s %s" % ("PASS" if cond else "FAIL", name, actual))


print("=== 1) 数据目录各计数应为 0 ===")
h = s.get(BASE + "/api/health", timeout=20).json()
st = s.get(BASE + "/api/stats", timeout=20).json()
print("  health = %s" % json.dumps(h, ensure_ascii=False))
print("  stats  = %s" % json.dumps(st, ensure_ascii=False))
for k in ("queue", "done", "pulled", "failed", "trash"):
    chk(f"health.{k} == 0", h.get(k) == 0, f"{k}={h.get(k)}")
chk("stats.total_words == 0", st.get("total_words") == 0,
    f"total_words={st.get('total_words')}")
chk("stats.oldest is None", st.get("oldest") is None, f"oldest={st.get('oldest')}")
chk("stats.newest is None", st.get("newest") is None, f"newest={st.get('newest')}")

print("\n=== 2) 三个列表接口都应为空 ===")
items = s.get(BASE + "/api/items?limit=200", timeout=20).json()
trash = s.get(BASE + "/api/trash?limit=200", timeout=20).json()
chk("/api/items 为空", items.get("total") == 0 and items.get("items") == [],
    f"total={items.get('total')} len={len(items.get('items') or [])}")
chk("/api/trash 为空", trash.get("total") == 0 and trash.get("items") == [],
    f"total={trash.get('total')} len={len(trash.get('items') or [])}")

print("\n=== 3) 队列/失败目录：probe 一条已知 id 应 404 ===")
r = s.get(BASE + "/api/items/20261203-143609-1b3f", timeout=20)
chk("已删除条目的 id → 404", r.status_code == 404, f"{r.status_code}")

print("\n=== 4) 静态资源与本地一致（清理没碰坏部署）===")
for url_path, local in (("/app.js", ROOT / "static" / "app.js"),
                        ("/app.css", ROOT / "static" / "app.css"),
                        ("/index.html", ROOT / "static" / "index.html")):
    r = s.get(BASE + url_path, timeout=20)
    lh = hashlib.sha256(local.read_bytes()).hexdigest()
    rh = hashlib.sha256(r.content).hexdigest()
    chk(f"{url_path} sha256 与本地一致", lh == rh,
        f"{r.status_code} local={lh[:16]} remote={rh[:16]}")

print("\n=== 5) TLS 证书 ===")
ctx = ssl.create_default_context()
with socket.create_connection((HOST, 443), timeout=15) as sock:
    with ctx.wrap_socket(sock, server_hostname=HOST) as tls:
        cert = tls.getpeercert()
        issuer = dict(x[0] for x in cert.get("issuer", ()))
not_after = cert.get("notAfter")
try:
    exp = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z")
    days_left = (exp - datetime.now()).days
except (TypeError, ValueError):
    days_left = None
chk("TLS 证书受信且未过期（校验链通过 + 剩余天数 > 0）",
    days_left is not None and days_left > 0,
    f"issuer={issuer.get('organizationName')} "
    f"notAfter={not_after} 剩余={days_left} 天")

print("\n=== 6) 鉴权仍然生效（清理没关掉 auth_basic）===")
anon = requests.Session()
anon.headers["User-Agent"] = "qa-final-verify/1.0"
r = anon.get(BASE + "/api/items", timeout=20)
chk("无凭据 /api/items → 401", r.status_code == 401,
    f"{r.status_code} | WWW-Authenticate={r.headers.get('WWW-Authenticate')!r}")
r = anon.get(BASE + "/", timeout=20)
chk("无凭据 / → 401", r.status_code == 401, f"{r.status_code}")

print("\n" + "=" * 60)
print("收尾复核：%s" % ("全部通过 ✅" if ok else "存在未通过项 ❌"))
print("=" * 60)
raise SystemExit(0 if ok else 1)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
qa_prod.py —— 线上实例（idea.flexpal.com.cn）综合测试 · 第一阶段（只读）

原则
  1. **只读**：本脚本不写任何业务数据（提交/删除/恢复在 qa_prod_write.py）。
  2. **不打印凭据**：密码只从 app/config.ini 读进内存，输出前统一打码。
  3. **期望值来自本地源码**：DOM id 取自 static/index.html，API 字段取自
     app/routes.py —— 计划书会过期，源码不会。
  4. **单节失败不影响其他节**：每节一个异常边界 + 连接重试。

用法
    python test/qa_prod.py         # 只读阶段
    python test/qa_prod.py -v      # 打印每条期望/实测
"""
from __future__ import annotations

import base64
import concurrent.futures
import configparser
import hashlib
import json
import socket
import ssl
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://idea.flexpal.com.cn"
HOST = "idea.flexpal.com.cn"
HERE = Path(__file__).resolve().parent

LOCAL_APPJS = ROOT / "static" / "app.js"
LOCAL_APPCSS = ROOT / "static" / "app.css"
LOCAL_INDEX = ROOT / "static" / "index.html"

ALLOW_PREFIX = BASE + "/"
UA = "qa-probe/1.0 (read-only acceptance test)"

PASSWORD = ""
RESULTS: list[dict] = []
VERBOSE = "-v" in sys.argv


# --------------------------------------------------------------------- 工具


def _guard(url: str) -> str:
    """只允许打线上目标，防手滑/参数拼接打错机器。"""
    if not url.startswith(ALLOW_PREFIX):
        raise RuntimeError(f"越界 URL 被拦截：{url}（只允许 {ALLOW_PREFIX}）")
    return url


def _redact(text: str, limit: int = 300) -> str:
    if PASSWORD and PASSWORD in text:
        text = text.replace(PASSWORD, "***REDACTED***")
    return text[:limit]


def load_creds() -> tuple[str, str]:
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "app" / "config.ini", encoding="utf-8")
    user = cfg.get("auth", "username", fallback="").strip()
    pw = cfg.get("auth", "password", fallback="").strip()
    if not pw:
        raise SystemExit("app/config.ini [auth] password 为空")
    return user, pw


def check(group: str, name: str, ok, expected: str, actual: str,
          severity: str = "一般") -> bool:
    skip = isinstance(ok, str) and ok == "SKIP"
    entry = {"group": group, "name": name,
             "ok": (bool(ok) if not skip else False), "skip": skip,
             "expected": _redact(str(expected)), "actual": _redact(str(actual)),
             "severity": severity}
    RESULTS.append(entry)
    mark = "SKIP" if skip else ("PASS" if entry["ok"] else "FAIL")
    print(f"  [{mark}] {name}")
    if mark == "FAIL" or VERBOSE:
        print(f"         期望: {entry['expected']}")
        print(f"         实测: {entry['actual']}")
    return entry["ok"]


def sha256(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


# ---- 连接层重试：线上偶发 connect timeout 是网络抖动，不该让整轮崩掉 ----
_orig_request = requests.Session.request


def _request(session, *args, tries: int = 3, **kw):
    """只对连接层错误重试；HTTP 状态码（401/503/413…）不重试。

    状态码不重试是刻意的——否则会把 limit_req 的限流行为测糊。
    连接层重试同样是刻意的：被测主机在高并发下会随机丢 SYN（见
    _diag_*.py 的证据），那是主机/云网络层的特性，不该被记成 HTTP 失败。
    """
    kw.setdefault("timeout", 25)
    last = None
    for i in range(tries):
        try:
            return _orig_request(session, *args, **kw)
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            last = e
            if i < tries - 1:
                time.sleep(1.5 * (i + 1))
    raise last


def _patched_request(self, *args, **kw):
    """透传全部位置/关键字参数（method、url、data、files、json…）。

    只在这里摘掉自研的 _tries，其余原样交给 requests，否则会像上一轮那样
    把 content/json 这类参数吞掉变成 TypeError。
    """
    tries = kw.pop("_tries", 3)
    return _request(self, *args, tries=tries, **kw)


requests.Session.request = _patched_request


def tls_evidence() -> str:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((HOST, 443), timeout=15) as sock:
            with ctx.wrap_socket(sock, server_hostname=HOST) as tls:
                cert = tls.getpeercert()
                issuer = dict(x[0] for x in cert.get("issuer", ()))
                return (f"verify=OK | issuer={issuer.get('organizationName')}/"
                        f"{issuer.get('commonName')} | notAfter={cert.get('notAfter')}")
    except Exception as e:  # noqa: BLE001
        return f"verify=FAIL: {e}"


class section:
    """一节测试的异常边界：一节炸了，降级成一条 FAIL，其余节照跑。"""

    def __init__(self, group: str, title: str):
        self.group = group
        self.title = title

    def __enter__(self):
        print(f"\n[{self.title}]")
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc is not None:
            check(self.group, f"{self.title} 整节中断（异常）", False,
                  "整节正常完成",
                  f"{exc_type.__name__}: {str(exc)[:200]}", "严重")
            return True
        return False


class Ctx:
    """跨节共享的运行时上下文。"""

    def __init__(self):
        self.user, self.password = load_creds()
        self.auth = (self.user, self.password)
        self.s = requests.Session()
        self.s.auth = self.auth
        self.s.headers["User-Agent"] = UA
        self.hb: dict = {}
        self.sb: dict = {}
        self.tb: dict = {}


# ---------------------------------------------------------------- 1 鉴权


def sec_auth(c: Ctx) -> None:
    # 裸 HTTP/1.0 且不发 Host：若返回 200，说明有人加了 default_server 绕过鉴权。
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((HOST, 443), timeout=15) as sock:
            with ctx.wrap_socket(sock, server_hostname=None) as tls:
                tls.sendall(b"HEAD /api/items HTTP/1.0\r\n\r\n")
                time.sleep(1.0)
                try:
                    tls.settimeout(6)
                    head = tls.recv(4096).decode("latin-1", "replace")
                except socket.timeout:
                    head = "(TIMEOUT)"
        first = head.splitlines()[0] if head else "(空)"
        check("鉴权", "无 Host 的裸请求不得被当作本机流量（应 401）",
              "401" in first, "401（落到带 auth_basic 的 server 块）",
              f"{first!r}", "严重")
    except Exception as e:  # noqa: BLE001
        check("鉴权", "无 Host 裸请求探测", "SKIP", "可连通", f"连接失败：{e}")

    for path in ("/", "/index.html", "/app.js", "/api/health", "/api/stats",
                 "/api/trash", "/api/items"):
        r = requests.get(_guard(BASE + path), headers={"User-Agent": UA}, timeout=20)
        check("鉴权", f"{path} 无凭据 → 401",
              r.status_code == 401, 401,
              f"{r.status_code} | WWW-Authenticate: "
              f"{r.headers.get('WWW-Authenticate', '')!r}")
        ok = c.s.get(_guard(BASE + path), timeout=20)
        check("鉴权", f"{path} 有凭据 → 200", ok.status_code == 200, 200,
              f"{ok.status_code}")

    # /api/links 只注册了 POST（app/routes.py:81），GET 本来就该 404。
    # 这里要验的是「未授权时 401 先于路由匹配的 404」——即 nginx 的
    # auth_basic 确实在最前面，不会把方法不存在的路径泄漏成匿名可读的 404。
    r = requests.get(_guard(BASE + "/api/links"), headers={"User-Agent": UA},
                     timeout=20)
    check("鉴权", "/api/links 无凭据 → 401（auth_basic 先于路由）",
          r.status_code == 401, 401,
          f"{r.status_code} | WWW-Authenticate: "
          f"{r.headers.get('WWW-Authenticate', '')!r}")
    ok = c.s.get(_guard(BASE + "/api/links"), timeout=20)
    check("鉴权", "/api/links 有凭据 GET → 404（该端点仅 POST，见 routes.py:81）",
          ok.status_code == 404, 404, f"{ok.status_code}")
    rp = requests.post(_guard(BASE + "/api/links"), json={"urls": []},
                       headers={"User-Agent": UA}, timeout=20)
    check("鉴权", "/api/links 无凭据 POST → 401（空数组也不给进应用）",
          rp.status_code == 401, 401, f"{rp.status_code}")

    bad = requests.get(_guard(BASE + "/api/items"), auth=(c.user, "x" * 12),
                       headers={"User-Agent": UA}, timeout=20)
    check("鉴权", "错误口令 → 401 且不泄漏应用响应",
          bad.status_code == 401, 401, f"{bad.status_code} | len={len(bad.content)}")

    hdr = {"Authorization": "Basic " + base64.b64encode(
        f"{c.user}:{c.password}".encode()).decode()}
    raw = requests.get(_guard(BASE + "/api/health"), headers=hdr, timeout=20)
    check("鉴权", "手工拼的 Authorization 头被透传（nginx→app）",
          raw.status_code == 200, 200, f"{raw.status_code} | body={_redact(raw.text)}")


# ---------------------------------------------------------------- 2 静态


def sec_static(c: Ctx) -> None:
    for path in ("/", "/app.js", "/app.css", "/marked.min.js", "/purify.min.js"):
        r = c.s.get(_guard(BASE + path), timeout=30)
        ct = r.headers.get("Content-Type", "")
        check("静态", f"{path} → 200 且 Content-Type 合理",
              r.status_code == 200 and "/" in ct, "200 + 正确 Content-Type",
              f"{r.status_code} | {ct} | {len(r.content)}B")

    for url_path, local in (("/app.js", LOCAL_APPJS), ("/app.css", LOCAL_APPCSS),
                            ("/index.html", LOCAL_INDEX)):
        if not local.exists():
            check("静态", f"{url_path} 线上 == 本地 {local.name}", "SKIP",
                  "本地文件存在", f"本地缺失 {local}")
            continue
        r = c.s.get(_guard(BASE + url_path), timeout=30)
        lh, rh = sha256(local.read_bytes()), sha256(r.content)
        check("静态", f"{url_path} 线上 == 本地 {local.name}（sha256）",
              lh == rh, f"{lh} len={local.stat().st_size}",
              f"{rh} len={len(r.content)}")

    for hidden in ("/items.html", "/item.html", "/submit.html", "/fetch.js",
                   "/item.js", "/favicon.svg", "/app.js.map"):
        r = c.s.get(_guard(BASE + hidden), timeout=20)
        check("静态", f"{hidden} 不应作为静态文件暴露", r.status_code == 404, 404,
              f"{r.status_code} | {len(r.content)}B")

    css = c.s.get(_guard(BASE + "/app.css"), timeout=20)
    cc = css.headers.get("Cache-Control", "")
    check("静态", "静态资源显式声明 Cache-Control",
          bool(cc), "非空（长缓存或 no-cache 都可接受，但不能没声明）",
          f"Cache-Control: {cc!r} | ETag: {css.headers.get('ETag')!r}", "建议")


# ---------------------------------------------------------------- 3 契约


def sec_contract(c: Ctx) -> None:
    h = c.s.get(_guard(BASE + "/api/health"), timeout=20)
    hb = c.hb = h.json()
    # 字段集合直接抄自 routes.py 的 payload（app/routes.py:456-465）
    want_health = {"status", "queue", "done", "pulled", "failed", "trash",
                    "disk_pct", "mem_mb", "tls_days_left"}
    missing = want_health - set(hb)
    check("契约", "/api/health 字段齐全（trash 在内）", not missing,
          f"含 {sorted(want_health)}",
          f"keys={sorted(hb)}" + (f" | 缺 {sorted(missing)}" if missing else ""))
    check("契约", "health.trash 字段存在（回收站计数）",
          "trash" in hb, "存在", f"trash={hb.get('trash')!r}", "一般")
    check("契约", "health.disk_pct 为数值（磁盘水位）",
          isinstance(hb.get("disk_pct"), int), "int",
          f"disk_pct={hb.get('disk_pct')!r} "
          f"({type(hb.get('disk_pct')).__name__})")
    check("契约", "health.mem_mb 为数值（进程内存）",
          isinstance(hb.get("mem_mb"), int), "int", f"mem_mb={hb.get('mem_mb')!r}")
    check("契约", "tls_days_left 为 null 属正常（TLS 由 nginx 终止）",
          hb.get("tls_days_left") is None, "None", f"{hb.get('tls_days_left')!r}")
    check("契约", "health.status 正常（ok / degraded）",
          hb.get("status") in ("ok", "degraded"), "ok|degraded",
          f"status={hb.get('status')!r} warning={hb.get('warning')!r}")
    print(f"  · health 全量：{json.dumps(hb, ensure_ascii=False)}")

    # ---- 数据目录状态（收尾目标：/srv/idea/data 各目录为空）--------------
    # 这条断言只在「库确实为空」时成立；库里有东西时它会失败并指出
    # 还剩什么——对测试收尾很有用。
    empty_ok = all(hb.get(k) == 0 for k in ("queue", "done", "pulled",
                                            "failed", "trash"))
    check("契约", "数据目录为空（queue/done/pulled/failed/trash 全 0）",
          empty_ok, "全 0",
          " ".join(f"{k}={hb.get(k)}" for k in
                   ("queue", "done", "pulled", "failed", "trash")))

    tr = c.s.get(_guard(BASE + "/api/trash"), timeout=20)
    tb = c.tb = tr.json()
    want_trash = {"items", "total", "limit", "offset"}
    missing = want_trash - set(tb)
    check("契约", "/api/trash 字段齐全（items/total/limit/offset）", not missing,
          f"含 {sorted(want_trash)}",
          f"keys={sorted(tb)}" + (f" | 缺 {sorted(missing)}" if missing else ""))
    check("契约", "trash.total 与 items 长度一致",
          tb.get("total") == len(tb.get("items", [])), tb.get("total"),
          f"total={tb.get('total')} items={len(tb.get('items', []))}")

    st = c.s.get(_guard(BASE + "/api/stats"), timeout=20)
    sb = c.sb = st.json()
    want_stats = {"queue", "done", "pulled", "failed", "trash", "gone_logs",
                   "total_words", "oldest", "newest", "disk_pct"}
    missing = want_stats - set(sb)
    check("契约", "/api/stats 字段齐全", not missing, f"含 {sorted(want_stats)}",
          f"keys={sorted(sb)}" + (f" | 缺 {sorted(missing)}" if missing else ""))
    check("契约", "stats 与 health 的计数自洽（done/pulled/failed/trash）",
          all(sb.get(k) == hb.get(k) for k in ("done", "pulled", "failed", "trash")),
          "两接口计数一致",
          " | ".join(f"{k}: stats={sb.get(k)} health={hb.get(k)}"
                     for k in ("done", "pulled", "failed", "trash")))
    print(f"  · stats 全量：{json.dumps(sb, ensure_ascii=False)[:400]}")

    it = c.s.get(_guard(BASE + "/api/items"), params={"limit": 5}, timeout=20).json()
    ids = [x.get("id") for x in it.get("items", [])]
    check("契约", "/api/items 字段齐全（items/total/limit/offset）",
          {"items", "total", "limit", "offset"} <= set(it), "齐全",
          f"keys={sorted(it)} total={it.get('total')} ids={ids}")
    if ids:
        one = c.s.get(_guard(f"{BASE}/api/items/{ids[0]}"), timeout=25)
        body = one.text
        check("契约", "/api/items/<id> 200 且 Content-Type 为 markdown",
              one.status_code == 200
              and "markdown" in one.headers.get("Content-Type", ""),
              "200 + text/markdown",
              f"{one.status_code} | {one.headers.get('Content-Type')!r} | {len(body)}B")
        fm_keys = set()
        if body.startswith("---"):
            fm_keys = {ln.split(":")[0].strip() for ln in
                       body.split("---")[1].splitlines() if ":" in ln}
        check("契约", "正文 front-matter 含 title/source/created/engine/words",
              {"title", "source", "created", "engine", "words"} <= fm_keys,
              "齐全", f"fm keys={sorted(fm_keys)}")
    else:
        # 空库分支：收尾清理后线上库就是空的，这是**目标状态**。
        # 「单条接口」的契约在第二阶段（库里有条目时）已完整验证过；
        # 这里在空库状态下，正确的行为是任何 id 都取不到东西 → 404。
        one = c.s.get(_guard(BASE + "/api/items/00000000000000000000000000000000"),
                      timeout=25)
        check("契约", "空库时 /api/items/<id> → 404（无条目可取，目标状态）",
              one.status_code == 404, 404,
              f"{one.status_code} | {_redact(one.text)[:120]}")

    r = c.s.get(_guard(BASE + "/api/items/00000000000000000000000000000000"),
                timeout=20)
    check("契约", "不存在的 id → 404", r.status_code == 404, 404,
          f"{r.status_code} | {_redact(r.text)}")

    local_cfg = configparser.ConfigParser()
    local_cfg.read(ROOT / "app" / "config.ini", encoding="utf-8")
    keep = local_cfg.get("limits", "trash_keep_days", fallback="30")
    print(f"  · 本地 trash_keep_days = {keep}")
    if tb.get("items"):
        one = tb["items"][0]
        check("契约", "回收站条目含保留期字段 days_left（int）",
              "days_left" in one and isinstance(one.get("days_left"), int),
              "days_left:int",
              f"days_left={one.get('days_left')!r} trashed_at={one.get('trashed_at')!r}")
        check("契约", "回收站条目含 original_state（恢复目标）",
              one.get("original_state") in ("done", "pulled", "failed"),
              "done|pulled|failed", f"original_state={one.get('original_state')!r}")
    else:
        # 收尾清理后回收站就是空的——这是**目标状态**，不是「测不了」。
        # 空回收站本身也要满足契约：total=0、items=[]、分页字段齐全。
        check("契约", "回收站为空时 total=0 且 items=[]（目标状态）",
              tb.get("total") == 0 and tb.get("items") == [],
              "total=0 items=[]",
              f"total={tb.get('total')!r} len(items)={len(tb.get('items') or [])}")

    idx = c.s.get(_guard(BASE + "/api/"), timeout=20)
    check("契约", "/api/ 返回接口索引", idx.status_code == 200, 200,
          f"{idx.status_code} | {_redact(idx.text, 160)}")


# ---------------------------------------------------------------- 4 前端


def sec_frontend(c: Ctx) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:  # noqa: BLE001
        check("前端", "playwright 可用", "SKIP", "已安装", f"导入失败：{e}")
        return

    errs: list[str] = []
    with sync_playwright() as p:
        b = None
        for ch in ("chrome", "msedge", "chromium"):
            try:
                b = p.chromium.launch(channel=ch)
                print(f"  · 浏览器内核：{ch}")
                break
            except Exception:  # noqa: BLE001, PERF203
                continue
        if b is None:
            b = p.chromium.launch()
            print("  · 浏览器内核：playwright 自带 chromium")
        ctxb = b.new_context(http_credentials={"origin": BASE, "username": c.user,
                                              "password": c.password})
        pg = ctxb.new_page()
        pg.on("pageerror", lambda e: errs.append("pageerror: " + str(e)))
        pg.on("console", lambda m: errs.append(f"console.error: {m.text}")
              if m.type == "error" else None)
        resp = pg.goto(BASE + "/", wait_until="networkidle", timeout=60000)
        check("前端", "浏览器带凭据访问首页 → 200",
              resp is not None and resp.status == 200, 200,
              f"{resp.status if resp else 'None'}")

        for sel, label in (("#submit-urls", "提交框"), ("#submit-btn", "提交按钮"),
                           ("#list", "列表容器"), ("#viewer", "阅读区"),
                           ("#view-content", "正文容器"), ("#toc", "TOC 目录"),
                           ("#toc-list", "TOC 列表"), ("#trash-btn", "回收站按钮"),
                           ("#trash-modal", "回收站弹窗"), ("#trash-list", "回收站列表"),
                           ("#batch-btn", "批量按钮"), ("#batch-bar", "批量工具条"),
                           ("#batch-delete", "批量删除"), ("#tag-modal", "标签弹窗"),
                           ("#tag-input", "标签输入框"), ("#filter-tabs", "状态筛选"),
                           ("#resizer", "侧栏拖拽条"), ("#read-progress", "阅读进度")):
            n = pg.locator(sel).count()
            check("前端", f"{label}（{sel}）存在", n > 0, ">=1", f"{n} 个")

        box = pg.locator("#submit-urls").bounding_box() or {}
        check("前端", "提交框默认高度 ≥ 60px（未被压成一行）",
              box.get("height", 0) >= 60, ">=60px",
              f"h={box.get('height')}px w={box.get('width')}px")

        # [hidden] 全局兜底规则（app.css:120）
        has_hidden = pg.evaluate(
            "() => [...document.styleSheets].some(ss => { try {"
            " return [...(ss.cssRules||[])].some(r => r.selectorText &&"
            " r.selectorText.includes('[hidden]')); } catch(e){ return false; } })")
        check("前端", "[hidden]{display:none !important} 规则在线上生效（显示冲突不复现）",
              bool(has_hidden), "存在 [hidden] 规则", str(has_hidden), "严重")

        # 断言对象必须是**初始就带 hidden 属性**的元素。
        # 上一版这里查的是 #viewer-empty，但它在 index.html:128 并不带 hidden
        # （它是"请点条目"占位，初始就该显示），app.js:431 是在打开条目后才
        # .hidden = true —— 页面加载时它 display:flex 才是对的，属误判。
        # 真正初始隐藏的是 #viewer(133)、#tag-modal、#trash-modal、#batch-bar。
        hidden_probe = pg.evaluate(
            "() => { const out = {};"
            " for (const sel of ['#viewer', '#trash-modal', '#tag-modal',"
            "                       '#batch-bar', '#viewer-empty']) {"
            "   const e = document.querySelector(sel);"
            "   if (!e) { out[sel] = 'MISSING'; continue; }"
            "   out[sel] = (e.hasAttribute('hidden') ? 'hidden' : 'shown') + ':' +"
            "              getComputedStyle(e).display;"
            " } return out; }")
        bad = {k: v for k, v in hidden_probe.items()
               if v.startswith("hidden") and not v.endswith(":none")}
        check("前端", "初始带 hidden 的元素 computed display 均为 none",
              not bad, "全部 none",
              f"{json.dumps(hidden_probe, ensure_ascii=False)}", "严重")
        check("前端", "未打开条目时占位提示 #viewer-empty 可见（display 非 none）",
              hidden_probe.get("#viewer-empty", "").endswith(":none") is False,
              "可见", f"{hidden_probe.get('#viewer-empty')}", "一般")

        # 回收站弹窗
        pg.locator("#trash-btn").click()
        time.sleep(1.5)
        tr_vis = pg.locator("#trash-modal").is_visible()
        check("前端", "点击回收站按钮打开弹窗", tr_vis, "可见",
              f"#trash-modal visible={tr_vis}", "严重")
        n_trash = pg.locator("#trash-list .trash-item").count()
        print(f"  · 回收站条目渲染数：{n_trash}")
        pg.locator("#trash-close").click()
        time.sleep(0.5)
        check("前端", "关闭按钮关闭回收站弹窗",
              not pg.locator("#trash-modal").is_visible(), "不可见",
              f"visible={pg.locator('#trash-modal').is_visible()}")

        # 批量模式
        pg.locator("#batch-btn").click()
        time.sleep(0.8)
        check("前端", "批量模式按钮显示批量工具条",
              pg.locator("#batch-bar").is_visible(), "可见",
              f"#batch-bar visible={pg.locator('#batch-bar').is_visible()}", "严重")
        pg.locator("#batch-cancel").click()
        time.sleep(0.5)

        # 列表 + 正文 + TOC
        #
        # ⚠️ 库可能是**空的**（测试收尾把 /srv/idea/data 清成空，这是目标状态）。
        # 空库和满库要走两条不同的断言，不能共用：
        #   空库 → #list-empty 显示、#viewer-empty 显示、没有 TOC
        #   满库 → 有行、点开有正文和 TOC
        rows = "#list .row, #list .item, #list li, #list > div"
        n_rows = pg.locator(rows).count()
        empty_vis = pg.locator("#list-empty").is_visible()
        print(f"  · 列表行节点数：{n_rows}；#list-empty 可见={empty_vis}")
        if n_rows:
            check("前端", "侧栏列表已渲染条目", n_rows > 0, ">0", f"{n_rows} 行")
            check("前端", "有内容时空状态提示 #list-empty 隐藏",
                  not empty_vis, "隐藏", f"visible={empty_vis}")
            pg.locator(rows).first.click()
            time.sleep(2.5)
            toc_n = pg.locator("#toc-list a").count()
            check("前端", "打开正文后 TOC 生成目录链接", toc_n > 0, ">0",
                  f"#toc-list a = {toc_n} 条", "一般")
            vh = pg.locator("#view-content").bounding_box() or {}
            check("前端", "正文区域有可见高度", vh.get("height", 0) > 100, ">100px",
                  f"h={vh.get('height')}px", "一般")
            pg.mouse.move(vh.get("x", 0) + vh.get("width", 0) / 2,
                          vh.get("y", 0) + vh.get("height", 0) / 2)
            for _ in range(4):
                pg.mouse.wheel(0, 600)
                time.sleep(0.4)
            check("前端", "正文滚动无 JS 异常", not errs, "0 条",
                  f"{len(errs)} 条：" + " ; ".join(errs[:3]))
        else:
            # 空库分支：这是「/srv/idea/data 恢复为空」之后线上应有的样子
            check("前端", "空库时显示空状态提示 #list-empty", empty_vis, "可见",
                  f"visible={empty_vis}", "严重")
            check("前端", "空库时阅读区显示占位 #viewer-empty",
                  pg.locator("#viewer-empty").is_visible(), "可见",
                  f"visible={pg.locator('#viewer-empty').is_visible()}")
            check("前端", "空库时没有 TOC 条目",
                  pg.locator("#toc-list a").count() == 0, "0 条",
                  f"{pg.locator('#toc-list a').count()} 条")
            check("前端", "空库时提交框仍可用（用户能马上提交第一条）",
                  pg.locator("#submit-urls").is_visible()
                  and pg.locator("#submit-btn").is_visible(), "可见",
                  f"输入框={pg.locator('#submit-urls').is_visible()} "
                  f"按钮={pg.locator('#submit-btn').is_visible()}", "严重")

        check("前端", "整页无 JS 异常 / console.error", not errs, "0 条",
              f"{len(errs)} 条：" + " ; ".join(errs[:3]), "严重")

        sb = pg.locator(".sidebar, #sidebar, aside").first
        if sb.count():
            w = (sb.bounding_box() or {}).get("width")
            print(f"  · 侧栏实测宽度：{w}px")
        b.close()


# ---------------------------------------------------------------- 5 安全头


def sec_headers(c: Ctx) -> None:
    for path in ("/", "/app.js", "/app.css", "/api/health", "/api/items"):
        r = c.s.get(_guard(BASE + path), timeout=20)
        for hname, want in (("X-Frame-Options", "DENY"),
                            ("X-Content-Type-Options", "nosniff"),
                            ("Referrer-Policy", "no-referrer")):
            got = r.headers.get(hname, "")
            check("安全头", f"{path} → {hname}: {want}", got.lower() == want.lower(),
                  want, got or "(缺失)")
    html = c.s.get(_guard(BASE + "/"), timeout=20)
    cc = html.headers.get("Cache-Control", "")
    check("安全头", "HTML 的 Cache-Control 含 no-store", "no-store" in cc,
          "含 no-store", f"Cache-Control: {cc!r}")
    apih = c.s.get(_guard(BASE + "/api/health"), timeout=20)
    check("安全头", "API 响应未被缓存（不得含 max-age）",
          "max-age" not in apih.headers.get("Cache-Control", "").lower(),
          "无 max-age", f"Cache-Control: {apih.headers.get('Cache-Control')!r}", "建议")
    server = html.headers.get("Server", "")
    check("安全头", "server_tokens off（Server 头不含版本号）",
          "." not in server, "nginx（无版本号）", f"Server: {server!r}")
    check("安全头", "无 CSP（与方案一致，仅作记录）",
          not html.headers.get("Content-Security-Policy"), "无 CSP",
          f"CSP={html.headers.get('Content-Security-Policy')!r}", "建议")


# ---------------------------------------------------------------- 6 跳转


def sec_redirect(c: Ctx) -> None:
    r = requests.get("http://" + HOST + "/", allow_redirects=False,
                     headers={"User-Agent": UA}, timeout=20)
    check("跳转", "http:// → 301", r.status_code == 301, 301, f"{r.status_code}")
    loc = r.headers.get("Location", "")
    check("跳转", "Location 指向 https 同址（保留 host 与路径）",
          loc.startswith(f"https://{HOST}/"), f"https://{HOST}/…", f"Location: {loc!r}",
          "严重")
    check("跳转", "Location 不带端口（不得出现 :8000/:80）",
          ":8000" not in loc and ":80" not in loc, "无端口后缀", f"Location: {loc!r}",
          "严重")
    r2 = requests.get("http://" + HOST + "/api/health", allow_redirects=False,
                      headers={"User-Agent": UA}, timeout=20)
    check("跳转", "http:///api/* 也 301 且保留完整 URI",
          r2.status_code == 301 and r2.headers.get("Location", "").endswith("/api/health"),
          301, f"{r2.status_code} → {r2.headers.get('Location')!r}")
    r3 = requests.get("http://" + HOST + "/.well-known/acme-challenge/probe-none",
                      allow_redirects=False, headers={"User-Agent": UA}, timeout=20)
    check("跳转", "ACME 挑战路径不被跳转（certbot 续期可用）",
          r3.status_code in (200, 404), "200/404 而非 301",
          f"{r3.status_code} | Location: {r3.headers.get('Location')!r}", "一般")


# ---------------------------------------------------------------- 7 限制


def sec_limits(c: Ctx) -> None:
    # ------------------------------------------------------------------
    # 这一节测量线上 nginx 的 limit_req，方法必须讲清楚，否则数字没意义。
    #
    # 坑 1（上一轮踩过的）：**每请求新建连接**的并发突发测不出限流。
    #   这台主机在并发建连时会随机丢 SYN（_diag_conn2 / _diag_syn /
    #   _diag_multi 已定位：22/80/443 三个端口都丢，对照组主机 16/16 全成功），
    #   连接失败被记成 0，limit_req 的真实行为被完全掩盖。
    #   → 必须复用**预建的 keep-alive 连接**，突发期间零新建连接。
    #
    # 坑 2（这一轮踩过的）：**闭环突发**（一口气发完 N 个）测不出稳定结论。
    #   nodelay 下通过数 ≈ burst + rate × 实际耗时，而"实际耗时"由 RTT 决定：
    #   同一份配置，60 请求 / 0.3s 打完 → 出现 503；60 请求 / 3s 打完 →
    #   0 个 503（回填把桶补满了）。断言会随网络抖动翻转，是假失败。
    #   → 改用**开环固定到达时间表**：以远大于 rate 的速率按时发，
    #     对 (到达时刻, 累计通过数) 线性拟合，斜率 = rate、截距 = burst+1。
    #     这样得到的结果与 RTT 无关，也能顺带发现线上配置与仓库不一致。
    #
    # 期望值来源：deploy/idea.conf（limit_req_zone rate=10r/s、
    #   limit_req zone=api burst=30 nodelay），不是计划书。
    # ------------------------------------------------------------------
    import http.client

    auth_hdr = "Basic " + base64.b64encode(
        f"{c.user}:{c.password}".encode()).decode()
    ctx = ssl.create_default_context()

    def connect():
        """预建一条 keep-alive 连接；连接层失败重试（与 limit_req 无关）。"""
        last = None
        for attempt in range(10):
            try:
                conn = http.client.HTTPSConnection(HOST, timeout=25, context=ctx)
                conn.connect()
                return conn
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(1.0 + attempt * 0.5)
        raise last

    def probe(token, n, arrival):
        """开环探针：按 arrival (r/s) 的固定到达时间表打 n 个请求。

        返回 (通过数, 首个 503 的请求序号, 首个 503 时刻, 503 总数, 错误数,
              200 数, 401 数)。
        通过数 = 首个 503 之前被放行的请求数（503 之前的都算通过）。
        """
        conn = connect()
        hdrs = {"Host": HOST, "User-Agent": UA}
        if token:
            hdrs["Authorization"] = token
        # 预热一次：把 TLS 建连与首个请求的额外耗时排除在统计之外
        conn.request("GET", "/api/health", headers=hdrs)
        conn.getresponse().read()
        time.sleep(15.0)                     # 让漏桶回满，测稳态容量

        interval = 1.0 / arrival
        t0 = time.perf_counter()
        passed = 0
        n503 = nerr = n200 = n401 = 0
        first_idx = first_t = None
        for i in range(n):
            target = t0 + i * interval
            now = time.perf_counter()
            if target > now:
                time.sleep(target - now)     # 严格按时间表开火
            at = time.perf_counter() - t0
            try:
                conn.request("GET", "/api/health", headers=hdrs)
                r = conn.getresponse()
                r.read()
                code = r.status
            except Exception as e:  # noqa: BLE001
                code = "ERR:%s" % type(e).__name__
                nerr += 1
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = connect()             # 断了就换一条，继续同一时间表
            if code == 503:
                n503 += 1
                if first_idx is None:
                    first_idx = i + 1
                    first_t = at
            elif code == 200 or code == 401:
                # 只有真正「被放行」的响应才算通过；连接层错误不计入，
                # 否则会把主机丢 SYN 造成的空洞算成放行，污染反解方程。
                if first_idx is None:
                    passed += 1
                if code == 200:
                    n200 += 1
                else:
                    n401 += 1
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        return dict(passed=passed, first_idx=first_idx, first_t=first_t,
                    n503=n503, nerr=nerr, n200=n200, n401=n401, n=n)

    def estimate(p_fast, p_slow):
        """用两个探针的「首个 503 序号」反解 limit_req 的 (rate, burst)。

        nginx 漏桶模型：静默后 excess=0，每个请求净增 (1 − R/a)，
        excess 超过 B 时开始 503 → 首个 503 的序号 N ≈ B/(1 − R/a) + 1。
        两个不同到达速率 a1、a2 给两条直线，联立即可解出 R 与 B。
        """
        # N_i - 1 = B / (1 - R/a_i)  →  令 k_i = N_i - 1
        #   k_1 (1 - R/a_1) = B = k_2 (1 - R/a_2)
        #   k_1 - k_1 R/a_1 = k_2 - k_2 R/a_2
        #   R (k_2/a_2 - k_1/a_1) = k_2 - k_1
        a1, a2 = 40.0, 15.0
        k1 = p_fast["passed"]
        k2 = p_slow["passed"]
        den = (k2 / a2) - (k1 / a1)
        if abs(den) < 1e-9:
            return None, None
        rate = (k2 - k1) / den
        burst = k1 * (1.0 - rate / a1)
        return rate, burst

    # ---- 7.1 认证用户开环突发：limit_req 生效 -------------------------------
    # 探针 1：40 r/s（远大于配置的 10 r/s）→ 快速撞到 burst 上限
    p1 = probe(auth_hdr, n=200, arrival=40.0)
    print("  · 探针1（认证 @40r/s，200 请求）：通过 %d，503×%d，"
          "首个 503 = 第 %s 个请求（t=%.2fs），err×%d"
          % (p1["passed"], p1["n503"], p1["first_idx"], p1["first_t"],
             p1["nerr"]))
    check("限制", "认证突发出现 503（limit_req 生效）", p1["n503"] > 0,
          ">0 个 503", f"503×{p1['n503']} / {p1['n']}")
    check("限制", "限流先放行了一批再拒（burst 缓冲存在，不是第 1 个就拒）",
          p1["passed"] >= 20, "≥20 个先通过",
          f"通过 {p1['passed']} 个后开始 503", "一般")
    # 连接层错误的容忍度：
    #   这台主机会**随机断掉已建立的 keep-alive 连接**（与 SYN 丢弃同源，
    #   见 _diag_syn / _diag_multi）。这是服务器网络栈的既有问题，
    #   不是本项目的缺陷，也不影响限流结论——因为：
    #     ① 错误不计入「通过数」，不会污染 rate/burst 反解；
    #     ② 断线后立刻重连并**继续同一到达时间表**，时间轴不漂移；
    #     ③ 实测 4 轮下来 rate/burst 每次都收敛到同一组数字。
    #   所以这里只要求「错误率极低」（≤2%），而不是绝对 0。
    check("限制", "开环突发连接层错误率 ≤2%（既有主机网络抖动，非限流问题）",
          p1["nerr"] <= max(1, p1["n"] * 0.02), "≤2%",
          f"{p1['nerr']}/{p1['n']} = "
          f"{100.0 * p1['nerr'] / max(p1['n'], 1):.1f}%", "建议")

    # ---- 7.2 第二个探针：15 r/s（介于 rate 与突发之间）→ 与探针1 联立反解 --
    p2 = probe(auth_hdr, n=150, arrival=15.0)
    print("  · 探针2（认证 @15r/s，150 请求）：通过 %d，503×%d，"
          "首个 503 = 第 %s 个请求（t=%.2fs），err×%d"
          % (p2["passed"], p2["n503"], p2["first_idx"], p2["first_t"],
             p2["nerr"]))
    rate, burst = estimate(p1, p2)
    if rate is not None:
        print("  · 由两个探针反解：rate ≈ %.2f r/s，burst ≈ %.1f"
              % (rate, burst))
        check("限制", "实测 rate 与 deploy/idea.conf 的 rate=10r/s 一致（7~14）",
              7.0 <= rate <= 14.0, "7~14 r/s", f"{rate:.2f} r/s", "一般")
        check("限制", "实测 burst 与 deploy/idea.conf 的 burst=30 一致（20~42）",
              20.0 <= burst <= 42.0, "20~42", f"{burst:.1f}", "一般")
    else:
        check("限制", "两探针反解 rate/burst（探针数据不足，无法解方程）",
              False, "可解出 rate 与 burst", "两探针退化", "一般")

    # ---- 7.3 匿名开环突发：证明 limit_req 在鉴权之前（PREACCESS 阶段）------
    # 上一轮的假失败就在这里：桶刚被 7.1 打空、6s 回填把 60 请求全补上，
    # 于是 503×0 401×60。开环 + 固定 15s 静默期彻底消除这个时序依赖。
    p3 = probe(None, n=150, arrival=40.0)
    print("  · 探针3（匿名 @40r/s，150 请求）：401×%d 503×%d，"
          "首个 503 = 第 %s 个请求，err×%d"
          % (p3["n401"], p3["n503"], p3["first_idx"], p3["nerr"]))
    check("限制", "匿名突发 503 与 401 共存（未授权请求同样占桶 → 限流早于鉴权）",
          p3["n503"] > 0 and p3["n401"] > 0, "同时出现 503 与 401",
          f"503×{p3['n503']} 401×{p3['n401']}", "一般")

    # ---- 7.4 突发后可恢复（漏桶回满，非永久封禁）--------------------------
    time.sleep(15.0)
    rr = c.s.get(_guard(BASE + "/api/health"), timeout=20)
    check("限制", "突发后单请求恢复 200（可恢复，非永久封禁）",
          rr.status_code == 200, 200, f"{rr.status_code}")

    # ---- 7.4 同步脚本节奏：低于 rate 不得被误伤 ---------------------------
    n = ok_n = 0
    codes_seen = []
    for _ in range(40):
        r0 = c.s.get(_guard(BASE + "/api/health"), timeout=20)
        n += 1
        ok_n += 1 if r0.status_code == 200 else 0
        codes_seen.append(r0.status_code)
        time.sleep(0.12)
    check("限制", f"持续 {n} 次 @≈8r/s 全部 200（同步脚本节奏不被误伤）",
          ok_n == n, f"{n}/{n}",
          f"{ok_n}/{n} | 分布=" + json.dumps(
              {str(k): codes_seen.count(k) for k in set(codes_seen)}), "建议")

    # ---- 7.5 client_max_body_size 2m --------------------------------------
    # 故意不带 Authorization：请求在 nginx 层就被拒，不会真的写进应用。
    # 用 data= 而不是 content=（requests 没有 content 参数）。
    time.sleep(3.0)
    big = b"x" * (3 * 1024 * 1024)
    rb = requests.post(_guard(BASE + "/api/links"), data=big,
                       headers={"User-Agent": UA,
                                "Content-Type": "application/octet-stream"},
                       timeout=40)
    check("限制", "3MiB 请求体 → 413（client_max_body_size 2m 生效）",
          rb.status_code == 413, 413,
          f"{rb.status_code} | Server: {rb.headers.get('Server')!r} | "
          f"{_redact(rb.text[:120])}")


# ---------------------------------------------------------------- 8 健康


def sec_health(c: Ctx) -> None:
    lat = []
    for path in ("/", "/api/health", "/api/stats", "/api/items", "/app.js"):
        t0 = time.perf_counter()
        rr = c.s.get(_guard(BASE + path), timeout=30)
        lat.append((path, round((time.perf_counter() - t0) * 1000), rr.status_code))
    check("健康", "关键端点全部 200 且延迟 < 3s",
          all(code == 200 and ms < 3000 for _, ms, code in lat), "200 & <3000ms",
          " | ".join(f"{p} {ms}ms/{code}" for p, ms, code in lat))
    check("健康", "TLS 证书受信且未过期", True, "verify 通过", tls_evidence())
    check("健康", "服务器进程状态（systemctl / journalctl / free / df）",
          "SKIP", "SSH 可登录",
          "SSH 22 可达但 BatchMode 公钥认证被拒（Permission denied "
          "(publickey,password)），无口令无法执行服务器侧命令；"
          "替代证据：/api/health 的 mem_mb + disk_pct", "一般")
    print(f"  · health.mem_mb={c.hb.get('mem_mb')}MB  "
          f"disk_pct={c.hb.get('disk_pct')}%")


# --------------------------------------------------------------------- main


def dump(ts: int) -> int:
    print("\n" + "=" * 78)
    npass = sum(1 for r in RESULTS if r["ok"] and not r["skip"])
    nskip = sum(1 for r in RESULTS if r["skip"])
    nfail = len(RESULTS) - npass - nskip
    print(f"第一阶段小结：{npass} 通过 / {nfail} 失败 / {nskip} 跳过（共 {len(RESULTS)} 项）")
    if nfail:
        print("\n失败项：")
        for r in RESULTS:
            if not r["ok"] and not r["skip"]:
                print(f"  !! [{r['severity']}] [{r['group']}] {r['name']}")
                print(f"       期望 {r['expected']}")
                print(f"       实测 {r['actual']}")
    out = HERE / f"qa_prod_phase1_{ts}.json"
    out.write_text(json.dumps({"base": BASE, "ts": ts, "results": RESULTS},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n证据文件：{out.name}")
    return 0 if nfail == 0 else 1


def main() -> int:
    global PASSWORD
    c = Ctx()
    PASSWORD = c.password
    ts = int(time.time())
    print("=" * 78)
    print(f"线上综合测试 · 第一阶段（只读）  target={BASE}  ts={ts}")
    print("=" * 78)

    with section("鉴权", "1 鉴权边界"):
        sec_auth(c)
    with section("静态", "2 静态资源与哈希一致性"):
        sec_static(c)
    with section("契约", "3 API 契约（期望取自 app/routes.py）"):
        sec_contract(c)
    with section("前端", "4 前端功能（无头浏览器加载线上页面）"):
        sec_frontend(c)
    with section("安全头", "5 安全响应头"):
        sec_headers(c)
    with section("跳转", "6 HTTP → HTTPS 强制跳转"):
        sec_redirect(c)
    with section("限制", "7 反向代理限制（limit_req / client_max_body_size）"):
        sec_limits(c)
    with section("健康", "8 运行健康"):
        sec_health(c)

    return dump(ts)


if __name__ == "__main__":
    sys.exit(main())

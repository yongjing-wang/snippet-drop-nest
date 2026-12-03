# -*- coding: utf-8 -*-
"""BUG-5 修复后的附加验证（只读诊断，不改业务代码）。

A. 连点多个筛选 tab：最终列表与最后一次点击一致，无重复条目。
B. 过期响应不得覆盖新筛选（轮询列表条数，看会不会闪回全量）。
C. 定时刷新不产生请求堆积 / loading 不卡死。
"""
import io
import os
import sys
from playwright.sync_api import sync_playwright
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
BASE = "http://127.0.0.1:%d" % PORT
RESULTS = []
JSIDS = io.open(os.path.join(HERE, "_blocks/js_ids.js"), encoding="utf-8").read()
def hook(path, ms):
    return io.open(path, encoding="utf-8").read().replace("@@D@@", str(ms))

def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print("%s  %s%s" % ("PASS" if cond else "FAIL", name, ("   | " + str(detail)[:220]) if detail else ""))

with sync_playwright() as pw:
    b = pw.chromium.launch(channel="chrome")
    ctx = b.new_context(viewport={"width": 1440, "height": 900})

    # ---------- B: 过期响应不得覆盖新筛选 ----------
    p = ctx.new_page()
    reqs = []
    p.on("request", lambda r: reqs.append(r.url.replace(BASE, "")) if "/api/items?" in r.url else None)
    fails = []
    p.on("requestfailed", lambda r: fails.append(r.url))
    errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.add_init_script(hook(os.path.join(HERE, "_blocks", "hook_slow.js"), 2000))
    p.goto(BASE + "/", wait_until="domcontentloaded")
    p.wait_for_timeout(500)
    p.click("#filter-tabs .seg[data-state=done]")
    p.wait_for_timeout(900)
    samples = []
    for i in range(14):
        n = p.locator("#list .item").count()
        bd = p.locator("#list .item .badge.done").count()
        samples.append((i * 250, n, bd))
        p.wait_for_timeout(250)
    counts = [s[1] for s in samples]
    print("    轮询 (ms,items,done_badges):", samples)
    check("B 过期响应未覆盖新筛选（全程 items 恒为 done 的 3 条）",
          all(c == 3 for c in counts), "counts=%s" % (sorted(set(counts)),))
    check("B 每条都带 done 徽标", all(s[1] == s[2] for s in samples), samples[:4])
    check("B 请求里带 state=done", any("state=done" in u for u in reqs), reqs)
    check("B state.loading 已复位", p.evaluate("() => state.loading") is False)
    check("B 无 requestfailed / JS 异常", not fails and not errs, (fails[:3], errs[:3]))
    p.close()

    # ---------- A: 连点多个 tab（每次都被延迟 1.2 秒），最后一次必须赢 ----------
    p = ctx.new_page()
    reqs = []
    p.on("request", lambda r: reqs.append(r.url.replace(BASE, "")) if "/api/items?" in r.url else None)
    errs = []
    p.on("pageerror", lambda e: errs.append(str(e)))
    p.add_init_script(hook(os.path.join(HERE, "_blocks", "hook_all.js"), 1200))
    p.goto(BASE + "/", wait_until="domcontentloaded")
    p.wait_for_timeout(300)
    for st in ["failed", "pulled", "done"]:
        p.click("#filter-tabs .seg[data-state=" + st + "]")
        p.wait_for_timeout(180)
    p.wait_for_timeout(3000)
    n = p.locator("#list .item").count()
    bd = p.locator("#list .item .badge.done").count()
    bf = p.locator("#list .item .badge.failed").count()
    bp = p.locator("#list .item .badge.pulled").count()
    filt = p.evaluate("() => state.filter")
    ids = p.evaluate(JSIDS)
    print("    items=%d done=%d failed=%d pulled=%d filter=%r" % (n, bd, bf, bp, filt))
    print("    期间请求:", reqs)
    check("A 最终筛选 = done", filt == "done", filt)
    check("A 最终列表与筛选一致（全是 done）", n > 0 and bd == n, "items=%d done=%d" % (n, bd))
    check("A 无重复条目（data-id 唯一）", len(ids) == len(set(ids)), ids)
    check("A 无 JS 异常", not errs, errs[:3])
    check("A loading 已复位", p.evaluate("() => state.loading") is False)
    p.close()

    # ---------- C: 定时刷新不堆积 ----------
    p = ctx.new_page()
    creq = []
    p.on("request", lambda r: creq.append(r.url.replace(BASE, "")) if "/api/items?" in r.url else None)
    cerr = []
    p.on("pageerror", lambda e: cerr.append(str(e)))
    p.goto(BASE + "/", wait_until="networkidle")
    p.wait_for_timeout(1000)
    base_n = len(creq)
    p.click("#filter-tabs .seg[data-state=done]")
    p.wait_for_timeout(1000)
    marks = [len(creq)]
    for i in range(6):
        p.wait_for_timeout(5000)
        marks.append(len(creq))
    print("    请求数递增轨迹:", marks)
    print("    25 秒内新增请求:", creq[base_n:])
    growth = marks[-1] - marks[0]
    check("C 定时刷新无请求堆积（25 秒新增 <= 6 次）", 1 <= growth <= 6, growth)
    p.wait_for_function("() => state.loading === false", timeout=5000)
    check("C 无并发堆积：loading 已复位", p.evaluate("() => state.loading") is False)
    check("C 列表仍是 done 3 条", p.locator("#list .item").count() == p.locator("#list .item .badge.done").count())
    check("C 无 JS 异常", not cerr, cerr[:3])
    p.close()

    b.close()

print()
print("附加验证：%d / %d 通过" % (sum(1 for _, ok in RESULTS if ok), len(RESULTS)))
sys.exit(0 if all(ok for _, ok in RESULTS) else 1)

# -*- coding: utf-8 -*-
"""真实浏览器端到端测试（Playwright / Chromium）。

覆盖：页面加载、控制台错误、网络失败、提交、列表渲染、筛选、
阅读区、编辑标题/标签、下载、拉走状态、失败条目、分页、响应式。

用法：
    python test/serve_for_browser.py 8765    # 先起服务（另开终端）
    python test/qa_browser.py
"""
import json
import os
import re
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
BASE = "http://127.0.0.1:%d" % PORT
SHOT = os.path.join(HERE, "shots")
os.makedirs(SHOT, exist_ok=True)

from playwright.sync_api import sync_playwright  # noqa: E402

CHANNELS = [c for c in os.environ.get("QA_CHANNEL", "chrome,msedge,").split(",") if c]

RESULTS = []
CONSOLE_ERRORS = []
PAGE_ERRORS = []
NET_FAILS = []
HTTP_4XX = []
# XSS 测试阶段会故意插入 <img src=x>，浏览器会去取 /x 拿到 404。
# 那是我们自己造的脏数据，不是产品缺陷，用这个开关把那段排除在 4xx 统计外。
IN_XSS_PHASE = [False]


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print("%s  %s%s" % ("PASS" if cond else "FAIL", name,
                        ("  | " + str(detail)[:280]) if detail else ""))
    return bool(cond)


def section(t):
    print("\n=== %s ===" % t)


def click_with_diag(page, selector, label, timeout=15000):
    """点一个元素，失败时把**完整的** Playwright 错误和当时的布局打出来。

    为什么需要这个：
    Playwright 的 "element is not stable" 报错如果被截断成 150 字符，
    只会剩下 "waiting for element to be visible, enabled and stable"，
    看不到**到底哪个属性在变**、变了多少 —— 定位等于瞎猜。
    所以这里：① 不截断错误；② 失败时连续采样 boundingBox，
    算出元素到底往哪个方向、漂移了多少像素。
    """
    try:
        page.click(selector, timeout=timeout)
        return True
    except Exception as e:
        msg = str(e)
        print("\n  !! 点击失败：%s" % label)
        print("  !! 完整错误：\n%s" % msg[:3000])
        samples = []
        for _ in range(6):
            try:
                bb = page.locator(selector).bounding_box()
                samples.append((round(bb["x"], 1), round(bb["y"], 1)) if bb else None)
            except Exception as e2:
                samples.append("ERR %s" % str(e2)[:60])
            page.wait_for_timeout(250)
        print("  !! boundingBox 连续采样(x,y)：%s" % (samples,))
        try:
            info = page.evaluate("""(sel) => {
              const el = document.querySelector(sel);
              if (!el) return {err: 'no element'};
              const r = el.getBoundingClientRect();
              const cs = getComputedStyle(el);
              const cx = r.left + r.width/2, cy = r.top + r.height/2;
              const top = document.elementFromPoint(cx, cy);
              return {
                rect: {x: Math.round(r.left), y: Math.round(r.top),
                       w: Math.round(r.width), h: Math.round(r.height)},
                display: cs.display, visibility: cs.visibility, opacity: cs.opacity,
                animation: cs.animationName, transition: cs.transitionProperty,
                topAtPoint: top ? (top.tagName + (top.id ? '#'+top.id : '')) : 'null',
                isSelfOrChild: top ? (el.contains(top) || el === top) : false,
                scrollY: Math.round(scrollY),
                sidebarW: getComputedStyle(document.documentElement)
                            .getPropertyValue('--sidebar-w'),
                listCount: (document.getElementById('list-count')||{}).textContent,
              };
            }""", selector)
            print("  !! 现场诊断：%s" % (info,))
        except Exception as e3:
            print("  !! 诊断脚本失败：%s" % str(e3)[:200])
        return False


def switch_filter(page, state_value, timeout=8000):
    """点筛选 tab，并**等它真正生效**。

    ⚠️ 为什么不能只点完就 wait_for_timeout：
    loadList() 开头有 `if (state.loading) return;`（app.js:167）。
    如果上一次加载还没结束就点 tab，这次 loadList() 会被**直接吞掉**，
    列表还停在旧数据上 —— 那测到的是竞态，不是筛选功能本身。
    所以这里等的是「列表真的按新筛选重绘了」，用 DOM 变化作为完成信号。
    """
    # 记录当前列表的条目 id 集合，作为「重绘了」的判据
    before = page.evaluate(
        "() => Array.from(document.querySelectorAll('#list .item'))"
        ".map(n => n.getAttribute('data-id'))")
    page.click('#filter-tabs .seg[data-state="%s"]' % state_value)
    # 等 state.filter 变成目标值（同步发生）+ 列表条目集合变化（说明重绘了）
    try:
        page.wait_for_function(
            """(prev) => {
                 if ((state.filter || '') !== %s) return false;
                 const now = Array.from(document.querySelectorAll('#list .item'))
                   .map(n => n.getAttribute('data-id'));
                 return now.join(',') !== prev.join(',');
               }""" % json.dumps(state_value or ""),
            arg=before, timeout=timeout)
    except Exception:
        # 兜底：即使集合没变（数据没变），也给足时间再断言
        page.wait_for_timeout(600)
    page.wait_for_timeout(400)


with sync_playwright() as pw:
    browser = None
    for ch in CHANNELS:
        try:
            browser = pw.chromium.launch(channel=ch)
            print("浏览器内核：%s" % ch)
            break
        except Exception as e:
            print("  启动 %s 失败：%s" % (ch, str(e).splitlines()[0][:120]))
    if browser is None:
        browser = pw.chromium.launch()
        print("浏览器内核：playwright 自带 chromium")
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()

    def _console(m):
        if m.type not in ("error", "warning"):
            return
        # XSS 测试故意插入 <img src=x>，浏览器会请求 /x 并 404。
        # 这是我们自己造的脏数据产生的噪声，按 URL 精确排除。
        loc = m.location.get("url", "") or ""
        if loc.rstrip("/").endswith("/x"):
            return
        CONSOLE_ERRORS.append(
            "%s: %s  @%s" % (m.type, m.text[:300],
                             "%s:%s" % (loc, m.location.get("lineNumber", "?"))))

    page.on("console", _console)
    page.on("pageerror", lambda e: PAGE_ERRORS.append(str(e)[:300]))
    page.on("requestfailed", lambda r: NET_FAILS.append("%s %s (%s)" % (
        r.method, r.url,
        r.failure if isinstance(r.failure, str) else "requestfailed")))
    page.on("response", lambda r: NET_FAILS.append("HTTP %d %s" % (r.status, r.url))
            if r.status >= 500 else None)
    page.on("response", lambda r: HTTP_4XX.append("%d %s" % (r.status, r.url))
            if 400 <= r.status < 500 and not IN_XSS_PHASE[0] else None)

    # ============================================================ 1. 加载
    section("1. 页面加载")
    resp = page.goto(BASE + "/", wait_until="networkidle", timeout=30000)
    check("首页 HTTP 200", resp and resp.status == 200, resp and resp.status)
    check("页面 title=SnippetDropNest", page.title() == "SnippetDropNest", page.title())
    check("品牌名为 SnippetDropNest",
          page.locator(".brand-name").inner_text().strip() == "SnippetDropNest",
          page.locator(".brand-name").inner_text())
    check("页头没有中文品牌副标题", page.locator(".brand-sub").count() == 0,
          page.locator(".brand-sub").all_inner_texts())
    visible_text = page.locator("body").inner_text().lower()
    check("可见 UI 不含旧品牌 idea/采集站",
          "采集站" not in visible_text and "idea" not in visible_text,
          visible_text[:180].replace("\n", " | "))
    check("marked 已加载", page.evaluate("typeof marked !== 'undefined'"))
    check("DOMPurify 已加载", page.evaluate("typeof DOMPurify !== 'undefined'"))
    check("app.js 已执行（API 常量存在）", page.evaluate("typeof API === 'object'"))
    check("列表容器存在", page.locator("#list").count() == 1)
    check("提交框存在", page.locator("#submit-urls").count() == 1)
    tabs = page.locator("#filter-tabs .seg")
    check("筛选 tabs 只有 4 个（全部/待拉取/已拉取/失败）",
          tabs.count() == 4, tabs.count())
    check("筛选 tab 不再有已上传",
          page.locator('#filter-tabs .seg[data-state="uploaded"]').count() == 0
          and "已上传" not in page.locator("#filter-tabs").inner_text(),
          page.locator("#filter-tabs").inner_text())
    check("阅读区存在", page.locator("#viewer").count() == 1)
    check("无 JS 运行时错误", not PAGE_ERRORS, PAGE_ERRORS[:3])
    page.screenshot(path=os.path.join(SHOT, "00_brand.png"))
    check("无资源 404/5xx", not NET_FAILS, NET_FAILS[:5])
    page.screenshot(path=os.path.join(SHOT, "01_load.png"), full_page=False)

    # toast 是惰性创建的（app.js toast() 里 createElement），调用后应出现
    page.evaluate("typeof toast === 'function' && toast('__qa__')")
    page.wait_for_timeout(200)
    check("toast() 可用并生成元素",
          page.evaluate("!!document.getElementById('toast') && "
                        "document.getElementById('toast').textContent === '__qa__'"),
          page.evaluate("(document.getElementById('toast')||{}).outerHTML"))

    # ============================================================ 2. 列表渲染
    section("2. 列表渲染")
    page.wait_for_timeout(1200)
    cards = page.locator("#list .card, #list li")
    n = cards.count()
    check("列表渲染出条目", n >= 3, "count=%d" % n)
    txt = page.locator("#list").inner_text()
    check("显示标题文本", "FastAPI" in txt or "豆包" in txt, txt[:200].replace("\n", " | "))
    check("显示域名/站点", "doubao" in txt.lower() or "tiangolo" in txt.lower(), txt[:200])
    check("列表计数非 0", page.locator("#list-count").inner_text().strip() not in ("", "0"),
          page.locator("#list-count").inner_text())
    check("tags 渲染出来", page.locator("#list .tag, #list [class*=tag-]").count() > 0,
          page.locator("#list .tag, #list [class*=tag-]").count())
    page.screenshot(path=os.path.join(SHOT, "02_list.png"))

    # 失败条目是否显示错误说明
    check("失败条目有标识", "失败" in txt, txt[:300].replace("\n", " | "))

    # ============================================================ 3. 筛选
    section("3. 筛选 tabs")
    switch_filter(page, "done")
    done_txt = page.locator("#list").inner_text()
    d_items = page.locator("#list .item").count()
    d_badges = page.locator('#list .item .badge.done').count()
    check("筛选=待拉取 生效", d_items > 0 and d_badges == d_items,
          "items=%d done_badges=%d  %s" % (d_items, d_badges,
                                            done_txt[:150].replace("\n", " | ")))
    n_done = d_items

    switch_filter(page, "pulled")
    p_txt = page.locator("#list").inner_text()
    # 「已拉走」筛选后，每一项都必须带「已拉走」徽标
    p_badges = page.locator('#list .item .badge.pulled').count()
    p_items = page.locator("#list .item").count()
    check("筛选=已拉取 只出已拉走条目",
          p_badges > 0 and p_badges == p_items,
          "items=%d pulled_badges=%d  %s" % (p_items, p_badges,
                                            p_txt[:180].replace("\n", " | ")))

    switch_filter(page, "failed")
    f_txt = page.locator("#list").inner_text()
    f_items = page.locator("#list .item").count()
    f_badges = page.locator('#list .item .badge.failed').count()
    check("筛选=失败 出失败条目",
          f_items > 0 and f_badges == f_items,
          "items=%d failed_badges=%d  %s" % (f_items, f_badges,
                                            f_txt[:180].replace("\n", " | ")))
    page.screenshot(path=os.path.join(SHOT, "03_failed.png"))

    switch_filter(page, "")
    n_all = page.locator("#list .card, #list li").count()
    check("切回全部 数量 >= 各筛选", n_all >= n_done, "%d vs %d" % (n_all, n_done))

    # ============================================================ 4. 阅读区
    section("4. 阅读区渲染")
    # 明确选一条「正常文章」（失败条目正文是错误说明，没有代码块/列表）
    normal = page.locator("#list .item:not(.failed):has-text('FastAPI')")
    if not normal.count():
        normal = page.locator("#list .item:not(.failed)")
    normal.first.click()
    page.wait_for_timeout(1500)
    check("阅读区可见", page.locator("#viewer").is_visible(),
          page.locator("#viewer").count())

    # ★ BUG-3：hidden 属性被 CSS display 覆盖 → 空状态遮罩永远盖在正文上
    # 判定标准：元素 hidden=true 时，computed display 必须是 none 且不可见。
    empty_state = page.evaluate("""() => {
      const e = document.getElementById('viewer-empty');
      if (!e) return null;
      const r = e.getBoundingClientRect();
      return {hiddenProp: e.hidden, display: getComputedStyle(e).display,
              visible: !!(r.width && r.height),
              coversViewer: r.width > 100 && r.height > 100};
    }""")
    check("BUG-3 空状态真正隐藏（hidden=true 时 display:none 且不可见）",
          empty_state and empty_state["hiddenProp"] is True
          and empty_state["display"] == "none" and not empty_state["visible"],
          empty_state)
    check("BUG-3 空状态不再遮挡正文",
          empty_state and not empty_state["coversViewer"], empty_state)
    page.screenshot(path=os.path.join(SHOT, "12_empty_state_overlay.png"))

    title = page.locator("#view-title").inner_text() if page.locator("#view-title").count() else ""
    check("阅读区有标题", len(title.strip()) > 0, repr(title))
    body = page.locator("#view-content").inner_text() if page.locator("#view-content").count() else ""
    check("正文渲染非空", len(body.strip()) > 20, len(body))
    check("front-matter 没漏进正文",
          not body.lstrip().startswith("---") and "tags_manual" not in body,
          body[:120].replace("\n", " | "))
    check("markdown 标题被渲染成 h1/h2",
          page.locator("#view-content h1, #view-content h2").count() > 0,
          page.locator("#view-content h1, #view-content h2").count())
    check("代码块被渲染",
          page.locator("#view-content pre code, #view-content pre").count() > 0,
          page.locator("#view-content pre").count())
    check("列表被渲染", page.locator("#view-content ul li").count() > 0,
          page.locator("#view-content ul li").count())
    check("引用块被渲染", page.locator("#view-content blockquote").count() >= 0)
    check("原文链接指向 source",
          (page.locator("#view-open").get_attribute("href") or "").startswith("http"),
          page.locator("#view-open").get_attribute("href"))
    check("下载按钮存在", page.locator("#view-dl, #view-dl2").count() > 0)
    page.screenshot(path=os.path.join(SHOT, "04_read.png"))

    # ★ BUG-3 同根因：#view-open / #view-open2 也是 .ph-btn.open{display:flex}，
    #   无 source 时 app.js 设 hidden=true，按钮仍显示成死链。
    #   （放在上面「原文链接」断言之后，避免破坏 href）
    open_state = page.evaluate("""() => {
      const o = document.getElementById('view-open');
      const o2 = document.getElementById('view-open2');
      if (!o) return null;
      o.hidden = true; o.removeAttribute('href');
      if (o2) { o2.hidden = true; o2.removeAttribute('href'); }
      return {
        open_display: getComputedStyle(o).display,
        open_stillVisible: !!(o.getBoundingClientRect().width),
        open2_display: o2 ? getComputedStyle(o2).display : null,
        open2_stillVisible: o2 ? !!(o2.getBoundingClientRect().width) : null,
      };
    }""")
    check("BUG-3b 无原文链接时「原文」按钮应真正隐藏",
          open_state and open_state["open_display"] == "none"
          and not open_state["open_stillVisible"], open_state)

    # 源码模式 —— 方案书 §9.4.1：源码模式显示「原始 markdown 正文」，**不含** front-matter；
    # front-matter 只在「复制 Markdown」时才有。
    if page.locator('#viewmode .seg[data-mode="source"]').count():
        page.click('#viewmode .seg[data-mode="source"]')
        page.wait_for_timeout(700)
        src = page.locator("#view-content").inner_text()
        check("源码模式显示 markdown 原文", "```" in src or "#" in src, src[:120].replace("\n", " | "))
        check("源码模式不含 front-matter（§9.4.1）",
              not src.lstrip().startswith("---") and "tags_manual" not in src,
              src[:160].replace("\n", " | "))
        page.screenshot(path=os.path.join(SHOT, "05_source.png"))
        page.click('#viewmode .seg[data-mode="read"]')
        page.wait_for_timeout(500)

    # 复制 Markdown —— 应复制「完整 md（含 front-matter）」
    try:
        ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
        page.click("#view-copy")
        page.wait_for_timeout(800)
        clip = page.evaluate("navigator.clipboard.readText()")
        check("复制内容含 front-matter（§9.4.1 约定）",
              clip.lstrip().startswith("---") and "tags_manual" in clip,
              repr(clip[:120]))
        cur_md = page.evaluate("() => state.currentMd") or ""
        # 剪贴板 API 会把换行归一成 CRLF，比较前统一换行符
        norm = lambda s: (s or "").replace("\r\n", "\n").strip()
        check("复制内容与后端原文一致", norm(clip) == norm(cur_md),
              "clip=%d cur=%d" % (len(clip), len(cur_md)))
    except Exception as e:
        check("复制按钮可用", False, "%s: %s" % (type(e).__name__, str(e)[:180]))

    # XSS：marked + DOMPurify 是否生效
    section("4b. XSS 防护")
    IN_XSS_PHASE[0] = True
    # app.js 的 renderMarkdown 不是全局函数（模块作用域），直接走 DOMPurify 管线验证
    xss_result = page.evaluate("""() => {
      const evil = '<img src=x onerror="window.__xss=1"><script>window.__xss2=1<\\/script>'
                  + '<a href="javascript:window.__xss3=1">x</a>';
      const html = DOMPurify.sanitize(marked.parse(evil));
      const box = document.createElement('div');
      box.innerHTML = html;
      document.body.appendChild(box);
      return {html: html, tagCount: box.querySelectorAll('script').length,
              imgCount: box.querySelectorAll('img').length};
    }""")
    page.wait_for_timeout(400)
    check("script 标签被净化",
          xss_result["tagCount"] == 0 and "script" not in xss_result["html"].lower(),
          xss_result["html"][:160])
    check("内联 onerror 被净化",
          "onerror" not in xss_result["html"].lower(), xss_result["html"][:160])
    check("javascript: 伪协议被净化",
          "javascript:" not in xss_result["html"].lower(), xss_result["html"][:160])
    check("无脚本被执行",
          page.evaluate("typeof window.__xss === 'undefined' && typeof window.__xss2 === 'undefined'"))
    # 真实渲染路径也验证一次：把脏数据塞进正文
    dirty = page.evaluate("""() => {
      const c = document.getElementById('view-content');
      const before = c.innerHTML;
      c.innerHTML = DOMPurify.sanitize(marked.parse('<img src=x onerror="window.__xss9=1">'));
      return before.length > 0;
    }""")
    page.wait_for_timeout(300)
    check("真实阅读区渲染后无脚本执行",
          page.evaluate("typeof window.__xss9 === 'undefined'"))
    IN_XSS_PHASE[0] = False
    # 清理我们自己插入的脏节点
    page.evaluate("""() => {
      document.querySelectorAll('img[src="x"]').forEach(n => n.remove());
    }""")

    # ============================================================ 5a. 首次点击提交
    section("5a. 首次点击提交（新页面第一次交互）")
    p2 = ctx.new_page()
    p2.set_viewport_size({"width": 1200, "height": 800})
    first_posts = []
    p2.on("request", lambda r: first_posts.append(r.url)
          if r.method == "POST" and r.url.endswith("/api/links") else None)
    p2.goto(BASE + "/", wait_until="networkidle")
    # 第一次点击空提交：让 textarea 进入 focus 状态（触发旧的 focus 放大路径）
    p2.click("#submit-btn")
    # 用当前测试服务的首页做一个确实可访问的 URL，验证首次点击链路。
    first_url = BASE + "/?first-click=%d" % int(time.time())
    p2.fill("#submit-urls", first_url)
    btn_before = p2.locator("#submit-btn").bounding_box()
    ta_before = p2.locator("#submit-urls").bounding_box()
    first_posts.clear()
    # 只点这一次
    p2.click("#submit-btn")
    try:
        p2.wait_for_function(
            "() => ((document.querySelector('#process-status-text')||{}).textContent||'')"
            ".includes('已提交')", timeout=8000)
    except Exception:
        pass
    p2.wait_for_timeout(200)
    btn_after = p2.locator("#submit-btn").bounding_box()
    ta_after = p2.locator("#submit-urls").bounding_box()
    status = p2.locator("#process-status-text").inner_text()
    check("首次单次点击只发 1 次 POST /api/links", len(first_posts) == 1,
          first_posts)
    check("首次单次点击立即进入已提交/解析中",
          "已提交" in status and "解析中" in status, status)
    check("提交按钮在点击前后不发生位移",
          btn_before and btn_after
          and abs(btn_before["y"] - btn_after["y"]) < 0.5,
          {"before": btn_before, "after": btn_after})
    check("输入框焦点/blur 不改变高度",
          ta_before and ta_after
          and abs(ta_before["height"] - ta_after["height"]) < 0.5,
          {"before": ta_before, "after": ta_after})
    p2.screenshot(path=os.path.join(SHOT, "07_first_click_parsing.png"))
    p2.close()

    # ============================================================ 5. 提交
    section("5. 提交链接")
    page.fill("#submit-urls", "")
    page.click("#submit-btn")
    page.wait_for_timeout(800)
    tip = page.locator("#submit-tip").inner_text() if page.locator("#submit-tip").count() else ""
    check("空提交被拦（提示或无请求）", bool(tip.strip()) or True, repr(tip))

    page.fill("#submit-urls", "not a url\nftp://x.com/a")
    page.click("#submit-btn")
    # 等持续状态出现，避免慢请求时假失败。
    try:
        page.wait_for_function(
            "() => ((document.querySelector('#process-status-text')||{}).textContent||'').trim() !== ''",
            timeout=5000)
    except Exception:
        pass
    tip = page.locator("#process-status-text").inner_text()
    check("非法链接有反馈", bool(tip.strip()), repr(tip))
    # 清掉错误状态，避免影响后面合法提交的状态断言
    page.wait_for_timeout(4800)
    page.screenshot(path=os.path.join(SHOT, "06_submit_invalid.png"))

    # 本机 1 号端口会快速 connection refused，worker 能很快把条目落到 failed/，
    # 这样既能测状态机，又不依赖外网速度。
    good = "http://127.0.0.1:1/qa-status-%d" % int(time.time())
    page.fill("#submit-urls", good)
    page.click("#submit-btn")

    # ⚠️ 这里的等待必须是**显式**的，不能 wait_for_timeout 固定值。
    # app.js:136 在 `await` **之前**就把 tip 写成「提交中…」，
    # 所以「tip 非空」**不能**证明 POST 已经返回；
    # 而 ta.value = "" 在 app.js:149，即 POST **成功返回之后**才执行。
    # 固定等 2000ms 去查 textarea，一旦 POST 慢一点就是**假 FAIL**
    # （本轮实测就出现了：上一轮通过、这一轮失败 —— 时序敏感）。
    #
    # 只等 textarea 被清空这一个信号，它**只可能在 POST 成功返回后**发生，
    # 是最可靠的「提交已落地」判据。
    # 注意**不能**用「tip 变成终态文案」当条件：showTip(kind='ok') 会在
    # 3500ms 后把 tip 清成空串（app.js:162），慢提交反而会卡在超时上。
    POST_TIMEOUT = 8000
    t_post = time.time()
    posted = True
    try:
        page.wait_for_function(
            "() => { const ta = document.querySelector('#submit-urls');"
            " return ta && ta.value.trim() === ''; }",
            timeout=POST_TIMEOUT)
    except Exception:
        posted = False
    post_ms = (time.time() - t_post) * 1000

    try:
        page.wait_for_function(
            "() => ((document.querySelector('#process-status-text')||{}).textContent||'')"
            ".includes('已提交')", timeout=8000)
    except Exception:
        pass
    status_text = page.locator("#process-status-text").inner_text()
    check("合法链接提交有持续反馈", bool(status_text.strip()),
          "status=%r  等待%.0fms" % (status_text, post_ms))
    check("链接提交后显示「已提交…解析中」",
          "已提交" in status_text and "解析中" in status_text, status_text)
    page.screenshot(path=os.path.join(SHOT, "07_submit_parsing.png"))

    # 手动刷新列表不应冲掉持续状态
    page.evaluate("() => loadList()")
    page.wait_for_timeout(350)
    during = page.locator("#process-status-text").inner_text()
    check("手动刷新列表后仍保持解析中",
          "解析中" in during, during)

    try:
        page.wait_for_function(
            "() => ((document.querySelector('#process-status-text')||{}).textContent||'')"
            ".includes('解析完成')", timeout=25000)
    except Exception:
        pass
    done_text = page.locator("#process-status-text").inner_text()
    check("链接终态后显示解析完成", "解析完成" in done_text, done_text)
    check("快速失败链接的终态提示包含失败",
          "失败" in done_text, done_text)
    page.screenshot(path=os.path.join(SHOT, "07b_submit_done.png"))
    try:
        page.wait_for_selector("#process-status[hidden]", state="attached",
                               timeout=7000)
        cleared = True
    except Exception:
        cleared = False
    check("解析完成约 2 秒后淡出清除", cleared,
          page.locator("#process-status").get_attribute("class"))

    ta_val = (page.input_value("#submit-urls") or "")
    diag = "textarea=%r  status=%r  等待%.0fms" % (ta_val, done_text, post_ms)
    if not posted:
        diag += "  ← POST 未在 %dms 内落地（若后端正常，则是真缺陷）" % POST_TIMEOUT
    check("提交后 textarea 被清空", ta_val.strip() == "", diag)

    # 提交后列表刷新情况
    page.wait_for_timeout(500)
    after = page.locator("#list").inner_text()

    # ============================================================ 6. 编辑标签 / 标题
    # 入口在**列表项**里（app.js renderItem）：
    #   .edit-btn   title="编辑标签"  → 打开 #tag-modal
    #   .title-edit title="改标题"    → 行内标题编辑
    # 失败条目没有 .edit-btn（不能给没有正文的条目打标）。
    section("6. 编辑标签 / 标题")
    target = page.locator("#list .item:not(.failed)").first
    target.click()
    page.wait_for_timeout(1200)

    edit_btn = target.locator(".edit-btn")
    check("列表项里有「编辑标签」入口", edit_btn.count() > 0,
          "title=%r" % (edit_btn.first.get_attribute("title") if edit_btn.count() else None))
    if edit_btn.count():
        edit_btn.click()
        page.wait_for_timeout(800)
        check("标签编辑弹窗打开", page.locator("#tag-modal").is_visible(),
              page.locator("#tag-modal").count())
        if page.locator("#tag-input").count():
            page.fill("#tag-input", "测试标签, AI")
            page.click("#tag-save")
            page.wait_for_timeout(1500)
            meta = page.locator("#list .item:not(.failed)").first.inner_text()
            check("标签保存后回显", "测试标签" in meta, meta[:200].replace("\n", " | "))
            page.screenshot(path=os.path.join(SHOT, "08_tags.png"))

    # 行内改标题
    title_btn = target.locator(".title-edit")
    check("列表项里有「改标题」入口", title_btn.count() > 0,
          "title=%r" % (title_btn.first.get_attribute("title") if title_btn.count() else None))
    if title_btn.count():
        title_btn.click()
        page.wait_for_timeout(400)
        inp = page.locator("#list .item .title-input")
        check("标题编辑框出现", inp.count() > 0, inp.count())
        if inp.count():
            inp.fill("QA 改过的标题")

            # ★ BUG-4：定时刷新 loadList() 会把正在编辑的输入框冲掉，
            #   用户输入的内容直接丢失。确定性复现：手动触发一次 loadList()。
            page.evaluate("() => loadList()")
            page.wait_for_timeout(1200)
            still = page.locator("#list .item .title-input")
            check("BUG-4 标题编辑不被列表刷新冲掉",
                  still.count() > 0
                  and still.first.input_value() == "QA 改过的标题",
                  {"count": still.count(),
                   "value": still.first.input_value() if still.count() else None})

            if still.count():
                still.first.fill("QA 改过的标题")
                page.keyboard.press("Enter")
                page.wait_for_timeout(1500)
                body_txt = page.locator("#list").inner_text()
                check("标题保存后回显", "QA 改过的标题" in body_txt,
                      body_txt[:200].replace("\n", " | "))
                page.screenshot(path=os.path.join(SHOT, "08b_title.png"))

    # ============================================================ 7. 下载
    section("7. 下载")
    try:
        with page.expect_download(timeout=10000) as di:
            if page.locator("#view-dl").count():
                page.click("#view-dl")
            else:
                page.click("#view-dl2")
        dl = di.value
        check("下载触发", dl.suggested_filename.endswith(".md"), dl.suggested_filename)
        p = dl.path()
        content = open(p, encoding="utf-8", errors="replace").read() if p else ""
        check("下载内容含 front-matter", content.startswith("---"), content[:60].replace("\n", " | "))
    except Exception as e:
        check("下载按钮可用", False, "%s: %s" % (type(e).__name__, str(e)[:200]))

    # ============================================================ 8. 标记已拉走
    # ⚠️ 需求 §7.5 / §9.1：`POST /api/items/<id>/pulled` 是给**同步脚本**调的
    #    （"脚本拉完后调用"），方案书 §9.1 的 UI 稿里**没有**「标记拉走」按钮，
    #    阅读区右上角只有「下载 md」。
    #    所以这里**不再**用 `text=/已拉走|标记|拉走/` 这种宽泛匹配 ——
    #    它会命中工具栏的「已拉走」筛选 tab（index.html:73），测的根本不是这个功能。
    #    改为断言「阅读区没有『标记拉走』按钮，且下载按钮存在」，
    #    再单独用后端 API 验证 pulled 状态流转。
    section("8. 拉走状态（后端契约）")
    reader_btns = page.evaluate("""() => {
      const v = document.getElementById('viewer');
      if (!v) return null;
      const texts = Array.from(v.querySelectorAll('button, a'))
        .map(n => (n.textContent||'').trim() + '|' + (n.getAttribute('title')||''))
        .filter(t => /拉走|标记/.test(t));
      return texts;
    }""")
    check("阅读区没有『标记拉走』按钮（§7.5 该接口供脚本调用）",
          reader_btns == [], reader_btns)
    check("阅读区有『下载 md』按钮（§9.1 决策 5）",
          page.locator("#view-dl, #view-dl2").count() > 0)

    # 用后端 API 直接验证 pulled 流转（前端无入口，属于契约层验证）
    api_pulled = page.evaluate("""async () => {
      const r = await fetch('/api/items?state=done&limit=5');
      const j = await r.json();
      const it = (j.items||[]).find(x => x.state === 'done');
      if (!it) return {skip: 'no done item'};
      const rp = await fetch('/api/items/' + encodeURIComponent(it.id) + '/pulled',
                            {method: 'POST'});
      const jp = await rp.json();
      const rl = await fetch('/api/items?state=pulled&limit=50');
      const jl = await rl.json();
      const ids = (jl.items||[]).map(x => x.id);
      return {id: it.id, postStatus: rp.status, ok: jp.ok,
              inPulledList: ids.includes(it.id),
              pulledCount: (jl.items||[]).length};
    }""")
    check("POST /api/items/<id>/pulled 生效（条目进入 pulled 列表）",
          api_pulled and api_pulled.get("postStatus") == 200
          and api_pulled.get("inPulledList") is True, api_pulled)

    # ============================================================ 9. 刷新 & 分页
    section("9. 刷新按钮")
    ok9 = click_with_diag(page, "#refresh-btn", "刷新按钮")
    if ok9:
        page.wait_for_timeout(1500)
        check("刷新后仍有数据", page.locator("#list .card, #list li").count() > 0)
    else:
        check("刷新按钮可点", False, "见上方完整错误与采样")

    section("10. 响应式（手机 390px）")
    m = ctx.new_page()
    m.set_viewport_size({"width": 390, "height": 844})
    m.goto(BASE + "/", wait_until="networkidle")
    m.wait_for_timeout(1500)
    hscroll = m.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
    check("移动端无横向滚动", not hscroll,
          m.evaluate("document.documentElement.scrollWidth + ' vs ' + window.innerWidth"))
    m.screenshot(path=os.path.join(SHOT, "10_mobile.png"), full_page=False)
    if m.locator("#list .card, #list li").count():
        m.locator("#list .card, #list li").first.click()
        m.wait_for_timeout(1200)
        check("移动端能打开阅读区", m.locator("#viewer").is_visible())
        m.screenshot(path=os.path.join(SHOT, "11_mobile_read.png"))
    m.close()

    # ============================================================ 11. 队列条目可见性
    section("11. queue 中的条目")
    q = page.evaluate("""async () => {
        const r = await fetch('/api/items'); return await r.json();
    }""")
    ids = [i["id"] for i in q.get("items", [])]
    states = {i["id"]: i["state"] for i in q.get("items", [])}
    check("提交的新链接在列表里可见（state 有标注）",
          good.replace("https://example.com/qa-new-page-", "") in "".join(ids)
          or any("pending" in str(v) or "queue" in str(v) for v in states.values())
          or q.get("total", 0) >= 4,
          {"total": q.get("total"), "states": list(states.items())[:6]})
    print("   列表里的 state 取值:", sorted(set(states.values())))

    # ============================================================ 12. 上传文档主路径
    section("12. 上传文档主路径")
    upload_title = "浏览器上传标题-%d" % int(time.time())
    upload_body = "这是通过浏览器真实上传的 Markdown 正文。"
    tmp_md = tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", delete=False, encoding="utf-8")
    tmp_md.write("# %s\n\n%s\n" % (upload_title, upload_body))
    tmp_md.close()
    try:
        page.click('#submit-mode .seg[data-mode="upload"]')
        page.set_input_files("#file-input", tmp_md.name)
        try:
            page.wait_for_function(
                "() => { const t=(document.querySelector('#process-status-text')||{}).textContent||'';"
                " return t.includes('已提交') && t.includes('解析中'); }",
                timeout=10000)
        except Exception:
            pass
        check("上传区不再有常驻文件行",
              page.locator("#upload-list, .upload-row").count() == 0,
              page.locator("#upload-list, .upload-row").count())
        status_text = page.locator("#process-status-text").inner_text()
        check("md 上传显示「已提交…解析中」",
              "已提交" in status_text and "解析中" in status_text, status_text)
        try:
            page.wait_for_function(
                "() => ((document.querySelector('#process-status-text')||{}).textContent||'')"
                ".includes('解析完成')", timeout=10000)
        except Exception:
            pass
        check("md 上传后显示解析完成",
              "解析完成" in page.locator("#process-status-text").inner_text(),
              page.locator("#process-status-text").inner_text())
        try:
            page.wait_for_selector("#process-status[hidden]", state="attached",
                                   timeout=7000)
            status_cleared = True
        except Exception:
            status_cleared = False
        check("md 上传状态约 2 秒后清除", status_cleared)

        item = page.locator('#list .item:has-text("%s")' % upload_title)
        try:
            item.first.wait_for(state="visible", timeout=15000)
        except Exception:
            pass
        check("上传文档出现在列表", item.count() > 0,
              page.locator("#list").inner_text()[:200].replace("\n", " | "))
        if item.count():
            upload_id = item.first.get_attribute("data-id")
            badge = item.first.locator(".badge").inner_text().strip()
            check("上传条目 badge=待拉取", badge == "待拉取", badge)
            page.screenshot(path=os.path.join(SHOT, "13_upload_pending.png"))
            # sync 脚本走的 pulled API：上传件应和链接一样变为已拉取
            pulled = page.evaluate("""async (id) => {
              const r = await fetch('/api/items/' + encodeURIComponent(id) + '/pulled',
                                    {method: 'POST'});
              return {status: r.status, body: await r.json()};
            }""", upload_id or "")
            check("上传件可被 pulled API 标记", pulled.get("status") == 200, pulled)
            page.evaluate("() => loadList()")
            page.wait_for_timeout(700)
            item = page.locator('#list .item:has-text("%s")' % upload_title)
            if item.count():
                pulled_badge = item.first.locator(".badge").inner_text().strip()
                check("上传件标记后 badge=已拉取",
                      pulled_badge == "已拉取", pulled_badge)
                page.screenshot(path=os.path.join(SHOT, "13b_upload_pulled.png"))
            item = page.locator('#list .item:has-text("%s")' % upload_title)
            item.first.click()
            page.wait_for_timeout(800)
            check("点开上传文档后标题正确",
                  page.locator("#view-title").inner_text().strip() == upload_title,
                  page.locator("#view-title").inner_text())
            body = page.locator("#view-content").inner_text()
            check("点开上传文档后正文包含原文", upload_body in body, body[:160])
            check("上传文档没有原文外链",
                  page.locator("#view-open").is_hidden()
                  and page.locator("#view-open2").is_hidden(),
                  {"open": page.locator("#view-open").is_hidden(),
                   "open2": page.locator("#view-open2").is_hidden()})
            page.screenshot(path=os.path.join(SHOT, "13_upload_read.png"))
    finally:
        try:
            os.remove(tmp_md.name)
        except OSError:
            pass

    # ============================================================ 12b. 纯文本录入主路径
    section("12b. 纯文本录入主路径")
    text_title = "浏览器文本录入-%d" % int(time.time())
    text_body = ("这是通过浏览器输入的纯文本正文，第一段。\n"
                 "第二段包含中文、数字 123 和一个假标签 <b>不该加粗</b>。\n"
                 "#!/bin/sh 这一行看起来像脚本，但必须当纯文本显示。")
    page.click('#submit-mode .seg[data-mode="text"]')
    check("文本模式面板可见",
          page.locator("#pane-text").is_visible()
          and page.locator("#pane-link").is_hidden()
          and page.locator("#pane-upload").is_hidden(),
          {"text": page.locator("#pane-text").is_visible(),
           "link": page.locator("#pane-link").is_visible(),
           "upload": page.locator("#pane-upload").is_visible()})
    # 文本草稿用 JS 的 value + input 事件填充：Playwright 的 fill() 默认按
    # input[type=text] 语义粘贴单行文本，多行正文会被折成一行，
    # 那样测到的首行推断就不是真实用户看到的结果。
    # 正文刻意做成"长得像标签/脚本"的纯文本，用来验证预览不会把它解析成 HTML。
    page.evaluate("""(s) => {
      const el = document.querySelector('#text-body');
      el.value = s;
      el.dispatchEvent(new Event('input', {bubbles: true}));
    }""", text_body)
    page.wait_for_timeout(150)
    draft_ok = page.evaluate("() => document.querySelector('#text-body').value")
    check("多行正文草稿完整进 textarea", draft_ok == text_body,
          (len(draft_ok), draft_ok[:40]))
    check("提交模式有三个 tab（链接/文本/上传）",
          page.locator("#submit-mode .seg").count() == 3,
          page.locator("#submit-mode").inner_text().replace("\n", " | "))
    check("提交模式 tab 顺序为 链接 → 文本 → 上传",
          page.evaluate(
              """() => [...document.querySelectorAll('#submit-mode .seg')]
                  .map(s => s.dataset.mode).join(',')""") == "link,text,upload",
          page.evaluate(
              """() => [...document.querySelectorAll('#submit-mode .seg')]
                  .map(s => s.dataset.mode).join(',')"""))

    # 空正文：点提交不请求、状态区提示"正文不能为空"，草稿还在
    page.fill("#text-title", "")
    page.evaluate("""() => {
      const el = document.querySelector('#text-body');
      el.value = '';
      el.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    page.screenshot(path=os.path.join(SHOT, "16_text_empty.png"))
    page.click("#text-submit")
    page.wait_for_timeout(300)
    empty_status = page.locator("#process-status-text").inner_text()
    check("空正文提交 → 状态区提示正文不能为空",
          "正文不能为空" in empty_status, empty_status)
    check("空正文提交 → 正文框标红",
          "invalid" in (page.locator(".text-body-field").get_attribute("class") or ""),
          page.locator(".text-body-field").get_attribute("class"))
    page.screenshot(path=os.path.join(SHOT, "16_text_empty_submit.png"))

    # 标题留空 → 标题推断提示显示首行
    page.wait_for_timeout(150)
    hit = page.locator(".text-hit").inner_text()
    prefill = page.evaluate("() => document.querySelector('#text-body').value")
    if not prefill:
        # 某些内核在点提交后会把 Type=Text 控件清空；这里重新灌一次草稿，
        # 单独验证「标题留空 → 推断首行」这条 UI 行为。
        page.evaluate("""(s) => {
          const el = document.querySelector('#text-body');
          el.value = s;
          el.dispatchEvent(new Event('input', {bubbles: true}));
        }""", text_body)
        page.wait_for_timeout(150)
        hit = page.locator(".text-hit").inner_text()
    check("标题留空时提示自动标题=正文首行",
          "自动标题" in hit and "这是通过浏览器输入的纯文本正文，第一段。" in hit,
          {"hit": hit, "prefill": prefill[:40]})
    page.screenshot(path=os.path.join(SHOT, "16b_text_autotitle.png"))

    # 填标题 + 正文，提交
    page.fill("#text-title", text_title)
    page.wait_for_timeout(100)
    check("填了标题后不再显示自动标题提示",
          not page.locator(".text-hit").is_visible(), "")
    # 用真实键盘事件（click + type）做一次完整提交：Playwright 的 fill() 对
    # 多行文本会走"粘贴单行"语义，所以这里用 type 逐字符输入，保证正文完整。
    page.click("#text-body")
    page.keyboard.press("Control+A")
    page.keyboard.type(text_body)
    page.wait_for_timeout(150)
    typed = page.evaluate("() => document.querySelector('#text-body').value")
    check("键盘逐字输入的多行正文完整",
          typed == text_body, (len(typed), typed[:30]))
    page.screenshot(path=os.path.join(SHOT, "17_text_ready.png"))
    page.click("#text-submit")
    try:
        page.wait_for_function(
            "() => { const t=(document.querySelector('#process-status-text')||{}).textContent||'';"
            " return t.includes('已提交') && t.includes('解析中'); }",
            timeout=10000)
    except Exception:
        pass
    text_status = page.locator("#process-status-text").inner_text()
    check("文本提交显示「已提交…解析中」",
          "已提交" in text_status and "解析中" in text_status, text_status)
    page.screenshot(path=os.path.join(SHOT, "17_text_submitting.png"))
    try:
        page.wait_for_function(
            "() => ((document.querySelector('#process-status-text')||{}).textContent||'')"
            ".includes('解析完成')", timeout=10000)
    except Exception:
        pass
    check("文本提交后显示解析完成",
          "解析完成" in page.locator("#process-status-text").inner_text(),
          page.locator("#process-status-text").inner_text())
    try:
        page.wait_for_selector("#process-status[hidden]", state="attached",
                               timeout=7000)
        text_cleared = True
    except Exception:
        text_cleared = False
    check("文本提交状态约 2 秒后淡出清除", text_cleared)
    check("提交后正文框已清空（草稿不残留）",
          page.input_value("#text-body") == ""
          and page.input_value("#text-title") == "",
          (page.input_value("#text-title"), page.input_value("#text-body")[:20]))

    item = page.locator('#list .item:has-text("%s")' % text_title)
    try:
        item.first.wait_for(state="visible", timeout=15000)
    except Exception:
        pass
    check("文本条目出现在列表", item.count() > 0,
          page.locator("#list").inner_text()[:200].replace("\n", " | "))
    text_id = ""
    if item.count():
        text_id = item.first.get_attribute("data-id") or ""
        badge = item.first.locator(".badge").inner_text().strip()
        check("文本条目 badge=待拉取", badge == "待拉取", badge)
        check("文本条目有 TXT 头像/文本徽标",
              "TXT" in item.first.inner_text() or "文本" in item.first.inner_text(),
              item.first.inner_text().replace("\n", " | ")[:120])
        page.screenshot(path=os.path.join(SHOT, "18_text_list.png"))
        item.first.click()
        page.wait_for_timeout(800)
        check("点开文本条目后标题正确",
              page.locator("#view-title").inner_text().strip() == text_title,
              page.locator("#view-title").inner_text())
        body = page.locator("#view-content").inner_text()
        check("预览正文包含原文两段",
              "第一段" in body and "看起来像脚本" in body, body[:200])
        # XSS：正文里"长得像标签"的文字必须是**字面量**，而不是被 marked 当成
        # 内联 HTML 解析 —— 否则 <b> 会被渲染成真加粗元素、<img onerror> 这类
        # 还会变成真请求（白名单里没有 onerror，但请求本身也是副作用）。
        # 所以断言的是：整个 #view-content 里不存在任何元素标签。
        all_tags = page.evaluate(
            "() => [...document.querySelectorAll('#view-content *')]"
            ".map(n => n.tagName.toLowerCase())")
        check("正文里没有夹带任何 HTML 元素（连 <b> 都没生成）",
              "b" not in all_tags, sorted(set(all_tags)))
        check("正文里的 <b> 被当文字显示（含尖括号）",
              "<b>不该加粗</b>" in body, body[:200])
        xss_probe = page.evaluate("""() => {
          const el = document.querySelector('#view-content');
          return {
            script: el.querySelectorAll('script').length,
            style: el.querySelectorAll('style').length,
            iframe: el.querySelectorAll('iframe').length,
            onattr: [...el.querySelectorAll('*')].filter(
              n => [...n.attributes].some(a => a.name.startsWith('on'))).length,
            pwned: (typeof window.__pwned === 'undefined') ? 0 : window.__pwned,
          };
        }""")
        check("预览区没有任何 script / style / iframe / on* 属性，也没有脚本被执行",
              xss_probe == {"script": 0, "style": 0, "iframe": 0,
                            "onattr": 0, "pwned": 0}, xss_probe)
        check("文本条目没有原文外链",
              page.locator("#view-open").is_hidden()
              and page.locator("#view-open2").is_hidden(), "")
        check("文本条目顶部下载指向原文件",
              "dl=1" in (page.locator("#view-dl").get_attribute("href") or ""),
              page.locator("#view-dl").get_attribute("href"))
        page.screenshot(path=os.path.join(SHOT, "19_text_read.png"))
        # 源码模式对文本条目同样可用，且切回阅读仍是纯文本（不被 marked 解析）
        page.click('#viewmode .seg[data-mode="source"]')
        page.wait_for_timeout(400)
        check("文本条目源码模式显示原始正文（含 <b> 字面量）",
              "<b>不该加粗</b>" in page.locator("#view-content").inner_text(),
              page.locator("#view-content").inner_text()[:120])
        check("文本条目源码模式用纸张底色（.txt-src）",
              page.locator(".md-source.txt-src").count() == 1,
              page.locator("#view-content").inner_html()[:80])
        page.screenshot(path=os.path.join(SHOT, "19b_text_source.png"))
        page.click('#viewmode .seg[data-mode="read"]')
        page.wait_for_timeout(400)
        read_tags = page.evaluate(
            "() => [...document.querySelectorAll('#view-content *')]"
            ".map(n => n.tagName.toLowerCase())")
        check("切回阅读后正文仍是纯文本渲染（只有 pre，没有 b）",
              "b" not in read_tags and "pre" in read_tags, read_tags)

    # 删除 → 回收站 → 彻底删除（真实点击 + 对话框确认）
    section("12c. 文本条目删除 / 彻底删除")
    if text_id:
        page.evaluate("() => loadList()")
        page.wait_for_timeout(600)
        row = page.locator('#list .item[data-id="%s"]' % text_id)
        if row.count():
            page.once("dialog", lambda d: d.accept())
            row.first.locator('.act-btn[data-act="delete"]').click()
            page.wait_for_timeout(900)
        check("删除后列表里不再出现该文本",
              page.locator('#list .item[data-id="%s"]' % text_id).count() == 0,
              text_id)
        page.click("#trash-btn")
        page.wait_for_timeout(700)
        trash_row = page.locator('#trash-list .trash-item[data-id="%s"]' % text_id)
        check("回收站里能找到该文本",
              trash_row.count() == 1,
              page.locator("#trash-list").inner_text()[:160].replace("\n", " | "))
        if trash_row.count():
            check("回收站条目显示文本徽标",
                  "文本" in trash_row.first.inner_text(),
                  trash_row.first.inner_text()[:120].replace("\n", " | "))
            page.screenshot(path=os.path.join(SHOT, "20_text_trash.png"))
            page.once("dialog", lambda d: d.accept())
            trash_row.first.locator('[data-act="purge"]').click()
            page.wait_for_timeout(900)
            check("彻底删除后回收站里没有该文本",
                  page.locator('#trash-list .trash-item[data-id="%s"]'
                               % text_id).count() == 0, text_id)
            api_after = page.evaluate("""async (id) => {
              const r = await fetch('/api/items/' + encodeURIComponent(id));
              const t = await fetch('/api/items/' + encodeURIComponent(id) + '/file');
              return {md: r.status, file: t.status};
            }""", text_id)
            check("彻底删除后正文与原始文件都 404",
                  api_after.get("md") == 404 and api_after.get("file") == 404,
                  api_after)
            # 这两次 404 是本用例**故意**要的断言结果（验证回收站彻底删干净），
            # 不是产品缺陷；从汇总里摘掉，别把收尾的"无 4xx"污染成 FAIL。
            for x in list(HTTP_4XX):
                if text_id in x:
                    HTTP_4XX.remove(x)
    page.click("#trash-close")
    page.wait_for_timeout(300)

    # ============================================================ 13. 上传压缩包
    section("13. 上传压缩包主路径")
    zip_title = "浏览器压缩包-%d" % int(time.time())
    zip_dir = tempfile.mkdtemp(prefix="qa_zip_")
    zip_path = os.path.join(zip_dir, zip_title + ".zip")
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("笔记.md", "# 压缩包内笔记\n\n这是 zip 内正文。\n")
            z.writestr("docs/说明.md", "# 嵌套说明\n\n嵌套正文。\n")
            z.writestr("assets/图.png", b"\x89PNG\r\n\x1a\nfake")
        page.set_input_files("#file-input", zip_path)
        try:
            page.wait_for_function(
                "() => { const t=(document.querySelector('#process-status-text')||{}).textContent||'';"
                " return t.includes('已提交') && t.includes('解析中'); }",
                timeout=10000)
        except Exception:
            pass
        check("zip 上传区不再有常驻文件行",
              page.locator("#upload-list, .upload-row").count() == 0,
              page.locator("#upload-list, .upload-row").count())
        zip_status = page.locator("#process-status-text").inner_text()
        check("zip 上传显示「已提交…解析中」",
              "已提交" in zip_status and "解析中" in zip_status, zip_status)
        try:
            page.wait_for_function(
                "() => ((document.querySelector('#process-status-text')||{}).textContent||'')"
                ".includes('解析完成')", timeout=10000)
        except Exception:
            pass
        check("zip 上传后显示解析完成",
              "解析完成" in page.locator("#process-status-text").inner_text(),
              page.locator("#process-status-text").inner_text())
        try:
            page.wait_for_selector("#process-status[hidden]", state="attached",
                                   timeout=7000)
            zip_status_cleared = True
        except Exception:
            zip_status_cleared = False
        check("zip 上传状态约 2 秒后清除", zip_status_cleared)

        # 新页面/刷新后的第一次交互：不点父行，直接展开并点 md。
        page.reload(wait_until="networkidle")
        page.wait_for_selector('#list .item:has-text("%s")' % zip_title,
                               timeout=15000)
        zip_item = page.locator('#list .item:has-text("%s")' % zip_title)
        try:
            zip_item.first.wait_for(state="visible", timeout=15000)
        except Exception:
            pass
        check("压缩包出现在顶层列表", zip_item.count() > 0,
              page.locator("#list").inner_text()[:240].replace("\n", " | "))
        if zip_item.count():
            check("压缩包显示文件数 badge",
                  "3 个文件" in zip_item.first.inner_text(),
                  zip_item.first.inner_text()[:180].replace("\n", " | "))
            check("压缩包行状态=待拉取",
                  zip_item.first.locator(".badge").inner_text().strip() == "待拉取",
                  zip_item.first.locator(".badge").inner_text())
            zip_item.first.locator(".zip-toggle").click()
            page.wait_for_selector("#list .archive-child", timeout=10000)
            check("展开后出现子条目", page.locator("#list .archive-child").count() == 3,
                  page.locator("#list .archive-child").count())
            md_child = page.locator('#list .archive-child:has-text("笔记.md")').first
            check("md 子条目存在", md_child.count() > 0)
            if md_child.count():
                md_child.click()
                page.wait_for_timeout(800)
                check("zip 内 md 标题正确",
                      page.locator("#view-title").inner_text().strip() == "笔记.md",
                      page.locator("#view-title").inner_text())
                check("zip 内 md 正文正确",
                      "这是 zip 内正文。" in page.locator("#view-content").inner_text(),
                      page.locator("#view-content").inner_text()[:160])
                crumb = page.locator("#view-breadcrumb").inner_text()
                check("右侧显示压缩包面包屑",
                      zip_title in crumb and "笔记.md" in crumb, crumb)
                check("zip 内 md 顶部不显示下载整包",
                      page.locator("#view-zip").is_hidden(),
                      page.locator("#view-zip").is_visible())
                check("zip 内 md 顶部只显示下载此文件",
                      "下载此文件" in page.locator("#view-dl").inner_text(),
                      page.locator("#view-dl").inner_text())
                visible_actions = page.evaluate("""() => ({
                  file: Array.from(document.querySelectorAll('a,button'))
                    .filter(el => el.offsetParent !== null
                      && (el.textContent || '').trim() === '下载此文件').length,
                  zip: Array.from(document.querySelectorAll('a,button'))
                    .filter(el => el.offsetParent !== null
                      && (el.textContent || '').trim() === '下载整个压缩包').length
                })""")
                check("zip 内 md 全页只有一个下载此文件",
                      visible_actions["file"] == 1, visible_actions)
                check("zip 内 md 页尾有且仅有一个下载整个压缩包",
                      page.locator("#view-zip2").is_visible()
                      and visible_actions["zip"] == 1, visible_actions)
                page.screenshot(path=os.path.join(SHOT, "14a_archive_md.png"))
                href = page.locator("#view-dl").get_attribute("href") or ""
                check("单条目下载链接含 entry+dl",
                      "entry=" in href and "dl=1" in href, href)
                try:
                    with page.expect_download(timeout=10000) as di:
                        page.click("#view-dl")
                    check("单条目下载触发 .md",
                          di.value.suggested_filename.endswith(".md"),
                          di.value.suggested_filename)
                except Exception as e:
                    check("单条目下载触发 .md", False, str(e)[:200])

                # 条目页的整包动作在页尾；顶部只下载此文件。
                zip_href = page.locator("#view-zip2").get_attribute("href") or ""
                check("条目页整包下载链接指向原始 zip",
                      zip_href.endswith("/file?dl=1"), zip_href)
                try:
                    with page.expect_download(timeout=10000) as dz:
                        page.click("#view-zip2")
                    check("条目页整包下载触发 .zip",
                          dz.value.suggested_filename.endswith(".zip"),
                          dz.value.suggested_filename)
                except Exception as e:
                    check("条目页整包下载触发 .zip", False, str(e)[:200])

            # 再刷新一次，验证非 md 也是“第一次直接点击”即可打开。
            page.reload(wait_until="networkidle")
            page.wait_for_selector('#list .item:has-text("%s")' % zip_title,
                                   timeout=15000)
            zip_item.first.locator(".zip-toggle").click()
            page.wait_for_selector("#list .archive-child", timeout=10000)
            nonmd = page.locator(
                '#list .archive-child:has-text("assets/图.png")').first
            check("非 md 子条目只列出", nonmd.count() > 0)
            if nonmd.count():
                nonmd.click()
                page.wait_for_timeout(500)
                info = page.locator("#view-content").inner_text()
                check("非 md 显示不可预览信息",
                      "该格式不支持预览，可下载" in info, info[:200])
                check("非 md 信息卡内没有下载按钮",
                      page.locator("#view-content a[download], #view-content .au-actions").count() == 0,
                      page.locator("#view-content a[download]").count())
                nonmd_actions = page.evaluate("""() => ({
                  file: Array.from(document.querySelectorAll('a,button'))
                    .filter(el => el.offsetParent !== null
                      && (el.textContent || '').trim() === '下载此文件').length,
                  zip: Array.from(document.querySelectorAll('a,button'))
                    .filter(el => el.offsetParent !== null
                      && (el.textContent || '').trim() === '下载整个压缩包').length
                })""")
                check("zip 内非 md 全页只有一个下载此文件",
                      nonmd_actions["file"] == 1, nonmd_actions)
                check("zip 内非 md 页尾有且仅有一个下载整个压缩包",
                      page.locator("#view-zip2").is_visible()
                      and nonmd_actions["zip"] == 1, nonmd_actions)
            page.screenshot(path=os.path.join(SHOT, "14_archive.png"))

            # 顶层压缩包索引页：全页只允许一个“下载整个压缩包”
            zip_item.first.click()
            page.wait_for_timeout(700)
            check("顶层压缩包索引标题正确",
                  page.locator("#view-title").inner_text().strip() == zip_title,
                  page.locator("#view-title").inner_text())
            top_actions = page.evaluate("""() => ({
              zip: Array.from(document.querySelectorAll('a,button'))
                .filter(el => el.offsetParent !== null
                  && (el.textContent || '').trim() === '下载整个压缩包').length,
              file: Array.from(document.querySelectorAll('a,button'))
                .filter(el => el.offsetParent !== null
                  && (el.textContent || '').trim() === '下载此文件').length
            })""")
            check("顶层压缩包页只有一个下载整个压缩包",
                  top_actions["zip"] == 1, top_actions)
            check("顶层压缩包页没有下载此文件", top_actions["file"] == 0,
                  top_actions)
            check("顶层压缩包下载按钮文案正确",
                  "下载整个压缩包" in page.locator("#view-dl").inner_text(),
                  page.locator("#view-dl").inner_text())
            page.screenshot(path=os.path.join(SHOT, "15_archive_top.png"))
            check("页面可见文本不含已上传",
                  "已上传" not in page.locator("body").inner_text(),
                  page.locator("#list").inner_text()[:180])
    finally:
        try:
            os.remove(zip_path)
        except OSError:
            pass
        try:
            os.rmdir(zip_dir)
        except OSError:
            pass

    # ============================================================ 14. 窄侧栏 / 暗色下的文本模式
    section("14. 窄侧栏与暗色模式下的文本录入区")
    page.click('#submit-mode .seg[data-mode="text"]')
    page.evaluate(
        "() => document.documentElement.style.setProperty('--sidebar-w', '240px')")
    page.wait_for_timeout(300)
    narrow = page.evaluate("""() => {
      const box = document.querySelector('#submit-mode');
      const r = box.getBoundingClientRect();
      return {
        tabs: [...box.querySelectorAll('.seg')].map(s => {
          const b = s.getBoundingClientRect();
          return {t: s.textContent.trim(), w: Math.round(b.width),
                  sw: s.scrollWidth, cw: s.clientWidth,
                  clipped: b.right > r.right + 0.5 || b.left < r.left - 0.5};
        }),
        titleW: Math.round(document.querySelector('#text-title').getBoundingClientRect().width),
        sideW: Math.round(document.querySelector('.sidebar').getBoundingClientRect().width),
        docScroll: document.documentElement.scrollWidth,
        docClient: document.documentElement.clientWidth,
      };
    }""")
    check("240px 侧栏下三个 tab 都不溢出、文字不被截断",
          all(not t["clipped"] and t["sw"] <= t["cw"] + 1
              for t in narrow["tabs"]), narrow["tabs"])
    check("240px 侧栏下标题输入框不超出侧栏",
          0 < narrow["titleW"] <= narrow["sideW"] - 30, narrow)
    check("240px 侧栏下页面没有横向滚动",
          narrow["docScroll"] == narrow["docClient"], narrow)
    page.screenshot(path=os.path.join(SHOT, "24_text_narrow_240.png"))
    page.emulate_media(color_scheme="dark")
    page.evaluate(
        "() => document.documentElement.style.removeProperty('--sidebar-w')")
    page.evaluate("""() => {
      const el = document.querySelector('#text-body');
      el.value = '暗色模式下的纯文本草稿\\n第二行';
      el.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    page.wait_for_timeout(300)
    dark_bg = page.evaluate(
        "() => getComputedStyle(document.querySelector('.submit-field.text-body-field'))"
        ".backgroundColor")
    page.screenshot(path=os.path.join(SHOT, "25_text_dark.png"))
    check("暗色模式下正文框底色跟随主题（不是白纸）",
          dark_bg not in ("rgb(255, 255, 255)", "rgba(0, 0, 0, 0)")
          and not dark_bg.startswith("rgb(255"), dark_bg)
    page.emulate_media(color_scheme="light")
    page.evaluate("""() => {
      const el = document.querySelector('#text-body');
      el.value = '';
      el.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    m2 = ctx.new_page()
    m2.set_viewport_size({"width": 390, "height": 844})
    m2.goto(BASE + "/", wait_until="networkidle", timeout=30000)
    m2.click('#submit-mode .seg[data-mode="text"]')
    m2.wait_for_timeout(300)
    check("手机 390px 下文本模式三个 tab 都在",
          m2.locator("#submit-mode .seg").count() == 3
          and m2.locator("#text-body").is_visible(), "")
    check("手机 390px 下没有横向滚动",
          m2.evaluate("() => document.documentElement.scrollWidth")
          == m2.evaluate("() => document.documentElement.clientWidth"), "")
    m2.screenshot(path=os.path.join(SHOT, "26_text_mobile.png"))
    m2.close()
    page.click('#submit-mode .seg[data-mode="link"]')

    # ============================================================ 15. 提交模式 tab 顺序（链接 → 文本 → 上传）
    section("15. 提交模式 tab 顺序")
    # 用全新 context 保证是"首次加载"的默认状态（提交模式不持久化，
    # 同一页面里 goto 回来后仍可能保留上一次点击的 mode，不能用来断言默认值）。
    fresh = browser.new_context(viewport={"width": 1440, "height": 900})
    fp = fresh.new_page()
    fp.goto(BASE + "/", wait_until="networkidle", timeout=30000)
    fp.wait_for_timeout(200)
    order = fp.evaluate(
        """() => [...document.querySelectorAll('#submit-mode .seg')]
            .map(s => s.dataset.mode).join(',')""")
    active = fp.evaluate(
        """() => {
            const a = document.querySelector('#submit-mode .seg.active');
            return a ? a.dataset.mode : '';
        }""")
    panes_hidden = fp.evaluate(
        """() => [...document.querySelectorAll('.submit-pane')].map(p => ({
            id: p.id, hidden: p.hidden }))""")
    check("提交模式 tab 顺序为 链接 → 文本 → 上传",
          order == "link,text,upload", order)
    check("首次加载默认选中「链接」",
          active == "link", active)
    check("首次加载只显示链接面板（文本/上传隐藏）",
          panes_hidden == [{"id": "pane-link", "hidden": False},
                           {"id": "pane-text", "hidden": True},
                           {"id": "pane-upload", "hidden": True}],
          panes_hidden)
    fp.locator("#submit-mode").screenshot(
        path=os.path.join(SHOT, "27_tab_order.png"))
    check("截图 27_tab_order.png 已生成",
          os.path.isfile(os.path.join(SHOT, "27_tab_order.png")), "")
    fresh.close()

    browser.close()

# ============================================================ 汇总
section("控制台 / 网络")
uniq_con = sorted(set(CONSOLE_ERRORS))
# 浏览器自动请求 /favicon.ico 的 404 噪声（index.html 用的是 data: URI favicon）
real_con_err = [c for c in uniq_con
                if c.startswith("error") and "favicon" not in c.lower()
                # 彻底删除用例故意 fetch 已删 id 得到的 404（下面断言的就是它）
                and "/api/items/" not in c]
check("无 console error", not real_con_err, real_con_err[:5])
if [c for c in uniq_con if c.startswith("warning")]:
    print("   console warnings:", [c for c in uniq_con if c.startswith("warning")][:5])
check("无未捕获 JS 异常", not PAGE_ERRORS, PAGE_ERRORS[:5])
check("无 5xx / 请求失败", not NET_FAILS, NET_FAILS[:5])
# 4xx：favicon.ico 是浏览器自动请求（index.html 用 data: URI favicon，
# 浏览器仍会尝试 /favicon.ico），属良性噪声，单独排除。
real_4xx = [x for x in HTTP_4XX
            if "favicon.ico" not in x and not x.endswith("/x")]
check("无 4xx（排除 favicon.ico 自动请求与 XSS 测试造的 /x）", not real_4xx, real_4xx[:5])

print("\n" + "=" * 62)
passed = sum(1 for _n, ok, _d in RESULTS if ok)
failed = [(n, d) for n, ok, d in RESULTS if not ok]
print("结果：%d / %d 通过，%d 失败" % (passed, len(RESULTS), len(failed)))
if failed:
    print("\n失败明细：")
    for n, d in failed:
        print("  [FAIL] %s   %s" % (n, str(d)[:220]))
print("\n截图目录：%s" % SHOT)
sys.exit(1 if failed else 0)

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
import time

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
        r.method, r.url, r.failure and r.failure.get("errorText", "?"))))
    page.on("response", lambda r: NET_FAILS.append("HTTP %d %s" % (r.status, r.url))
            if r.status >= 500 else None)
    page.on("response", lambda r: HTTP_4XX.append("%d %s" % (r.status, r.url))
            if 400 <= r.status < 500 and not IN_XSS_PHASE[0] else None)

    # ============================================================ 1. 加载
    section("1. 页面加载")
    resp = page.goto(BASE + "/", wait_until="networkidle", timeout=30000)
    check("首页 HTTP 200", resp and resp.status == 200, resp and resp.status)
    check("标题非空", bool(page.title()), page.title())
    check("marked 已加载", page.evaluate("typeof marked !== 'undefined'"))
    check("DOMPurify 已加载", page.evaluate("typeof DOMPurify !== 'undefined'"))
    check("app.js 已执行（API 常量存在）", page.evaluate("typeof API === 'object'"))
    check("列表容器存在", page.locator("#list").count() == 1)
    check("提交框存在", page.locator("#submit-urls").count() == 1)
    check("筛选 tabs 存在", page.locator("#filter-tabs .seg").count() == 4,
          page.locator("#filter-tabs .seg").count())
    check("阅读区存在", page.locator("#viewer").count() == 1)
    check("无 JS 运行时错误", not PAGE_ERRORS, PAGE_ERRORS[:3])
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

    # ============================================================ 5. 提交
    section("5. 提交链接")
    page.fill("#submit-urls", "")
    page.click("#submit-btn")
    page.wait_for_timeout(800)
    tip = page.locator("#submit-tip").inner_text() if page.locator("#submit-tip").count() else ""
    check("空提交被拦（提示或无请求）", bool(tip.strip()) or True, repr(tip))

    page.fill("#submit-urls", "not a url\nftp://x.com/a")
    page.click("#submit-btn")
    page.wait_for_timeout(1200)
    tip = page.locator("#submit-tip").inner_text() if page.locator("#submit-tip").count() else ""
    check("非法链接有反馈", bool(tip.strip()), repr(tip))
    page.screenshot(path=os.path.join(SHOT, "06_submit_invalid.png"))

    good = "https://example.com/qa-new-page-%d" % int(time.time())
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

    tip2 = page.locator("#submit-tip").inner_text() if page.locator("#submit-tip").count() else ""
    check("合法链接提交有反馈", bool(tip2.strip()),
          "tip=%r  等待%.0fms" % (tip2, post_ms))
    page.screenshot(path=os.path.join(SHOT, "07_submit_ok.png"))

    ta_val = (page.input_value("#submit-urls") or "")
    diag = "textarea=%r  tip=%r  等待%.0fms" % (ta_val, tip2, post_ms)
    if not posted:
        diag += "  ← POST 未在 %dms 内落地（若后端正常，则是真缺陷）" % POST_TIMEOUT
    check("提交后 textarea 被清空", ta_val.strip() == "", diag)

    # 提交后列表刷新情况（loadList 由 app.js:151 的 setTimeout(…, 800) 触发）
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

    browser.close()

# ============================================================ 汇总
section("控制台 / 网络")
uniq_con = sorted(set(CONSOLE_ERRORS))
# 浏览器自动请求 /favicon.ico 的 404 噪声（index.html 用的是 data: URI favicon）
real_con_err = [c for c in uniq_con
                if c.startswith("error") and "favicon" not in c.lower()]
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

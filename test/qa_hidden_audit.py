# -*- coding: utf-8 -*-
"""系统性排查：静态页里所有依赖 HTML `hidden` 属性的元素，
逐一检查其 CSS 是否设了 `display`（会盖掉 UA 的 [hidden]{display:none}）。

这是 BUG-3 的通用化版本：不止 #viewer-empty，
凡是「JS 用 .hidden 切换 + CSS 设了 display」的元素都有同样的隐患。

只读分析，不修改任何业务代码。
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HTML = os.path.join(ROOT, "static", "index.html")
CSS = os.path.join(ROOT, "static", "app.css")
JS = os.path.join(ROOT, "static", "app.js")

# 可选参数：指定被审计的 CSS 文件（用于验证脚本本身能不能真的检出回归）
if len(sys.argv) > 1:
    CSS = sys.argv[1]
    print("（审计目标 CSS: %s）\n" % CSS)

html = open(HTML, encoding="utf-8").read()
css_raw = open(CSS, encoding="utf-8").read()
js = open(JS, encoding="utf-8").read()

# CSS 注释里含 { }，不处理会破坏规则解析（曾导致误判「无风险」）。
# 把注释内容替换成等长空格（保留换行），字符偏移不变 → 行号依然准确。
css = re.sub(r"/\*.*?\*/",
             lambda m: re.sub(r"[^\n]", " ", m.group(0)),
             css_raw, flags=re.S)

# ---------- 1. index.html 里带 hidden 属性的元素 ----------
print("=" * 74)
print("【1】index.html 中带 hidden 属性的元素")
print("=" * 74)
hidden_ids = []
for m in re.finditer(r'<([a-zA-Z][\w-]*)\b([^>]*\bhidden\b[^>]*)>', html):
    tag, attrs = m.group(1), m.group(2)
    idm = re.search(r'\bid\s*=\s*"([^"]+)"', attrs)
    clm = re.search(r'\bclass\s*=\s*"([^"]+)"', attrs)
    eid = idm.group(1) if idm else None
    ecls = clm.group(1) if clm else ""
    hidden_ids.append((eid, ecls, tag))
    print("  <%s id=%-16s class=%-24s hidden>" % (tag, eid or "-", ecls or "-"))

# ---------- 2. app.js 里用 .hidden 切换的元素 ----------
print()
print("=" * 74)
print("【2】app.js 中通过 .hidden 属性做显隐切换的元素")
print("=" * 74)
js_hidden = set()
for m in re.finditer(r'\$\("#([\w-]+)"\)\.hidden\s*=\s*(true|false)', js):
    js_hidden.add(m.group(1))
    print("  app.js: $('#%s').hidden = %s" % (m.group(1), m.group(2)))
for m in re.finditer(r'\$\$\("#([\w-]+)"\)\.hidden\s*=\s*(true|false)', js):
    js_hidden.add(m.group(1))
    print("  app.js: $$('#%s').hidden = %s" % (m.group(1), m.group(2)))
# 变量形式
for m in re.finditer(r'(\w+)\.hidden\s*=\s*(true|false)', js):
    if m.group(1) not in ("hidden",):
        js_hidden.add(m.group(1))
        print("  app.js: %s.hidden = %s   (变量形式)" % (m.group(1), m.group(2)))

# ---------- 3. 从 CSS 里抽出每个选择器的 display 规则 ----------
print()
print("=" * 74)
print("【3】app.css 中带 display 的规则")
print("=" * 74)
css_rules = []          # (selector, display_value, line_no)

# 这个 app.css 是「选择器 { 声明行 \n ... }」的缩进风格，
# 用简单的括号配对扫描比正则稳。
i = 0
n = len(css)
while i < n:
    j = css.find("{", i)
    if j < 0:
        break
    sel = css[i:j].strip()
    # 找配对的 }
    depth = 1
    k = j + 1
    while k < n and depth > 0:
        if css[k] == "{":
            depth += 1
        elif css[k] == "}":
            depth -= 1
        k += 1
    body = css[j + 1:k - 1]
    line = css[:i].count("\n") + 1
    if sel.startswith("@"):
        # @media / @supports 等：递归解析里面的规则，
        # 不能把嵌套规则的 display 归到 @ 选择器上（会误报）。
        inner = body
        p = 0
        while True:
            q = inner.find("{", p)
            if q < 0:
                break
            isel = inner[p:q].strip()
            d2 = 1
            r = q + 1
            while r < len(inner) and d2 > 0:
                if inner[r] == "{":
                    d2 += 1
                elif inner[r] == "}":
                    d2 -= 1
                r += 1
            ibody = inner[q + 1:r - 1]
            idm = re.search(r'(?<![\w-])display\s*:\s*([^;}\n]+)', ibody)
            if idm:
                iline = css[:i].count("\n") + inner[:p].count("\n") + 1
                css_rules.append((isel, idm.group(1).strip(), iline))
            p = r
        i = k
        continue
    dm = re.search(r'(?<![\w-])display\s*:\s*([^;}\n]+)', body)
    if dm:
        css_rules.append((sel, dm.group(1).strip(), line))
    i = k

print("  解析到 %d 条带 display 的规则" % len(css_rules))


def classes_of(cls):
    return [c for c in (cls or "").split() if c]


def matches(sel, eid, ecls):
    """粗粒度判断选择器是否命中该元素（只看最后一段复合选择器）。"""
    for p in [s.strip() for s in sel.split(",")]:
        if not p:
            continue
        # 伪类/伪元素/属性选择器先去掉
        p = re.sub(r'::?[a-zA-Z-]+(\([^)]*\))?', '', p)
        p = re.sub(r'\[[^\]]*\]', '', p).strip()
        toks = p.split()
        if not toks:
            continue
        simple = toks[-1]
        if simple == "*":
            return True
        # 关键：必须识别前导的 . / #，否则类/ id 选择器永远匹配不上
        if simple.startswith("."):
            if simple[1:] and simple[1:] in classes_of(ecls):
                return True
        elif simple.startswith("#"):
            if eid and simple[1:] == eid:
                return True
        elif simple in ("html", "body"):
            return True
    return False


print()
print("=" * 74)
print("【4】风险判定：JS 用 hidden 切换 + CSS 设了 display → 隐患元素")
print("=" * 74)

# 收集「候选元素」：既在 JS 里被 .hidden 切换的，也在 index.html 里带 hidden 的。
# 注意：#viewer-empty / #view-open 等在 HTML 里**没有**初始 hidden 属性，
# 是 JS 运行时才加的，所以必须靠 JS 侧反查 class/id，不能只看 HTML。
candidates = []
seen_c = set()


def add_cand(eid, ecls):
    key = (eid, ecls)
    if key in seen_c:
        return
    seen_c.add(key)
    candidates.append((eid, ecls))


# (a) HTML 里带 hidden 属性的
for eid, ecls, tag in hidden_ids:
    add_cand(eid, ecls)

# (b) JS 里 .hidden = true/false 的 → 到 HTML 里反查 class
#     先建立「变量名 -> 真实 id」映射： const open = $("#view-open");
var_to_id = {}
for m in re.finditer(r'(?:const|let|var)\s+(\w+)\s*=\s*\$\(\s*"#([\w-]+)"\s*\)', js):
    var_to_id[m.group(1)] = m.group(2)

for name in sorted(js_hidden):
    if name in ("hidden",):
        continue
    real_id = var_to_id.get(name, name)   # open -> view-open
    m = re.search(r'<([a-zA-Z][\w-]*)\b[^>]*\bid\s*=\s*"%s"[^>]*>' % re.escape(real_id),
                  html)
    ecls = ""
    if m:
        cm = re.search(r'\bclass\s*=\s*"([^"]*)"', m.group(0))
        if cm:
            ecls = cm.group(1)
    add_cand(real_id, ecls)

risky = []
for eid, ecls in candidates:
    for sel, disp, line in css_rules:
        if matches(sel, eid, ecls) and disp not in ("none",):
            risky.append((eid, ecls, sel, disp, line))
            break

print()
print("  候选元素 %d 个，逐个查 CSS display 冲突：" % len(candidates))
for eid, ecls in candidates:
    print("    #%-18s class=%s" % (eid or "-", ecls or "-"))

# ---------- 5. 是否已有全局兜底规则 ----------
print()
print("=" * 74)
print("【5】现有的 [hidden] 兜底规则")
print("=" * 74)
fallback_rules = []
for m in re.finditer(r'([^{}]*\[hidden\][^{}]*)\{([^{}]*)\}', css):
    line = css[:m.start()].count("\n") + 1
    fallback_rules.append((m.group(1).strip(), m.group(2).strip(), line))
    print("  app.css:%d  %s { %s }" % (line, m.group(1).strip(), m.group(2).strip()))
if not fallback_rules:
    print("  （无）")

# 判断是否存在「覆盖全部元素」的全局兜底：选择器就是裸 [hidden]（不限定别的类/id）
global_fallback = False
for sel, body, line in fallback_rules:
    s = sel.strip()
    if re.fullmatch(r"\s*\[hidden\]\s*", s) and \
            re.search(r"display\s*:\s*none\s*!important", body):
        global_fallback = True
        print("  → 存在全局兜底 [hidden]{display:none !important}（app.css:%d）" % line)
        break
print()
print("=" * 74)
print("【6】结论")
print("=" * 74)
total = len(risky)
if total == 0:
    print("  ✔ 没有同类隐患")
elif global_fallback:
    print("  ✔ 检测到 %d 个 display 冲突元素，但全局兜底 [hidden]{display:none !important}"
          % total)
    print("    已把它们全部兜住（hidden=true 时 display 恒为 none）→ 无实际风险")
    for eid, ecls, sel, disp, line in risky:
        print("    #%-18s class=%-22s CSS:%-24s display:%-8s (app.css:%d)"
              % (eid or "-", ecls or "-", sel, disp, line))
else:
    print("  ⚠ 共 %d 个隐患元素（无全局兜底！）：" % total)
    for eid, ecls, sel, disp, line in risky:
        print("    #%-18s class=%-22s CSS:%-24s display:%-8s (app.css:%d)"
              % (eid or "-", ecls or "-", sel, disp, line))

# -*- coding: utf-8 -*-
"""验证 qa_hidden_audit.py 本身有效：造一份「修之前」的 CSS（删掉全局兜底），
审计脚本必须能检出 4 个隐患元素；再对当前已修的 CSS 跑，必须检出 0 个。

这是审计脚本的自检 —— 一个永远报「无风险」的测试等于没有测试。
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CURRENT = os.path.join(ROOT, "static", "app.css")
AUDIT = os.path.join(HERE, "qa_hidden_audit.py")

css = open(CURRENT, encoding="utf-8").read()

# 还原成「修之前」的样子：删掉全局 [hidden]{display:none !important} 兜底
before = re.sub(r"\n[^\n]*\[hidden\]\s*\{\s*display\s*:\s*none\s*!important\s*\}\s*\n",
                "\n", css)
if before == css:
    # 兜底规则形式不同，再试宽松一点
    before = re.sub(r"\n[^\n]*\[hidden\][^{]*\{[^}]*\}\s*\n", "\n", css)

TMP = tempfile.mkdtemp(prefix="idea_audit_")
PRE = os.path.join(TMP, "app_before.css")
with open(PRE, "w", encoding="utf-8") as f:
    f.write(before)

print("=" * 70)
print("【自检 1】对「修之前」的 CSS（无全局兜底）跑审计")
print("=" * 70)
r = subprocess.run([sys.executable, AUDIT, PRE],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
out = r.stdout or ""
for line in out.splitlines():
    if line.strip().startswith(("⚠", "✔", "#", "app.css:", "  解析到")):
        print("  " + line.rstrip())
m = re.search(r"共 (\d+) 个隐患元素", out)
n_before = int(m.group(1)) if m else -1
print("\n  检出隐患元素数:", n_before)

print()
print("=" * 70)
print("【自检 2】对当前 CSS（已修）跑审计")
print("=" * 70)
r2 = subprocess.run([sys.executable, AUDIT],
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
out2 = r2.stdout or ""
m2 = re.search(r"共 (\d+) 个隐患元素", out2)
n_after = int(m2.group(1)) if m2 else 0
print("  检出隐患元素数:", n_after)
for line in out2.splitlines():
    if "隐患元素" in line or "没有同类隐患" in line:
        print("  " + line.rstrip())

print()
print("=" * 70)
print("【结论】")
print("=" * 70)
ok = True

# 自检 1：修前状态 → 必须报「有隐患且无兜底」
if "没有同类隐患" in out:
    print("  ✘ 自检失败：审计脚本对「修之前」的 CSS 竟然报「无隐患」")
    ok = False
elif n_before < 4:
    print("  ✘ 自检失败：审计脚本对「修之前」的 CSS 只检出 %d 个隐患（应 >= 4）" % n_before)
    print("     → 脚本本身失效，结论不可信")
    ok = False
elif "无全局兜底" not in out:
    print("  ✘ 自检失败：修前状态应报「无全局兜底」，实际输出没有这句")
    ok = False
else:
    print("  ✔ 审计脚本能检出修前状态下的 %d 个隐患元素，且正确指出无全局兜底"
          % n_before)

# 自检 2：当前状态 → 必须报「已被兜底 / 无隐患」
if n_after == 0 and "没有同类隐患" in out2:
    print("  ✔ 当前 CSS 的隐患已被全局兜底全部覆盖")
elif "已把它们全部兜住" in out2:
    print("  ✔ 当前 CSS 的隐患已被全局兜底全部覆盖（%d 个冲突元素）" % n_after)
else:
    print("  ✘ 当前 CSS 仍存在未被兜底的隐患（%d 个）" % n_after)
    ok = False

# 确认兜底规则确实存在
flat = re.sub(r"\s+", "", css)
if "[hidden]{display:none!important}" in flat:
    print("  ✔ app.css 里存在全局兜底 [hidden]{display:none !important}")
else:
    print("  ✘ app.css 里找不到全局兜底规则")
    ok = False

shutil.rmtree(TMP, ignore_errors=True)
print("\n结果:", "全部通过" if ok else "*** 未通过 ***")
sys.exit(0 if ok else 1)

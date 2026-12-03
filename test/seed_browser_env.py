# -*- coding: utf-8 -*-
"""重置浏览器测试环境的种子数据（每次跑 E2E 前调用，保证基线干净）。

用法：
    python test/seed_browser_env.py --reset
"""
import datetime
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TMP = os.path.join(HERE, ".browser_env")
os.environ["IDEA_CONFIG"] = os.path.join(TMP, "config.ini")

from app.config import get_config  # noqa: E402
from app import frontmatter  # noqa: E402

cfg = get_config()
cfg.ensure_dirs()

RESET = "--reset" in sys.argv
if RESET:
    # 清掉 done/failed/queue/logs（保留 config.ini）
    for d in (cfg.done_dir, cfg.failed_dir, cfg.queue_dir):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
    cfg.ensure_dirs()
    print("已重置:", cfg.done_dir, cfg.failed_dir, cfg.queue_dir)

BODY = """# 示例文章标题

这是一篇用来测试的示例文章，正文超过一百个字符，这样 tagger 和 min_content_chars
都不会拦它。第二段再补一些内容，包括 **加粗**、`代码`、[链接](https://example.com)
以及列表：

- 第一项
- 第二项
- 第三项

## 二级标题

代码块：

```python
def hello():
    print("hello world")
```

> 引用块：测试 markdown 渲染是否正常。

结尾段落。
"""

BODY_AI = """# AI 对话测试

**用户**：帮我写一个快速排序

**助手**：

```python
def quicksort(arr):
    if len(arr) <= 1:
        return arr
    pivot = arr[0]
    left = [x for x in arr[1:] if x < pivot]
    right = [x for x in arr[1:] if x >= pivot]
    return quicksort(left) + [pivot] + quicksort(right)
```

以上就是快速排序的实现，时间复杂度平均 O(n log n)。
"""

now = datetime.datetime.now().astimezone().replace(microsecond=0)


def w(directory, id_, fm, body):
    p = os.path.join(directory, "%s.md" % id_)
    with open(p, "w", encoding="utf-8") as f:
        f.write(frontmatter.compose(fm, body))
    return p


items = [
    ("20261201-090000-aa01", "豆包对话：快速排序怎么写", "https://www.doubao.com/share/abc",
     "doubao.com", ["AI"], "fetch:doubao", BODY_AI, False),
    ("20261201-100000-bb02", "FastAPI 官方文档：中间件", "https://fastapi.tiangolo.com/tutorial/middleware/",
     "fastapi.tiangolo.com", ["编程"], "fetch:trafilatura", BODY, False),
    ("20261202-110000-cc03", "CSS Grid 布局完整指南", "https://css-tricks.com/snippets/css/complete-guide-grid/",
     "css-tricks.com", ["前端", "设计"], "fetch:trafilatura", BODY, False),
    ("20261202-113000-dd04", "旧的已拉走条目", "https://example.com/old",
     "example.com", ["生活"], "fetch:trafilatura", BODY, True),
]
for id_, title, src, dom, tags, engine, body, pulled in items:
    fm = {"id": id_, "title": title, "source": src, "domain": dom,
          "created": now.isoformat(), "tags": tags, "tags_manual": False,
          "engine": engine, "words": len(body), "sha256": "0" * 64}
    w(cfg.done_dir, id_, fm, body)
    if pulled:
        open(os.path.join(cfg.done_dir, "%s.pulled" % id_), "w").close()

# 一条失败条目
fmid = "20261202-120000-ee05"
fm = {"id": fmid, "title": "抓取失败", "source": "https://dead.example.net/x",
      "domain": "dead.example.net", "created": now.isoformat(), "tags": [],
      "tags_manual": False, "engine": "failed:gone", "words": 0, "sha256": "x"}
w(cfg.failed_dir, fmid, fm,
  "# 抓取失败\n\n**原因**：gone（页面被删除）\n**原始地址**：https://dead.example.net/x\n")

# 一条 queue 条目
qid = "20261202-123000-ff06"
with open(os.path.join(cfg.queue_dir, "%s.url" % qid), "w", encoding="utf-8") as f:
    f.write("https://pending.example.org/article")

print("done:", sorted(os.listdir(cfg.done_dir)))
print("failed:", sorted(os.listdir(cfg.failed_dir)))
print("queue:", sorted(os.listdir(cfg.queue_dir)))

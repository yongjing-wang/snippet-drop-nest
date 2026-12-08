# -*- coding: utf-8 -*-
"""核对落盘文件的字节级格式：front-matter / _index.tsv / gone 日志 / md 正文。"""
import io
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="idea_fmt_")
CFG = os.path.join(TMP, "config.ini")
with open(CFG, "w", encoding="utf-8") as f:
    f.write("""[site]
domain = x
base_url = https://x
[auth]
username = u
password = p
[server]
host = 127.0.0.1
port = 8000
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
[worker]
poll_interval = 3
""" % (os.path.join(TMP, "data").replace("\\", "/"),
       os.path.join(ROOT, "static").replace("\\", "/"),
       os.path.join(TMP, "logs").replace("\\", "/"),
       os.path.join(ROOT, "app", "tagwords.txt").replace("\\", "/")))
os.environ["IDEA_CONFIG"] = CFG

from app import frontmatter, store                 # noqa: E402
from app.config import get_config                  # noqa: E402

cfg = get_config()
cfg.ensure_dirs()

R = []


def check(name, cond, detail=""):
    R.append((name, bool(cond), str(detail)[:300]))


# ---------- 1) front-matter 格式 ----------
md = frontmatter.build_frontmatter({
    "id": "20261201-143022-a3f9",
    "title": '含"引号" 和 : 冒号\n还有换行',
    "source": "https://example.com/x?a=1&b=2",
    "domain": "example.com",
    "created": "2026-12-01T14:30:22+08:00",
    "tags": ["AI", "设计"],
    "tags_manual": False,
    "engine": "fetch:trafilatura",
    "words": 1234,
    "sha256": "abc123",
})
lines = md.split("\n")
check("front-matter 字段顺序固定",
      [l.split(":")[0] for l in lines if l.strip()] ==
      ["id", "title", "source", "domain", "created", "tags",
       "tags_manual", "engine", "words", "sha256"],
      [l.split(":")[0] for l in lines])
check("title 用 json.dumps 转义", '"含\\"引号\\" 和 : 冒号\\n还有换行"' in md,
      lines[1])
check("tags 是 JSON 数组", lines[5] == 'tags: ["AI", "设计"]', lines[5])
check("tags_manual 是布尔字面量", lines[6] == "tags_manual: false", lines[6])
check("words 是纯数字", lines[8] == "words: 1234", lines[8])

# ---------- 2) 前端 parseFrontmatter 能还原 ----------
def parse_frontmatter(text):
    fm = {}
    for line in text.split("\n"):
        import re
        m = re.match(r"^([a-zA-Z0-9_]+):\s*(.*)$", line)
        if not m:
            continue
        k, raw = m.group(1), m.group(2).strip()
        if raw == "":
            fm[k] = ""
            continue
        if raw.startswith("[") or raw.startswith('"'):
            try:
                fm[k] = json.loads(raw)
                continue
            except Exception:
                pass
        if raw == "true":
            fm[k] = True
            continue
        if raw == "false":
            fm[k] = False
            continue
        if raw.lstrip("-").isdigit():
            fm[k] = int(raw)
            continue
        fm[k] = raw
    return fm

parsed = parse_frontmatter(md)
check("前端解析 title 还原", parsed["title"] == '含"引号" 和 : 冒号\n还有换行',
      repr(parsed.get("title")))
check("前端解析 tags 还原", parsed["tags"] == ["AI", "设计"], parsed.get("tags"))
check("前端解析 tags_manual 还原", parsed["tags_manual"] is False,
      parsed.get("tags_manual"))
check("前端解析 words 还原", parsed["words"] == 1234, parsed.get("words"))

# ---------- 3) 后端解析器能还原 ----------
p = os.path.join(cfg.done_dir, "20261201-143022-a3f9.md")
BODY = "# 正文\n\n内容\n"
real_sha = frontmatter.sha256_of_body(BODY)
meta = {
    "id": "20261201-143022-a3f9",
    "title": '含"引号" 和 : 冒号\n还有换行',
    "source": "https://example.com/x?a=1&b=2",
    "domain": "example.com",
    "created": "2026-12-01T14:30:22+08:00",
    "tags": ["AI", "设计"],
    "tags_manual": False,
    "engine": "fetch:trafilatura",
    "words": frontmatter.count_words(BODY),
    "sha256": real_sha,
}
full = frontmatter.compose(meta, BODY)
store.write_atomic(p, full)
fm = frontmatter.read_frontmatter(p)
check("后端解析 title 还原", fm.get("title") == '含"引号" 和 : 冒号\n还有换行',
      repr(fm.get("title")))
check("后端解析 tags 还原", fm.get("tags") == ["AI", "设计"], fm.get("tags"))
check("后端解析 words 还原", fm.get("words") == frontmatter.count_words(BODY),
      fm.get("words"))
check("正文在 front-matter 之后",
      open(p, encoding="utf-8").read().split("---\n", 2)[-1].lstrip("\n").startswith("# 正文"),
      open(p, encoding="utf-8").read().split("---\n", 2)[-1][:40])

# ---------- 4) sha256 = 正文哈希（不含 front-matter）----------
import hashlib
body = full.split("---\n", 2)[-1].lstrip("\n")
h = hashlib.sha256(body.encode("utf-8")).hexdigest()
check("sha256 与正文一致", fm.get("sha256") == h, "%s vs %s" % (fm.get("sha256"), h))
check("sha256_of_body 忽略 CRLF",
      frontmatter.sha256_of_body("a\r\nb") == frontmatter.sha256_of_body("a\nb"),
      "CRLF 没归一")
check("compose 行尾统一为 \\n", "\r" not in full, repr(full[:120]))

# ---------- 5) _index.tsv 三列制表符分隔 ----------
store.append_index(cfg.done_dir, "20261201-143022-a3f9", "abc123", "2026-12-02T09:00:00+08:00")
raw = open(os.path.join(cfg.done_dir, "_index.tsv"), "rb").read()
check("_index.tsv 用制表符分隔", b"\t" in raw, raw[:80])
check("_index.tsv 三列",
      len(raw.decode("utf-8").rstrip("\n").split("\n")[0].split("\t")) == 3,
      raw.decode("utf-8").rstrip("\n").split("\n")[0].split("\t"))
check("_index.tsv 每行一个换行", raw.endswith(b"\n") and raw.count(b"\n") == 1, raw)

# ---------- 6) gone 日志 = JSON lines ----------
store.log_gone(cfg.gone_dir, store.gone_record("20261201-143022-a3f9", fm, reason="manual"))
gname = os.path.join(cfg.gone_dir, "2026-12.log")
graw = open(gname, "rb").read().decode("utf-8")
rec = json.loads(graw.strip())
check("gone 日志是 JSON 行", set(rec) == {"id", "title", "source", "goned_at", "reason"},
      sorted(rec))
check("gone reason 正确", rec["reason"] == "manual", rec["reason"])
check("gone 日志追加不覆盖", graw.count("\n") == 1, graw)

# ---------- 7) queue 文件 = 裸 URL 一行 ----------
store.write_queue_url(cfg.queue_dir, "20261202-101010-abcd", "https://example.com/z")
qraw = open(os.path.join(cfg.queue_dir, "20261202-101010-abcd.url"), "rb").read()
check("queue 文件只有裸 URL", qraw == b"https://example.com/z\n", qraw)

# ---------- 8) 状态转移：.pulled 标记 ----------
store.touch_pulled(cfg.done_dir, "20261201-143022-a3f9")
ids, pulled, uploaded = store.state_of_done(cfg.done_dir)
check("state_of_done 分出 pulled/uploaded", ids == ["20261201-143022-a3f9"]
      and pulled == {"20261201-143022-a3f9"} and uploaded == set(),
      "%s %s %s" % (ids, pulled, uploaded))

# ---------- 9) 纯文本录入的落盘格式（和上传件同一口径） ----------
from app import textingest  # noqa: E402

sedan = textingest.infer_title("# 标题\n\n正文\n")
check("文本标题推断：H1 去井号", sedan == "标题", sedan)
text_raw = "第一行标题\n第二行\n"
tr = textingest.ingest(cfg, text_raw)
check("文本录入返回 accepted", tr.get("status") == "accepted", tr)
tid = tr.get("id") or ""
tpath = store.md_path(cfg.done_dir, tid)
tfull = open(tpath, encoding="utf-8").read()
tf = frontmatter.read_frontmatter(tpath)
txt_first = [l.split(":")[0] for l in tfull.split("\n") if l.strip()]
txt_first = [k for k in txt_first if k != "---"][:14]
check("文本 front-matter 字段顺序与上传件一致",
      txt_first == ["id", "title", "source", "domain", "created", "tags",
                    "tags_manual", "engine", "words", "sha256", "format",
                    "origin", "filename", "size"], txt_first)
check("文本 format=txt / engine=text:plain",
      tf.get("format") == "txt" and tf.get("engine") == "text:plain", tf)
check("文本 filename 以 .txt 结尾",
      (tf.get("filename") or "").endswith(".txt"), tf.get("filename"))
check("文本 sha256 = 正文哈希（不含 front-matter）",
      tf.get("sha256") == frontmatter.sha256_of_body(
          frontmatter.split_frontmatter(tfull)[1]), tf.get("sha256"))
check("文本正文行尾统一为 \\n",
      "\r" not in tfull and tfull.endswith(text_raw), repr(tfull[-40:]))
check("文本条目写了 .upload 标记",
      os.path.exists(os.path.join(cfg.done_dir, "%s.upload" % tid)), tid)
check("文本原始文件是 uploads/<id>.txt，字节与提交一致",
      open(store.upload_path(cfg.uploads_dir, tid, "txt"), "rb").read()
      == text_raw.encode("utf-8"), tid)

# 分隔线只在整行时可被剥掉："***粗裁*** 之后" 不能被当成分隔线整行吞掉
hr_title = textingest.infer_title("***粗体*** 开头的段落")
check("带强调符的行不会被当成分隔线吃掉",
      hr_title == "粗体 开头的段落", hr_title)
check("纯分隔线行仍被跳过，标题取下一行",
      textingest.infer_title("---\n\n***\n\n真正标题\n") == "真正标题",
      textingest.infer_title("---\n\n***\n\n真正标题\n"))

passed = len([1 for _, ok, _ in R if ok])
failed = [(n, d) for n, ok, d in R if not ok]
lines = ["%s  %s%s" % ("OK  " if ok else "FAIL", n, ("" if ok else "   -> " + d))
         for n, ok, d in R]
lines.append("")
lines.append("FORMAT: %d / %d passed, %d failed" % (passed, len(R), len(failed)))
io.open("_fmt_out.txt", "w", encoding="utf-8").write("\n".join(lines))
print("wrote _fmt_out.txt: %d/%d" % (passed, len(R)))
sys.exit(1 if failed else 0)

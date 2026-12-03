# -*- coding: utf-8 -*-
"""标题生成原型（零依赖，对应方案 §5.2.3）

标题在抓取时生成、写进 front-matter.title；列表页直接读。
优先级：
  ① 适配器/引擎给的标题（有效就用）
  ② AI 对话 → 首条用户提问 → "<平台>对话：<提问摘要>"
  ③ 普通文章 → 正文首个标题/首句
  ④ 兜底 → 域名 + 日期

"有效" = 非空 且 ≥2 字 且 不在通用占位词黑名单。
"""

import re

# engine 后缀 / 域名 → 展示用的平台名
PLATFORM = {
    "doubao": "豆包",
    "deepseek": "DeepSeek",
    "yuanbao": "元宝",
    "workbuddy": "WorkBuddy",
    "qianwen": "千问",
}

# 通用占位标题，视为"无效"——不排掉的话列表会全变成这些
GENERIC = {
    "shared conversation", "untitled", "无标题", "new chat",
    "deepseek", "chatgpt", "kimi", "豆包", "元宝", "workbuddy",
}

# 域名 → 平台名（engine 缺失时兜底）
DOMAIN_PLATFORM = [
    ("doubao.com", "豆包"),
    ("deepseek.com", "DeepSeek"),
    ("yuanbao.tencent.com", "元宝"),
    ("yb.tencent.com", "元宝"),
    ("workbuddy.link", "WorkBuddy"),
    ("qianwen", "千问"),
]


def clean_title(t: str) -> str:
    """去 markdown 符号、去换行、压缩空白，并去掉开头的 #。"""
    t = (t or "").strip()
    t = re.sub(r"^#+\s*", "", t)                 # 开头 # 标题符
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)   # 图片
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)  # 链接保留文字
    t = re.sub(r"[`*_~>]+", "", t)               # 强调/引用/代码符号
    t = re.sub(r"\s+", " ", t)                   # 压缩空白（含换行）
    return t.strip()


def is_meaningful(t: str) -> bool:
    c = clean_title(t)
    if len(c) < 2:
        return False
    if c.lower() in GENERIC:
        return False
    return True


def platform_of(engine: str, domain: str) -> str:
    """从 engine 后缀或域名判断平台名；不是 AI 站则返回空串。"""
    if engine and engine.startswith("fetch:"):
        suffix = engine.split(":", 1)[1]
        if suffix in PLATFORM:
            return PLATFORM[suffix]
    d = (domain or "").lower()
    for key, name in DOMAIN_PLATFORM:
        if key in d:
            return name
    return ""


def summarize(text: str, n: int = 24) -> str:
    """取首句/首行做摘要，超长截断加省略号。"""
    c = clean_title(text)
    # 优先在中文句末标点处断句
    m = re.split(r"[。！？!?\n]", c, maxsplit=1)
    first = m[0] if m else c
    if len(first) > n:
        first = first[:n] + "…"
    return first


def first_user_message(messages):
    for role, text in (messages or []):
        if role == "user" and clean_title(text):
            return text
    return ""


def first_heading_or_sentence(body: str) -> str:
    for line in (body or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            return s
        # 跳过围栏/表格/引用，找第一句正文
        if s.startswith(("```", "|", ">", "- ", "* ")):
            continue
        return s
    return ""


def make_title(adapter_title=None, engine="", domain="", created="",
               messages=None, body="", limit=60):
    """按优先级生成标题。返回清洗+截断后的字符串。"""
    # ① 适配器/引擎标题有效就用
    if is_meaningful(adapter_title):
        return clean_title(adapter_title)[:limit]

    plat = platform_of(engine, domain)

    # ② AI 对话：首条用户提问
    if plat:
        q = first_user_message(messages)
        if clean_title(q):
            # 英文平台名后加空格（DeepSeek 对话），中文不加（豆包对话）
            sep = " " if plat[-1:].isascii() and plat[-1:].isalpha() else ""
            return f"{plat}{sep}对话：{summarize(q, 24)}"

    # ③ 普通文章：首个标题/首句
    head = first_heading_or_sentence(body)
    if clean_title(head):
        return clean_title(head)[:limit]

    # ④ 兜底：域名 + 日期
    d = domain or "未知来源"
    date = (created or "")[:10]
    return f"{d} · {date}".strip(" ·")


if __name__ == "__main__":
    # 用 demo 里那几条真实分享页的形状自测
    cases = [
        # 豆包：适配器标题为空 → 首条用户提问
        dict(adapter_title="", engine="fetch:doubao", domain="doubao.com",
             created="2026-12-02T14:30:22+08:00",
             messages=[("user", "帮我设计一个个人 idea 采集站。需求是：粘贴链接→抓取→列表→拉走。"),
                       ("assistant", "这个需求很清晰…")]),
        # DeepSeek：标题是占位词 "Shared Conversation" → 首条用户提问
        dict(adapter_title="Shared Conversation", engine="fetch:deepseek",
             domain="chat.deepseek.com", created="2026-12-02T10:05:11+08:00",
             messages=[("user", "如何用 FastAPI 实现一个基于文件系统的任务队列？不引入 Celery。"),
                       ("assistant", "可以这样做…")]),
        # 元宝：适配器标题可用 → 直接用
        dict(adapter_title="腾讯元宝分享页的取数路径分析", engine="fetch:yuanbao",
             domain="yb.tencent.com", created="2026-12-01T22:10:33+08:00",
             messages=[("user", "分析一下元宝分享页的数据下发方式")]),
        # 普通文章：trafilatura 标题 → 直接用
        dict(adapter_title="trafilatura", engine="fetch:trafilatura",
             domain="trafilatura.readthedocs.io", created="2026-11-30T09:15:00+08:00",
             messages=[], body="# trafilatura\n\nWeb scraping tool…"),
        # 没有任何标题、没有正文 → 域名+日期兜底
        dict(adapter_title="", engine="", domain="qianwen.my.cn",
             created="2026-11-28T16:00:33+08:00", messages=[], body=""),
    ]
    for c in cases:
        print(repr(make_title(**c)))

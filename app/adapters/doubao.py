# -*- coding: utf-8 -*-
"""豆包适配器（方案 §6.6.1）

正文在 HTML **属性**里（不是 script 内容里）：

    <script data-fn-args="[[...],[{&quot;routerDataFnArgs&quot;:[&quot;{...双重转义的JSON...}&quot;]}]]"></script>

提取路径：
    data-fn-args → json.loads → arr[1][0]["routerDataFnArgs"][0]
    → 多层 peel（每层是字符串就再 json.loads，最多 6 层）
    → data.message_snapshot.message_list[]
    → [].content_block[].content.text_block.text

角色：message_list[].user_type —— 1 = 我，2 = AI。

⚠️ **必须重试**：豆包 SSR 是概率性的（约 40% 单次失败），实测最多 4 次、
平均 1.70 次成功（§6.6.1）。
"""
import html
import json
import re
import time

from .base import Adapter, ExtractResult, FetchError, http

MAX_PEEL = 6
RETRIES = 4
RETRY_SLEEP = 0.8


class DoubaoAdapter(Adapter):
    name = "doubao"
    hosts = ("doubao.com",)

    def extract(self, url):
        last = ""
        for attempt in range(RETRIES):
            st, raw = http(url, headers={"Accept": "text/html,*/*;q=0.8"})
            if st is None:
                last = raw
                time.sleep(RETRY_SLEEP)
                continue
            if st != 200:
                # 404 / 410 这类是"链接没了"，不用重试
                raise FetchError("HTTP %d" % st, status=st,
                                 kind="gone" if st in (404, 410) else "http_%s" % st)
            msgs = parse_doubao(raw)
            if msgs:
                return ExtractResult(title=_title(raw), messages=msgs,
                                     engine="fetch:doubao",
                                     meta={"attempts": attempt + 1})
            last = "SSR 未返回正文（服务端随机 A/B）"
            time.sleep(RETRY_SLEEP)
        raise FetchError("豆包适配器重试 %d 次均未取到正文" % RETRIES,
                         kind="extraction_empty")


def parse_doubao(raw):
    """从 HTML 里解析出 [(role, text), ...]。解析不出来就返回 []。"""
    msgs = []
    for attr in _fn_args_attrs(raw):
        try:
            arr = json.loads(attr)
            if len(arr) < 2 or not arr[1]:
                continue
            rdfa = arr[1][0].get("routerDataFnArgs")
            if not rdfa:
                continue
            d = rdfa[0] if isinstance(rdfa, list) else rdfa
            for _ in range(MAX_PEEL):
                if isinstance(d, str):
                    d = json.loads(d)
                    continue
                break
            if not isinstance(d, dict):
                continue
            data = d.get("data") or {}
            snap = data.get("message_snapshot") or {}
            for m in (snap.get("message_list") or []):
                role = "user" if m.get("user_type") == 1 else "assistant"
                for cb in (m.get("content_block") or []):
                    tb = ((cb.get("content") or {}).get("text_block") or {})
                    if isinstance(tb, dict) and tb.get("text"):
                        msgs.append((role, tb["text"]))
        except Exception:
            continue
    return msgs


def _fn_args_attrs(raw):
    """取出所有 <script data-fn-args="..."> 的属性值（HTML 实体反转义）。"""
    out = []
    for m in re.finditer(r'data-fn-args\s*=\s*"([^"]*)"', raw or "", re.I):
        out.append(html.unescape(m.group(1)))
    for m in re.finditer(r"data-fn-args\s*=\s*'([^']*)'", raw or "", re.I):
        out.append(html.unescape(m.group(1)))
    return out


def _title(raw):
    """从 HTML 里抠标题（豆包分享页的 title 字段）。"""
    m = re.search(r'"title"\s*:\s*"([^"]{1,200})"', raw or "")
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(r"<title[^>]*>(.*?)</title>", raw or "", re.I | re.S)
    if m:
        t = m.group(1).strip()
        if t:
            return t
    return None

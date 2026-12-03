# -*- coding: utf-8 -*-
"""元宝适配器（方案 §6.6.3）

走 __NEXT_DATA__：

    <script id="__NEXT_DATA__" type="application/json">
      → props.pageProps.fullChatShareData.chat.convs[]
      → [].speaker        ("human" = 我，其余 = AI)
      → [].speech  或  [].speechesV2[].newPrompt / .text

⚠️ 微信分享页（yb.tencent.com/wx/ct/<id>）必须用**微信 iOS UA**——
用 Chrome UA 拿到的是"请在微信客户端中打开该链接"提示页（68 字符）。
"""
import json
import re

from .base import Adapter, ExtractResult, FetchError, http, WECHAT_UA


class YuanbaoAdapter(Adapter):
    name = "yuanbao"
    hosts = ("yb.tencent.com", "yuanbao.tencent.com")

    def extract(self, url):
        ua = WECHAT_UA if "/wx/" in (url or "") else None
        st, raw = http(url, ua=ua) if ua else http(url)
        if st is None:
            raise FetchError(raw, kind="network")
        if st != 200:
            raise FetchError("HTTP %d" % st, status=st,
                             kind="gone" if st in (404, 410) else "http_%s" % st)
        msgs = parse_yuanbao(raw)
        if not msgs:
            raise FetchError("页面里没有 __NEXT_DATA__ 对话数据"
                             "（分享已过期，或需要更新适配器）",
                             kind="extraction_empty")
        title = _title(raw)
        return ExtractResult(title=title, messages=msgs, engine="fetch:yuanbao")


def parse_yuanbao(raw):
    """从 __NEXT_DATA__ 里解析出 [(role, text), ...]。"""
    m = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>',
                  raw or "", re.I)
    if not m:
        return []
    try:
        nd = json.loads(m.group(1))
    except ValueError:
        return []
    convs = (((nd.get("props") or {}).get("pageProps") or {})
             .get("fullChatShareData") or {})
    convs = ((convs.get("chat") or {}).get("convs") or [])
    msgs = []
    for c in convs:
        role = "user" if c.get("speaker") == "human" else "assistant"
        text = c.get("speech") or ""
        if not text:
            for sv in (c.get("speechesV2") or []):
                text += sv.get("newPrompt") or sv.get("text") or ""
        if text.strip():
            msgs.append((role, text.strip()))
    return msgs


def _title(raw):
    m = re.search(r'<title[^>]*>(.*?)</title>', raw or "", re.I | re.S)
    if m:
        return m.group(1).strip()
    return None

# -*- coding: utf-8 -*-
"""DeepSeek 适配器（方案 §6.6.2）——最简单的一个：公开 JSON API，一次请求。

    GET https://chat.deepseek.com/api/v0/share/content?share_id=<id>

⚠️ 参数名是 `share_id`（下划线），用 `shareId` 会返回 400 missing field 'share_id'。

正文在 data.biz_data.messages[]，每条含 role（USER / ASSISTANT）和 fragments[]，
正文在 fragments[].content。

标题在 biz_data.title —— 实测是 "Shared Conversation"（不是真实标题），
所以标题层会用「首条用户提问」兜底（§5.2.3 ②）。
"""
import re

from .base import Adapter, ExtractResult, FetchError


class DeepSeekAdapter(Adapter):
    name = "deepseek"
    hosts = ("chat.deepseek.com", "deepseek.com")

    def extract(self, url):
        sid = _share_id(url)
        if not sid:
            raise FetchError("无法从 URL 解析 share_id", kind="bad_url")
        api = ("https://chat.deepseek.com/api/v0/share/content?share_id=%s" % sid)
        data = self._get_json(api, headers={
            "Accept": "application/json",
            "Referer": url,
            "Origin": "https://chat.deepseek.com",
        })
        biz = ((data.get("data") or {}).get("biz_data") or {})
        msgs = []
        for m in (biz.get("messages") or []):
            role = "user" if m.get("role") == "USER" else "assistant"
            text = "".join((f.get("content") or "") for f in (m.get("fragments") or []))
            if text.strip():
                msgs.append((role, text))
        if not msgs:
            raise FetchError("分享页没有对话内容（可能已过期或已删除）",
                             kind="extraction_empty")
        return ExtractResult(title=biz.get("title"), messages=msgs,
                             engine="fetch:deepseek")


def _share_id(url):
    m = re.search(r"/share/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else None

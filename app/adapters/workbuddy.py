# -*- coding: utf-8 -*-
"""WorkBuddy 适配器（方案 §6.6.4）——3 步链，每一步都是公开的。

① POST https://www.workbuddy.link/space/api/page/share/publish/artifact/list
   body: {"fileId": "<nodeId>"}
   → data.url           CDN 目录直链
② GET <data.url>conversation-data.json
   → messages[]        完整对话数组

⚠️ 两个坑：
  1. host 是 `www.workbuddy.link`，**不是** `www.workbuddy.cn`
     （.cn 域返回 401 invalid_token——那才是需要登录的）
  2. `fileId` 是 URL 路径里的 nodeId（`/p/<nodeId>`），
     **不是** `?shareId=` 那个 UUID（传错返回 code 11510 node not found）

角色：conversation-data.json 的 messages[] **没有 role 字段**，
靠顺序推断：messages[0] 是用户，其余是 AI。
只取 type == "text" 的内容块——reasoning（模型思考过程）不是正文。
"""
import re

from .base import Adapter, ExtractResult, FetchError

API_HOST = "https://www.workbuddy.link"


class WorkBuddyAdapter(Adapter):
    name = "workbuddy"
    hosts = ("workbuddy.link",)

    def extract(self, url):
        node_id = _node_id(url)
        if not node_id:
            raise FetchError("无法从 URL 解析 nodeId", kind="bad_url")

        listing = self._post_json(
            API_HOST + "/space/api/page/share/publish/artifact/list",
            {"fileId": node_id},
            headers={"Referer": url, "Origin": API_HOST,
                     "Accept": "application/json"},
        )
        if listing.get("code") not in (0, None):
            raise FetchError("接口返回 code=%s %s" % (listing.get("code"),
                                                    listing.get("msg")),
                             kind="api_error")
        data = listing.get("data") or {}
        base = data.get("url")
        if not base:
            raise FetchError("接口没返回 data.url", kind="extraction_empty")

        cj = self._get_json(base + "conversation-data.json")
        msgs = []
        for i, m in enumerate(cj.get("messages") or []):
            role = "user" if i == 0 else "assistant"
            for blk in (m.get("content") or []):
                if isinstance(blk, dict) and blk.get("type") == "text" \
                        and blk.get("text"):
                    msgs.append((role, blk["text"]))
        if not msgs:
            raise FetchError("conversation-data.json 里没有对话内容",
                             kind="extraction_empty")

        title = cj.get("name")
        if not title:
            title = _meta_title(url)
        return ExtractResult(title=title, messages=msgs, engine="fetch:workbuddy")


def _node_id(url):
    m = re.search(r"/p/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else None


def _meta_title(url):
    """备用标题来源：/space/api/page/share/meta 返回 data.title（更省事）。"""
    try:
        node_id = _node_id(url)
        if not node_id:
            return None
        ad = WorkBuddyAdapter()
        data = ad._post_json(
            API_HOST + "/space/api/page/share/meta",
            {"fileId": node_id},
            headers={"Referer": url, "Origin": API_HOST},
        )
        return ((data.get("data") or {}).get("title")) or None
    except Exception:
        return None

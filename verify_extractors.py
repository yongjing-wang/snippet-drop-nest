"""
idea-site 采集能力实测 —— 全部结论的验证脚本

用法: python verify_extractors.py
依赖: requests(可选) / 无外部依赖亦可
"""
import json, re, urllib.request, urllib.error, time

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def http(url, body=None, headers=None, timeout=25, method=None):
    h = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h,
                                 method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return None, f"ERR {type(e).__name__}: {str(e)[:80]}"


# ---------------------------------------------------------------- 豆包
def doubao(url, retries=4):
    """豆包: 正文在 <script data-fn-args="..."> HTML 属性里 (双重转义 JSON)"""
    for attempt in range(retries):
        st, raw = http(url, headers={"Accept": "text/html,*/*;q=0.8"})
        if not raw or raw.startswith("ERR"):
            time.sleep(0.8); continue
        try:
            from lxml import html as lhtml
            attrs = lhtml.fromstring(raw).xpath("//script[@data-fn-args]/@data-fn-args")
        except Exception:
            attrs = []
        msgs = []
        for a in attrs:
            try:
                arr = json.loads(a)
                if len(arr) < 2 or not arr[1]:
                    continue
                rdfa = arr[1][0].get("routerDataFnArgs")
                if not rdfa:
                    continue
                d = rdfa[0] if isinstance(rdfa, list) else rdfa
                for _ in range(6):
                    if isinstance(d, str):
                        d = json.loads(d); continue
                    break
                for m in (d.get("data") or {}).get("message_snapshot", {}).get("message_list", []):
                    role = "user" if m.get("user_type") == 1 else "assistant"
                    for cb in (m.get("content_block") or []):
                        tb = ((cb.get("content") or {}).get("text_block") or {})
                        if isinstance(tb, dict) and tb.get("text"):
                            msgs.append((role, tb["text"]))
            except Exception:
                continue
        if msgs:
            return {"title": _doubao_title(raw), "messages": msgs,
                    "chars": sum(len(t) for _, t in msgs), "attempts": attempt + 1}
        time.sleep(0.8)
    return {"title": None, "messages": [], "chars": 0, "attempts": retries}


def _doubao_title(raw):
    m = re.search(r'"title"\s*:\s*"([^"]{1,120})"', raw)
    return m.group(1) if m else None


# ---------------------------------------------------------------- DeepSeek
def deepseek(url):
    """DeepSeek: GET /api/v0/share/content?share_id=<id> (公开 API, 无需登录)"""
    m = re.search(r"/share/([A-Za-z0-9]+)", url)
    if not m:
        return {"error": "无法从 URL 解析 share_id"}
    sid = m.group(1)
    st, body = http(f"https://chat.deepseek.com/api/v0/share/content?share_id={sid}",
                    headers={"Accept": "application/json", "Referer": url,
                             "Origin": "https://chat.deepseek.com"})
    if st != 200 or not body.startswith("{"):
        return {"error": f"HTTP {st}: {body[:120]}"}
    bd = json.loads(body)["data"]["biz_data"]
    msgs = []
    for m in bd.get("messages", []):
        role = "user" if m.get("role") == "USER" else "assistant"
        for f in (m.get("fragments") or []):
            if f.get("content"):
                msgs.append((role, f["content"]))
    return {"title": bd.get("title"), "messages": msgs,
            "chars": sum(len(t) for _, t in msgs), "attempts": 1}


# ---------------------------------------------------------------- 元宝
def yuanbao(url):
    """元宝: __NEXT_DATA__ -> props.pageProps.fullChatShareData.chat.convs[]"""
    st, raw = http(url)
    if not raw or raw.startswith("ERR"):
        return {"error": f"HTTP {st}"}
    m = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', raw)
    if not m:
        return {"error": "无 __NEXT_DATA__"}
    nd = json.loads(m.group(1))
    convs = (nd.get("props", {}).get("pageProps", {})
             .get("fullChatShareData", {}).get("chat", {}).get("convs", []))
    msgs = []
    for c in convs:
        role = "user" if c.get("speaker") == "human" else "assistant"
        text = c.get("speech") or ""
        if not text:
            # speechesV2 结构
            for sv in (c.get("speechesV2") or []):
                text += sv.get("newPrompt") or sv.get("text") or ""
        if text.strip():
            msgs.append((role, text.strip()))
    return {"title": nd.get("props", {}).get("pageProps", {}).get("fullChatShareData", {}).get("title"),
            "messages": msgs, "chars": sum(len(t) for _, t in msgs), "attempts": 1}


# ---------------------------------------------------------------- WorkBuddy
def workbuddy(url):
    """WorkBuddy: 3 步 —— 公开 API 取 CDN 直链 -> 拉 conversation-data.json"""
    m = re.search(r"/p/([A-Za-z0-9]+)", url)
    if not m:
        return {"error": "无法从 URL 解析 nodeId"}
    node_id = m.group(1)
    api = "https://www.workbuddy.link"
    st, body = http(f"{api}/space/api/page/share/publish/artifact/list",
                    body={"fileId": node_id},
                    headers={"Referer": url, "Origin": api})
    if st != 200 or not body.startswith("{"):
        return {"error": f"HTTP {st}: {body[:150]}"}
    o = json.loads(body)
    if o.get("code") != 0:
        return {"error": f"code={o.get('code')} {o.get('msg')}"}
    base = o["data"]["url"]
    st, cj = http(base + "conversation-data.json")
    if st != 200:
        return {"error": f"CDN HTTP {st}"}
    data = json.loads(cj)
    msgs = []
    for i, m in enumerate(data.get("messages", [])):
        role = "user" if i == 0 else "assistant"
        for blk in (m.get("content") or []):
            if isinstance(blk, dict) and blk.get("text"):
                msgs.append((role, blk["text"]))
    return {"title": data.get("name"), "messages": msgs,
            "chars": sum(len(t) for _, t in msgs), "attempts": 1}


# ---------------------------------------------------------------- 千问
def qianwen(url):
    """千问: POST https://chat2-api.qianwen.com/api/v1/share/info?pr=qwen&fr=mac"""
    m = re.search(r"/share/chat/([A-Za-z0-9]+)", url)
    if not m:
        return {"error": "无法从 URL 解析 share_id"}
    sid = m.group(1)
    st, body = http("https://chat2-api.qianwen.com/api/v1/share/info?pr=qwen&fr=mac",
                    body={"share_id": sid, "biz_id": "ai_qwen"},
                    headers={"Origin": "https://qianwen.my.cn", "Referer": url})
    if st != 200:
        return {"error": f"HTTP {st}: {body[:150]}"}
    o = json.loads(body)
    if o.get("data", {}).get("expired"):
        return {"error": "分享已过期 (expired=true)", "raw": o}
    return {"title": None, "messages": [], "chars": 0, "attempts": 1,
            "note": "接口已定位, 但需要有效样本才能确认字段结构", "raw": o}


# ---------------------------------------------------------------- 分发器
EXTRACTORS = {
    "doubao.com": doubao,
    "deepseek.com": deepseek,
    "yuanbao.tencent.com": yuanbao,
    "yb.tencent.com": yuanbao,
    "workbuddy.link": workbuddy,
    "qianwen.my.cn": qianwen,
    "qianwen.com": qianwen,
}


def extract(url):
    for host, fn in EXTRACTORS.items():
        if host in url:
            return fn(url)
    return {"error": "无适配器"}


if __name__ == "__main__":
    SAMPLES = [
        ("豆包", "https://www.doubao.com/thread/xKWXWAsHtUD6DytV1"),
        ("DeepSeek", "https://chat.deepseek.com/share/i3e7eiiu35a0fit1wl"),
        ("元宝 /s/", "https://yb.tencent.com/s/YFnyfQjixc8X9g"),
        ("WorkBuddy", "https://workbuddy.link/p/9I5x5JCKSNfYL8AVQOrhj5?shareId=7319c834-a53f-49f0-b3a1-90be715bc93e"),
        ("千问(样本已过期)", "https://qianwen.my.cn/share/chat/d5f7798b535046b996c3078c09d20947?lang=zh-CN"),
    ]
    print("=" * 96)
    print("idea-site 采集能力实测")
    print("=" * 96)
    for name, u in SAMPLES:
        r = extract(u)
        if r.get("error"):
            print(f"\n[{name}] 失败: {r['error']}")
            continue
        print(f"\n[{name}] 标题={r.get('title')!r}  正文字符={r['chars']}  消息数={len(r['messages'])}  尝试={r['attempts']}次")
        for role, t in r["messages"][:4]:
            print(f"    <{role}> {t[:150]!r}")

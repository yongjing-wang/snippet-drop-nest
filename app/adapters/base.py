# -*- coding: utf-8 -*-
"""适配器骨架（方案 §6.6.5）

统一结构：
    class Adapter:
        name = "doubao"
        def match(self, url) -> bool: ...
        def extract(self, url) -> ExtractResult: ...

ExtractResult:
    title:    str | None
    messages: list[(role, text)]   # role ∈ {"user", "assistant"}
    engine:   str                  # "fetch:doubao"

加一个新站 = 新增一个文件 + 在 base.py 的 ADAPTERS 里注册，
**不改动其他任何代码**（§14.1）。
"""
import json
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

# Windows 上的 Python 默认没有系统 CA（ssl.get_default_verify_paths().cafile 为 None），
# 会让所有 HTTPS 抓取报 CERTIFICATE_VERIFY_FAILED。用 certifi 的 CA 兜底；
# Linux 上装了 certifi 也同样受益（不再依赖系统证书是否齐备）。
try:
    import certifi
    _SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:  # 没装 certifi 就退回默认上下文
    _SSL_CTX = ssl.create_default_context()

# 固定 Chrome UA —— Firefox 121 和 trafilatura 默认 UA 在豆包上拿不到正文（§6.6.1）。
# 但微信分享页需要微信 iOS UA（元宝），所以保留一个可覆盖的常量。
CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
WECHAT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.40"
)

DEFAULT_TIMEOUT = 25
MAX_BODY_BYTES = 5 * 1024 * 1024

# 抓取默认值——由 config.ini 的 [fetch] 段在每次抓取前写入（决策 11）。
# ⚠️ 后台线程是**串行**的（§8.1），所以这里用模块级变量是安全的：
#    一条任务从设置到结束，不会和别的任务交叉。
CURRENT = {
    "timeout": DEFAULT_TIMEOUT,
    "ua": CHROME_UA,
    "max_bytes": MAX_BODY_BYTES,
}


def set_fetch_defaults(timeout=None, ua=None, max_bytes=None):
    """把 config.ini 的 [fetch] 值灌进抓取默认值。

    §8.2：超时（连接 5s / 读取 15s）、5 MB 上限、固定 Chrome UA——
    这些**全部**来自配置文件，代码里不写死。
    """
    if timeout:
        CURRENT["timeout"] = int(timeout)
    if ua:
        CURRENT["ua"] = ua
    if max_bytes:
        CURRENT["max_bytes"] = int(max_bytes)


class FetchError(Exception):
    """抓取失败（网络错误 / 非 2xx）。detail 里带人话描述。"""

    def __init__(self, message, status=None, kind="fetch_error"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.kind = kind


@dataclass
class ExtractResult:
    """适配器统一返回结构（§6.6.5）。"""

    title: str = None
    messages: list = field(default_factory=list)   # [(role, text), ...]
    engine: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def text(self):
        """把所有消息拼成一段纯文本（打标用）。"""
        return "\n\n".join(t for _r, t in self.messages if t)

    def to_markdown(self):
        """转成统一的对话 md（§6.6.5：## 我 / ## AI）。

        角色合并：连续的同角色消息合并成一段，避免出现一堆空的 ## 段。
        """
        if not self.messages:
            return ""
        blocks = []
        cur_role = None
        cur_lines = []
        for role, text in self.messages:
            text = (text or "").strip()
            if not text:
                continue
            if role != cur_role:
                if cur_role is not None:
                    blocks.append((cur_role, "\n\n".join(cur_lines)))
                cur_role = role
                cur_lines = [text]
            else:
                cur_lines.append(text)
        if cur_role is not None:
            blocks.append((cur_role, "\n\n".join(cur_lines)))

        head = {"user": "## 我", "assistant": "## AI"}
        out = []
        for role, text in blocks:
            out.append("%s\n\n%s" % (head.get(role, "## AI"), text))
        return "\n\n".join(out)


# ---------------------------------------------------------------- HTTP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """让 urllib 不要自动跟 3xx——§8.2 要求重定向逐跳做 SSRF 校验。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=_SSL_CTX), _NoRedirect
)
_OPENER = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=_SSL_CTX)
)


def http(url, body=None, headers=None, timeout=None, method=None,
         ua=None, max_bytes=None, want_location=False):
    """极简 HTTP 客户端——只用标准库 urllib（§6.6.5）。

    返回 (status, text)：
      * status 为 None → 网络层失败，text 是原因说明
      * status 为 2xx → text 是响应正文
      * status 为 3xx → text 是 Location 头（want_location=True 时不自动跳转）
      * status 为 4xx/5xx → text 是响应正文（可能是错误页）

    timeout / ua / max_bytes 不传就用 CURRENT 里的值（来自 config.ini）。
    """
    if timeout is None:
        timeout = CURRENT["timeout"]
    if ua is None:
        ua = CURRENT["ua"]
    if max_bytes is None:
        max_bytes = CURRENT["max_bytes"]
    h = {
        "User-Agent": ua,
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if headers:
        h.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h,
                                 method=method or ("POST" if data is not None else "GET"))
    if want_location:
        opener = _NO_REDIRECT_OPENER.open
    else:
        opener = _OPENER.open
    raw = b""
    try:
        with opener(req, timeout=timeout) as r:
            status = r.status
            if 300 <= status < 400:
                # 3xx：不读正文，把 Location 交回去
                return status, (r.headers.get("Location", "") or "")
            raw = r.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        status = e.code
        if 300 <= status < 400:
            return status, ((e.headers.get("Location", "") if e.headers else "") or "")
        try:
            raw = e.read(max_bytes + 1)
        except Exception:
            raw = b""
    except urllib.error.URLError as e:
        return None, "网络错误：%s" % (getattr(e, "reason", e),)
    except (socket.timeout, TimeoutError):
        return None, "超时：%s 秒内没有响应" % timeout
    except Exception as e:  # noqa: BLE001 —— 适配器不应因为任何异常崩掉整个 worker
        return None, "%s: %s" % (type(e).__name__, str(e)[:120])

    if len(raw) > max_bytes:
        raw = raw[:max_bytes]
    return status, raw.decode("utf-8", "replace")


# ---------------------------------------------------------------- 基类


class Adapter:
    """所有适配器的基类。子类必须实现 match() 和 extract()。"""

    name = ""
    hosts = ()          # 域名片段（任一命中即 match）

    def match(self, url):
        host = urllib.parse.urlsplit(url or "").netloc.lower()
        if "@" in host:
            host = host.rsplit("@", 1)[1]
        return any(h in host for h in self.hosts)

    def extract(self, url):  # pragma: no cover - 子类实现
        raise NotImplementedError

    # ---- 子类常用的便利方法 ----

    def _get_json(self, url, headers=None, timeout=None):
        st, text = http(url, headers=headers, timeout=timeout)
        if st is None:
            raise FetchError(text, kind="network")
        if st != 200:
            raise FetchError("HTTP %d" % st, status=st, kind="http_%s" % st)
        try:
            return json.loads(text)
        except ValueError as e:
            raise FetchError("返回不是合法 JSON：%s" % str(e)[:80], kind="bad_json")

    def _post_json(self, url, body, headers=None, timeout=None):
        st, text = http(url, body=body, headers=headers, timeout=timeout)
        if st is None:
            raise FetchError(text, kind="network")
        if st != 200:
            raise FetchError("HTTP %d" % st, status=st, kind="http_%s" % st)
        try:
            return json.loads(text)
        except ValueError as e:
            raise FetchError("返回不是合法 JSON：%s" % str(e)[:80], kind="bad_json")


# ---------------------------------------------------------------- 注册表


def _load_adapters():
    """延迟导入各适配器模块，避免循环 import。"""
    from . import deepseek, doubao, workbuddy, yuanbao
    return [doubao.DoubaoAdapter(),
            deepseek.DeepSeekAdapter(),
            yuanbao.YuanbaoAdapter(),
            workbuddy.WorkBuddyAdapter()]


_ADAPTERS = None


def get_adapters():
    """全部适配器（单例）。"""
    global _ADAPTERS
    if _ADAPTERS is None:
        _ADAPTERS = _load_adapters()
    return _ADAPTERS


def find_adapter(url):
    """按域名找适配器；匹配了就只走这一个（§8.1：不继续试别的站）。"""
    for ad in get_adapters():
        try:
            if ad.match(url):
                return ad
        except Exception:
            continue
    return None


def app_dir():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

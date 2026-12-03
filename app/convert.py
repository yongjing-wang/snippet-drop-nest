# -*- coding: utf-8 -*-
"""统一 extract()：适配器优先 → trafilatura 兜底（方案 §6.4 / §6.5）

三级降级链：

    Level 1  适配器直取            豆包 / DeepSeek / 元宝 / WorkBuddy
             └─ 失败则 ↓
    Level 2  trafilatura favor_precision=True   普通文章 / 博客 / 文档站
             └─ 抓空则 ↓
    Level 3  trafilatura favor_recall=True
             └─ 仍为空则 ↓
             → ExtractionEmpty → 进 failed/

⚠️ 三个硬要求：
  1. `include_comments=False`——默认 True 会把评论区拼进正文（§6.2）
  2. 每次转换后 `trafilatura.meta.reset_caches()`——2G 内存机器的硬要求（§6.3）
  3. `extract_metadata(html, default_url=url)`——参数名是 default_url，
     用 url= 会抛 TypeError（§6.2）
"""
import re
import urllib.parse

from . import title as title_mod
from .adapters import base as adapters_base
from .adapters.base import ExtractResult, FetchError

try:
    import trafilatura
    from trafilatura import extract as _tr_extract
    from trafilatura import fetch_url as _tr_fetch_url

    # ⚠️ extract_metadata 的位置随版本变过：
    #    2.4 在 trafilatura.metadata（顶层也 re-export 了），
    #    trafilatura.meta 里只有 reset_caches，**没有** extract_metadata。
    #    写错位置会让整个 import 失败、通用引擎静默不可用。
    try:
        from trafilatura.metadata import extract_metadata as _tr_metadata
    except ImportError:                      # pragma: no cover - 老版本兜底
        from trafilatura import extract_metadata as _tr_metadata

    # reset_caches 在 trafilatura.meta（2.x 各版本都在这里）
    from trafilatura.meta import reset_caches as _tr_reset_caches

    HAS_TRAFILATURA = True
    TRAFILATURA_ERROR = ""
except Exception as _e:  # pragma: no cover - 依赖缺失时的降级
    trafilatura = None
    _tr_extract = _tr_fetch_url = _tr_metadata = _tr_reset_caches = None
    HAS_TRAFILATURA = False
    TRAFILATURA_ERROR = "%s: %s" % (type(_e).__name__, str(_e)[:160])


def trafilatura_error():
    """导入失败的原因（排错用——静默不可用是最难查的故障）。"""
    return TRAFILATURA_ERROR


class ExtractionEmpty(Exception):
    """三级链都没抓到正文。"""

    def __init__(self, message="抓取结果为空", kind="extraction_empty"):
        super().__init__(message)
        self.message = message
        self.kind = kind


class FetchBlocked(Exception):
    """被安全策略拦下（协议不对 / 私有网段 / 太大）。"""

    def __init__(self, message, kind="blocked"):
        super().__init__(message)
        self.message = message
        self.kind = kind


# ---------------------------------------------------------------- 守卫


_ALLOWED_SCHEMES = ("http", "https")

# 主 UA 与备用 UA：§8.2「trafilatura 路径失败自动重试 1 次（换 UA）」
_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_ALT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)


def check_url(url):
    """协议 + 形状检查（在发起任何请求之前做）。"""
    url = (url or "").strip()
    if not url:
        raise FetchBlocked("URL 为空", kind="empty_url")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise FetchBlocked("URL 格式非法", kind="bad_url")
    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        raise FetchBlocked("只支持 http/https 链接（收到 %s）"
                           % (parts.scheme or "空"), kind="unsupported_scheme")
    if not parts.netloc:
        raise FetchBlocked("URL 缺少域名", kind="bad_url")
    return url


def check_public_host(url, allow_private=False):
    """解析域名，拒绝私有网段 / 回环 / 云 metadata（§8.2 SSRF 防护）。

    标准库实现，不引依赖。解析失败不拦（可能是本地 DNS 抽风），
    但**解析成功且落在私有段**一律拦。

    allow_private=True 时整条检查跳过——**只给本地自检用**
    （config.ini 的 [fetch] allow_private_hosts），生产环境必须留 false。
    """
    if allow_private:
        return True

    import ipaddress
    import socket

    host = urllib.parse.urlsplit(url or "").netloc.lower()
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    host = host.split(":")[0]
    if not host:
        return True
    if host in ("localhost", "localhost.localdomain"):
        raise FetchBlocked("拒绝访问本地地址", kind="private_host")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True          # 解析不了就不在这里拦（交给 HTTP 层报错）
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise FetchBlocked("拒绝访问内网地址（%s）" % addr,
                               kind="private_host")
    return True


def _size_guard(content):
    """响应体大小上限（5 MB）。"""
    if content is None:
        return None
    try:
        n = len(content)
    except TypeError:
        return content
    if n > 5 * 1024 * 1024:
        raise FetchBlocked("页面太大（超过 5 MB）", kind="too_large")
    return content


# ---------------------------------------------------------------- 主入口


def extract(url, min_chars=100, ua=None, allow_private=False,
            fetch_ua=None, timeout=None, max_bytes=None):
    """抓一个 URL，返回 ExtractResult。

    抛 ExtractionEmpty / FetchBlocked / FetchError 表示失败。

    fetch_ua / timeout / max_bytes 来自 config.ini 的 [fetch] 段——
    通用引擎必须用**我们自己**的下载器（§8.2 固定 Chrome UA + 超时 + 5MB
    上限）。trafilatura.fetch_url 读的是它自带的 config.ini，这些参数传不进去。
    """
    check_url(url)
    check_public_host(url, allow_private=allow_private)

    adapter = adapters_base.find_adapter(url)
    adapter_error = None
    if adapter is not None:
        # 匹配了就只走这个适配器，**不继续试别的站**（§8.1）
        try:
            result = adapter.extract(url)
            if result and result.messages:
                return result
            adapter_error = ExtractionEmpty(
                "适配器 %s 没取到正文" % adapter.name, kind="extraction_empty")
        except (ExtractionEmpty, FetchBlocked):
            raise
        except FetchError as e:
            # 适配器失败 → 自动降级 trafilatura（§16 风险表）；
            # 但记住原因，通用引擎也失败时用它来分级报错（"链接没了" vs "等会再试"）
            adapter_error = e
            # 链接本身没了（404/410）→ 不值得再走通用引擎
            if e.kind == "gone" or (e.status is not None and 400 <= e.status < 500
                                    and e.kind not in ("bad_url",)):
                raise
        except Exception as e:        # 适配器内部异常 → 降级到通用引擎
            adapter_error = ExtractionEmpty(
                "适配器 %s 异常：%s" % (adapter.name, str(e)[:120]),
                kind="adapter_error")

    try:
        return _extract_generic(url, min_chars=min_chars, fetch_ua=fetch_ua,
                                timeout=timeout, max_bytes=max_bytes,
                                allow_private=allow_private)
    except (ExtractionEmpty, FetchBlocked):
        if adapter_error is not None:
            raise adapter_error        # 通用引擎也不行 → 报适配器的原因（更有信息量）
        raise


def _extract_generic(url, min_chars=100, fetch_ua=None, timeout=None,
                     max_bytes=None, allow_private=False):
    """Level 2 / Level 3：trafilatura 通用引擎（HTML 由我们自己去取）。

    §8.2：「trafilatura 路径失败自动重试 1 次（换 UA）」——
    有些站对 UA 很敏感，换一个再试一次就能拿到正文。
    """
    if not HAS_TRAFILATURA:
        raise ExtractionEmpty("服务器未安装 trafilatura（导入错误：%s）"
                              % TRAFILATURA_ERROR, kind="no_engine")

    html = _download(url, ua=fetch_ua, timeout=timeout, max_bytes=max_bytes,
                     allow_private=allow_private)
    if not html:
        raise ExtractionEmpty("页面内容为空（对方站点可能已改版）",
                              kind="extraction_empty")

    md = _extract_from_html(html, url, min_chars)
    if md:
        return _build_generic_result(md, html, url)

    # ---- 换 UA 重试 1 次（§8.2）----
    alt_ua = _ALT_UA if (fetch_ua or "").strip() == _CHROME_UA else fetch_ua
    if alt_ua and alt_ua != fetch_ua:
        try:
            html = _download(url, ua=alt_ua, timeout=timeout,
                             max_bytes=max_bytes, allow_private=allow_private)
        except (ExtractionEmpty, FetchBlocked, FetchError):
            html = None
        if html:
            md = _extract_from_html(html, url, min_chars)
            if md:
                return _build_generic_result(md, html, url)

    raise ExtractionEmpty(
        "通用引擎返回 %d 字符（少于 %d），该站可能需要更新适配器"
        % (len(md or ""), min_chars), kind="extraction_empty")


def _extract_from_html(html, url, min_chars):
    """Level 2（precision）→ Level 3（recall）。返回 md 或 None。"""
    # Level 2：favor_precision
    md = _try_extract(html, url, favor_precision=True)
    # Level 3：favor_recall（precision 偶发抓空的兜底）
    if not md or len(md) < min_chars:
        md = _try_extract(html, url, favor_recall=True)
    _reset_caches()
    if not md or len(md.strip()) < min_chars:
        return None
    return md


def _build_generic_result(md, html, url):
    """通用引擎结果：正文 + 从 HTML 元数据里取标题。"""
    meta_title = None
    try:
        meta = _tr_metadata(html, default_url=url)
        if meta is not None:
            meta_title = getattr(meta, "title", None)
    except Exception:
        meta_title = None
    finally:
        _reset_caches()

    return ExtractResult(title=meta_title, messages=[("assistant", md)],
                         engine="fetch:trafilatura")


def _download(url, ua=None, timeout=None, max_bytes=None, allow_private=False,
              _hops=10):
    """用标准库取 HTML：固定 Chrome UA、超时、5 MB 上限、重定向逐跳校验。

    自己处理重定向（而不是交给 urllib 自动跟），是因为 §8.2 要求
    **每一跳**都做 SSRF 校验——自动跟随的话跳到内网就查不出来了。
    """
    from .adapters import base as ab

    if ua is None:
        ua = ab.CHROME_UA
    if timeout is None:
        timeout = ab.DEFAULT_TIMEOUT
    if max_bytes is None:
        max_bytes = ab.MAX_BODY_BYTES

    seen = set()
    for _ in range(_hops):
        if url in seen:
            raise ExtractionEmpty("重定向成环：%s" % url[:120], kind="redirect_loop")
        seen.add(url)
        # 每跳都重新校验：目标可能已经被换成内网地址
        check_public_host(url, allow_private=allow_private)

        status, text = ab.http(url, ua=ua, timeout=timeout, max_bytes=max_bytes,
                               want_location=True)
        if status is None:
            raise ExtractionEmpty("抓取失败：%s" % text[:120], kind="fetch_error")
        if 300 <= status < 400:
            loc = text            # want_location=True 时 text 就是 Location
            if not loc:
                raise ExtractionEmpty("重定向没有目标地址（HTTP %d）" % status,
                                      kind="redirect_no_target")
            url = urllib.parse.urljoin(url, loc)
            check_url(url)
            continue
        if status >= 400:
            kind = "gone" if status in (404, 410) else "http_%s" % status
            raise FetchError("HTTP %d" % status, status=status, kind=kind)
        _size_guard(text)
        return text
    raise ExtractionEmpty("重定向次数过多", kind="too_many_redirects")


def _try_extract(html, url, favor_precision=False, favor_recall=False):
    """调 trafilatura.extract，异常一律当空（不让它把 worker 打断）。"""
    try:
        return _tr_extract(
            html,
            url=url,
            output_format="markdown",
            include_formatting=True,     # 保留粗体/斜体
            include_links=True,          # 保留链接
            include_images=True,         # 保留远程图片
            include_tables=True,         # 保留表格
            include_comments=False,      # ← 硬要求：默认 True 会拼进评论区
            with_metadata=False,         # 元数据自己取
            favor_precision=favor_precision,
            favor_recall=favor_recall,
        )
    except Exception:
        return None


def _reset_caches():
    """每条处理完把 trafilatura 的缓存还回 RAM（§6.3）。"""
    if _tr_reset_caches is not None:
        try:
            _tr_reset_caches()
        except Exception:
            pass


# ---------------------------------------------------------------- 结果 → md


def result_to_markdown(result, url, title_hint=None):
    """把 ExtractResult 转成最终正文（md）。

    规则：
      * 适配器结果 → `## 我` / `## AI` 分段（§6.6.5）
      * 通用引擎结果 → **原文结构**，不加分段标题，只在正文没有标题行时补一个 H1（§5.1）
      * 末尾追加「## 相关链接」（§5.1）

    ⚠️ 通用引擎不能走 to_markdown()——那是适配器的对话格式，会把整篇文章
       包进一个 `## AI` 标题里（§5.1 的示例正文里没有这种东西）。
    ⚠️ 也只在正文**还没有**标题行时才补 H1——trafilatura 常已把文章标题输出成
       `# xxx`，再补一层会变成两个标题。
    """
    if result.engine == "fetch:trafilatura":
        body = result.text or ""
        h = (title_hint or "").strip()
        if h and not _starts_with_heading(body):
            body = "# %s\n\n%s" % (h, body)
    else:
        body = result.to_markdown() if result.messages else ""

    body = (body or "").strip("\n")
    if url:
        body += "\n\n## 相关链接\n\n- 原始地址：%s" % url
    return body + "\n"


def _starts_with_heading(body):
    """第一段非空内容是不是 markdown 标题。"""
    for line in (body or "").splitlines():
        s = line.strip()
        if not s:
            continue
        return s.startswith("#")
    return False


def make_title(result, url, domain, created):
    """按 §5.2.3 的四级优先级生成标题。"""
    if result.engine == "fetch:trafilatura":
        # 通用引擎：正文是文章，不能带 `## AI` 分段标题，
        # 否则标题兜底会挑中 "## AI"（§5.2.3 ③ 要的是首个标题/首句）。
        body = result.text or ""
    else:
        body = result.to_markdown() if result.messages else ""

    return title_mod.make_title(
        adapter_title=result.title,
        engine=result.engine,
        domain=domain,
        created=created,
        messages=result.messages,
        body=body,
    )

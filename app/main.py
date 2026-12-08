# -*- coding: utf-8 -*-
"""FastAPI 入口（方案 §14.3）

    uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1
    WorkingDirectory=/srv/idea/app

职责：
  * 挂载 /api 路由
  * 挂载静态页（/srv/idea/static）到 /
  * 启动后台 worker 线程（§8.1）

⚠️ **应用层零鉴权**——Basic Auth 全部由 nginx 完成（§12.2）。

启动方式有两种，两种都要能用：
    uvicorn main:app --host 127.0.0.1 --port 8000   ← systemd（WorkingDirectory=/srv/idea/app）
    uvicorn app.main:app --host 127.0.0.1 --port 8000 ← 本地开发（仓库根目录）
"""
import os as _os
import sys as _sys

if not __package__:
    # 以顶层模块方式运行（uvicorn main:app）——把父目录加进 sys.path，
    # 让本目录成为一个正规包，模块内的相对导入照常工作。
    _HERE = _os.path.dirname(_os.path.abspath(__file__))
    _PARENT = _os.path.dirname(_HERE)
    if _PARENT not in _sys.path:
        _sys.path.insert(0, _PARENT)
    __package__ = "app"

import errno
import os
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import get_config
from .routes import router
from .worker import start_worker

cfg = get_config()
cfg.ensure_dirs()

app = FastAPI(
    title="idea 采集站",
    description="个人 Idea 采集站 —— 目录即数据库（方案 idea-site-plan.md）",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
)


@app.middleware("http")
async def _no_cache_html(request: Request, call_next):
    """HTML 页面不缓存（方案 §13：add_header Cache-Control no-store）。
    这样改了 index.html 里的资源版本号（app.css?v=N）后，浏览器总能拿到最新页面，
    不会出现"改了 CSS 但浏览器还在用旧版本"的缓存问题。"""
    resp = await call_next(request)
    ct = resp.headers.get("content-type", "")
    if "text/html" in ct:
        resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp


@app.middleware("http")
async def _csrf_guard(request: Request, call_next):
    """拒绝跨站写请求（CSRF）。

    - 有 Sec-Fetch-Site 时只允许 same-origin / none；
    - 有 Origin 时要求 netloc 与 Host 完全一致；
    - 两者都没有（curl/TestClient/旧客户端）放行——应用层仍然零鉴权，
      鉴权由 nginx 负责；这里只堵浏览器跨站写。
    """
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        site = request.headers.get("sec-fetch-site")
        if site is not None and site not in ("same-origin", "none"):
            return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
        origin = request.headers.get("origin")
        if origin is not None:
            host = request.headers.get("host", "")
            if urlsplit(origin).netloc != host:
                return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def _reject_oversized_upload(request: Request, call_next):
    """写请求体早拒：别等 Starlette 把 multipart / JSON 体读完。

    上传（/api/uploads）看 upload_max_total_bytes + 1 MiB 容差；
    纯文本录入（/api/texts）看 upload_max_bytes（正文单条上限）+ 1 MiB 容差
    （1 MiB 留给 JSON 转义和中文字符膨胀）。没有 Content-Length（chunked /
    TestClient）时交给路由层逐项校验。
    """
    if request.method == "POST":
        path = request.url.path
        limit = 0
        if path == "/api/uploads":
            limit = cfg.upload_max_total_bytes + 1024 * 1024
        elif path == "/api/texts":
            limit = cfg.upload_max_bytes + 1024 * 1024
        if limit:
            raw = request.headers.get("content-length")
            if raw:
                try:
                    length = int(raw)
                except ValueError:
                    length = 0
                # 负数长度不是合法请求，直接当作 0 交路由层处理
                if length < 0:
                    length = 0
                if length > limit:
                    return JSONResponse({"detail": "请求体超过上限"},
                                        status_code=413)
    return await call_next(request)


app.include_router(router)


# ---------------------------------------------------------------- 静态页


def _mount_static():
    """挂载静态目录。目录不存在时先建一个空的，别让整个服务起不来。"""
    static_dir = cfg.static_dir
    try:
        os.makedirs(static_dir, exist_ok=True)
    except OSError:
        return False
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
    return True


@app.get("/api/")
def api_root():
    """API 索引（从 app.routes 反射，新增端点不用再手工维护这份清单）。"""
    api = []

    def walk(routes):
        # FastAPI 新版 include_router 是懒挂载（_IncludedRouter.original_router）；
        # 老版会把子路由直接摊平进 app.routes。两种都要能反射。
        for route in routes:
            sub = getattr(route, "original_router", None)
            if sub is not None:
                yield from walk(sub.routes)
                continue
            yield route

    for route in walk(app.routes):
        path = getattr(route, "path", "")
        if not path.startswith("/api/") or path == "/api/":
            continue
        methods = getattr(route, "methods", None) or set()
        for method in sorted(methods):
            if method in ("HEAD", "OPTIONS"):
                continue
            api.append("%s %s" % (method, path.replace("{id}", "<id>")))
    return JSONResponse({"name": "idea 采集站", "api": api})


# ⚠️ 静态挂载**必须放在所有路由之后**（§13/§14.3）：
#    Mount("/") 是前缀匹配，一旦它排在前面，Starlette 的「先匹配先用」
#    规则就会让所有 /api/* 请求落进静态目录 → 404。
#    路由表里 `app.include_router(router)` 在上面，/api/* 因此优先命中；
#    但 `/api/` 这条索引路由必须排在这个 Mount 前面才生效。
_MOUNTED = _mount_static()


# ---------------------------------------------------------------- 兜底


# 路径类 OSError 的 errno —— 这些都是"这个路径根本不存在/不合法"，
# 不是真的磁盘故障（磁盘真坏了应该让 500 暴露出来，别悄悄吞掉）。
_PATH_ERRNOS = {
    errno.ENOENT,    # No such file or directory
    errno.ENOTDIR,   # Not a directory
    errno.EINVAL,    # Invalid argument（Windows 的非法文件名字符）
    errno.ENAMETOOLONG,  # File name too long
}


@app.exception_handler(OSError)
async def _os_error_handler(request: Request, exc: OSError):
    """路径类 OSError → 404，而不是 500。

    ⚠️ Windows 上 StaticFiles 碰到非法文件名字符（比如 `/data:image/...`
    里的 `:`）会直接抛 OSError（WinError 123），默认会变成 500。
    这类请求本质是"没有这个资源"，回 404 才对（Linux 上本来也是 404）。

    ⚠️ 只拦路径类的 errno——真正的磁盘故障（EACCES / ENOSPC）仍然
    走 500，不要把"服务器出问题了"伪装成"文件不存在"。
    """
    if getattr(exc, "errno", None) in _PATH_ERRNOS:
        return JSONResponse({"detail": "没有这一条"}, status_code=404)
    raise exc


# ---------------------------------------------------------------- 生命周期


@app.on_event("startup")
def _startup():
    app.state.worker = start_worker(cfg)


@app.on_event("shutdown")
def _shutdown():
    w = getattr(app.state, "worker", None)
    if w is not None:
        w.stop()

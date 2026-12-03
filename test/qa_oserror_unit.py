# -*- coding: utf-8 -*-
"""单元级验证 OSError 处理器：只有路径类 errno 被转成 404，
真实磁盘故障（EACCES / ENOSPC / EIO）必须继续抛出去变成 500。
"""
import asyncio
import errno
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("IDEA_CONFIG", os.path.join(HERE, ".browser_env", "config.ini"))

from app.main import _os_error_handler, _PATH_ERRNOS  # noqa: E402

print("声明为「路径类」的 errno:")
for name in ("ENOENT", "ENOTDIR", "EINVAL", "ENAMETOOLONG"):
    print("  %-14s = %d" % (name, getattr(errno, name)))
print("  _PATH_ERRNOS 集合 =", sorted(_PATH_ERRNOS))

CASES = [
    (errno.ENOENT, "文件不存在", 404),
    (errno.ENOTDIR, "路径中间不是目录", 404),
    (errno.EINVAL, "非法路径参数（Windows 非法文件名字符）", 404),
    (errno.ENAMETOOLONG, "文件名过长", 404),
    (errno.EACCES, "权限不足（真磁盘故障）", 500),
    (errno.ENOSPC, "磁盘满（真磁盘故障）", 500),
    (errno.EIO, "I/O 错误（真磁盘故障）", 500),
    (errno.EBUSY, "设备忙（真磁盘故障）", 500),
]


async def run():
    print("\n%-28s %-8s %-8s %s" % ("errno", "期望状态", "实际", "结论"))
    print("-" * 74)
    ok = True
    for e, note, expect in CASES:
        exc = OSError(e, os.strerror(e))
        try:
            resp = await _os_error_handler(None, exc)
            got = resp.status_code
            concl = "OK" if got == expect else "*** 不符预期 ***"
            if got != expect:
                ok = False
        except OSError:
            got = 500
            concl = "OK（继续抛出 → 500）" if expect == 500 else "*** 不符预期 ***"
            if expect != 500:
                ok = False
        print("%-28s %-8s %-8s %s" % (note, expect, got, concl))
    return ok


allok = asyncio.run(run())

# 反向检查：有没有把 errno 放错集合
print("\n反向检查（不应出现在 _PATH_ERRNOS 里）:")
for name in ("EACCES", "ENOSPC", "EIO", "EPERM", "EROFS", "EBUSY"):
    v = getattr(errno, name, None)
    if v is None:
        continue
    in_set = v in _PATH_ERRNOS
    print("  %-10s %-4s %s" % (name, v, "*** 误入集合 ***" if in_set else "OK 不在集合里"))
    if in_set:
        allok = False

# 确认 _PATH_ERRNEWS 里的 errno 都是"路径不存在"语义
print("\n集合语义检查:")
for v in sorted(_PATH_ERRNOS):
    print("  %-4d %s" % (v, os.strerror(v)))

print("\n结论:", "全部通过" if allok else "*** 有不符预期项 ***")
sys.exit(0 if allok else 1)

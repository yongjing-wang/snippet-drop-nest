#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
qa_prod_write.py —— 线上实例（idea.flexpal.com.cn）**写操作**测试 · 第二阶段

覆盖「提交 → 抓取 → 移入回收站 → 恢复 → 再删 → 彻底删除」的完整闭环，
以及提交接口的入参校验。

原则
  1. **每一条测试数据都必须清理干净**：本脚本只操作**自己创建**的 id，
     绝不碰线上已有条目（线上那 4 条不是本会话创建的，见报告）。
  2. **可恢复**：任何一步失败，finally 里都会把本脚本创建的 id 全部
     走一遍「移入回收站 → 彻底删除」，保证 /srv/idea/data 不留残留。
  3. **不打印凭据**：密码只从 app/config.ini 读进内存。
  4. **期望值来自本地源码**：app/routes.py / app/store.py。

用法
    python test/qa_prod_write.py         # 正常跑
    python test/qa_prod_write.py -v      # 打印每条期望/实测
"""
from __future__ import annotations

import argparse
import base64
import configparser
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://idea.flexpal.com.cn"
HOST = "idea.flexpal.com.cn"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
UA += "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# 用于测试的抓取目标：
#   - 必须是**公网**地址（allow_private_hosts=false，内网会被拒）
#   - 正文要够长（min_content_chars=100，否则判失败）
#   - 必须是稳定可抓的站点，不能是短命页面
TEST_URL = "https://docs.tinyusb.org/en/latest/"

VERBOSE = False
RESULTS: list[dict] = []
CREATED_IDS: set[str] = set()      # 本脚本创建的 id（用于兜底清理）
SESSION: requests.Session | None = None
SHA_BEFORE_TRASH: str | None = None   # 本脚本条目入回收站前的 sha256


# ---------------------------------------------------------------- 基础设施


def _redact(s: str) -> str:
    """把可能出现的凭据从输出里抹掉。"""
    if not s:
        return ""
    if SESSION is not None:
        pw = SESSION.auth[1] if SESSION.auth else ""
        if pw:
            s = s.replace(pw, "***")
    return s[:300]


def check(group: str, name: str, ok, expected, actual, severity="") -> bool:
    sev = severity or "一般"
    RESULTS.append(dict(group=group, name=name, ok=bool(ok),
                        expected=str(expected), actual=str(actual),
                        severity=sev))
    mark = "PASS" if ok else "FAIL"
    if ok:
        print(f"  [{mark}] {name}")
    else:
        print(f"  [{mark}] {name}")
        print(f"         期望: {expected}")
        print(f"         实测: {actual}")
    if VERBOSE:
        print(f"         · {actual}")
    return bool(ok)


def section(title: str) -> None:
    print(f"\n[{title}]")


def load_creds():
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "app" / "config.ini", encoding="utf-8")
    return cfg.get("auth", "username"), cfg.get("auth", "password")


def api(method: str, path: str, **kw):
    """带凭据调 API；连接层错误重试，HTTP 状态码不重试。"""
    kw.setdefault("timeout", 30)
    last = None
    for i in range(3):
        try:
            return SESSION.request(method, BASE + path, **kw)
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            last = e
            if i < 2:
                time.sleep(1.5 * (i + 1))
    raise last


def api_json(method: str, path: str, **kw):
    r = api(method, path, **kw)
    try:
        return r, r.json()
    except ValueError:
        return r, {}


def parse_fm(md_text: str) -> dict:
    """解析 markdown 的 front-matter（app/frontmatter.py 的镜像，只读）。

    ⚠️ 线上没有暴露「单条 JSON」的接口：GET /api/items/<id> 返回的是
    **markdown 纯文本**（routes.py:237 PlainTextResponse），state 之类
    的结构化字段只在 GET /api/items 列表里。所以断言单条状态必须
    走列表接口，或者解析这里的前置元数据。
    """
    fields: dict = {}
    if not md_text.startswith("---"):
        return fields
    end = md_text.find("\n---", 3)
    if end < 0:
        return fields
    for line in md_text[3:end].split("\n"):
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        v = v.strip()
        if v.startswith('"') and v.endswith('"') and len(v) >= 2:
            try:
                v = json.loads(v)
            except ValueError:
                pass
        elif v.startswith("[") and v.endswith("]"):
            try:
                v = json.loads(v)
            except ValueError:
                pass
        fields[k.strip()] = v
    return fields


def item_state(id_: str) -> str | None:
    """从 GET /api/items 列表里查某一条的 state（列表才有 state 字段）。"""
    r, b = api_json("GET", "/api/items?limit=200")
    if r.status_code != 200:
        return None
    for it in b.get("items", []):
        if it.get("id") == id_:
            return it.get("state")
    return None


# ---------------------------------------------------------------- 清理兜底


def cleanup_all() -> list[str]:
    """把本脚本创建的所有 id 彻底删除（移入回收站 → 彻底删除）。

    返回实际执行的动作描述列表（用于报告里声明清理结果）。
    """
    acts: list[str] = []
    for id_ in sorted(CREATED_IDS):
        # 先确认它还在哪：done/ 还是 failed/
        r, _ = api_json("GET", f"/api/items/{id_}")
        if r.status_code == 200:
            r2, _ = api_json("DELETE", f"/api/items/{id_}")
            acts.append(f"{id_}: 移入回收站 → {r2.status_code}")
        # 回收站里可能已经有（第一次 delete 成功，或之前就删过）
        r3, body = api_json("GET", "/api/trash?limit=200")
        if r3.status_code == 200:
            hit = [it for it in body.get("items", []) if it.get("id") == id_]
            if hit:
                r4, _ = api_json("DELETE", f"/api/trash/{id_}")
                acts.append(f"{id_}: 彻底删除 → {r4.status_code}")
    return acts


# ---------------------------------------------------------------- 1 提交校验


def sec_submit_validation() -> None:
    section("1 提交接口入参校验（期望取自 app/routes.py:81-136）")

    # 空数组 → 400（routes.py:91）
    r, b = api_json("POST", "/api/links", json={"urls": []})
    check("提交", "空 urls 数组 → 400（routes.py:91 没有可提交的链接）",
          r.status_code == 400, 400, f"{r.status_code} | {_redact(r.text)}")

    # 超过 max_urls=20 → 400（routes.py:93）
    r, b = api_json("POST", "/api/links",
                    json={"urls": ["https://example.org/%d" % i
                                   for i in range(21)]})
    check("提交", "21 条 URL（> max_urls=20）→ 400",
          r.status_code == 400, 400, f"{r.status_code} | {_redact(r.text)}")

    # 非法 scheme → rejected（不是 400，是 200 + rejected 列表）
    r, b = api_json("POST", "/api/links",
                    json={"urls": ["ftp://example.org/x",
                                   "file:///etc/passwd",
                                   "javascript:alert(1)"]})
    ok = (r.status_code == 200 and len(b.get("rejected", [])) == 3
          and not b.get("accepted"))
    check("提交", "ftp/file/javascript 三种非法 scheme → 全部 rejected（200）",
          ok, "200 且 rejected=3、accepted=0",
          f"{r.status_code} | rejected={len(b.get('rejected', []))} "
          f"accepted={len(b.get('accepted', []))} | {_redact(r.text)}")

    # 无点的 host → invalid_url
    r, b = api_json("POST", "/api/links", json={"urls": ["https://localhost/x"]})
    rej = b.get("rejected", [])
    ok = r.status_code == 200 and rej and rej[0].get("reason") == "invalid_url"
    check("提交", "host 无点（localhost）→ rejected/invalid_url",
          ok, "rejected 且 reason=invalid_url",
          f"{r.status_code} | {_redact(r.text)}")

    # 这些 rejected 不该留下任何条目
    r, b = api_json("GET", "/api/items?limit=200")
    n_items = len(b.get("items", []))
    print(f"  · 当前库内条目数（含线上原有）：{n_items}")


# ---------------------------------------------------------------- 2 提交→抓取


def sec_submit_and_fetch() -> str | None:
    section("2 提交链接 → 后台抓取 → done")

    # 唯一化：加一个 query 参数，保证不会与线上已有条目重复，
    # 也保证本次测试的 URL 是「新的」。
    url = TEST_URL + "?qa_probe=%d" % int(time.time())
    r, b = api_json("POST", "/api/links", json={"urls": [url]})
    ok = r.status_code == 200 and len(b.get("accepted", [])) == 1
    check("提交", "新链接被接受（accepted=1）", ok,
          "200 且 accepted=1",
          f"{r.status_code} | {_redact(r.text)}")
    if not ok:
        return None
    id_ = b["accepted"][0]["id"]
    CREATED_IDS.add(id_)
    print(f"  · 本次创建的 id：{id_}")

    # 重复提交同一条 → duplicated（routes.py:106-109）
    r2, b2 = api_json("POST", "/api/links", json={"urls": [url]})
    dup = b2.get("duplicated", [])
    ok = (r2.status_code == 200 and len(dup) == 1
          and dup[0].get("id") == id_)
    check("提交", "同一链接重复提交 → duplicated（不产生新条目）", ok,
          "duplicated 且 id 相同",
          f"{r2.status_code} | {_redact(r2.text)}")

    # 等抓取完成：轮询 /api/items 列表查 state。
    # ⚠️ GET /api/items/<id> 返回的是 markdown 正文（routes.py:237
    #    PlainTextResponse），里面**没有** state 字段；state 只在
    #    GET /api/items 列表里（_item_json, routes.py:203-214）。
    #    条目还在队列里时，两个接口都是 404。
    state = None
    deadline = time.time() + 120
    while time.time() < deadline:
        state = item_state(id_)
        if state in ("done", "pulled", "failed"):
            break
        time.sleep(3)
    check("抓取", "链接在 120s 内被抓取到终态（done / failed）",
          state in ("done", "pulled", "failed"), "done/failed", str(state))

    if state not in ("done", "pulled"):
        r4, b4 = api_json("GET", "/api/items?limit=200")
        detail = [it for it in b4.get("items", []) if it.get("id") == id_]
        print(f"  · 条目详情：{_redact(json.dumps(detail, ensure_ascii=False))}")
        return id_

    # 正文可取（markdown），front-matter 字段齐全
    r4 = api("GET", f"/api/items/{id_}")
    text = r4.text
    fm = parse_fm(text)
    global SHA_BEFORE_TRASH
    SHA_BEFORE_TRASH = fm.get("sha256")
    ok = (r4.status_code == 200
          and fm.get("source", "").startswith("https://docs.tinyusb.org/")
          and int(fm.get("words") or 0) >= 100
          and bool(fm.get("sha256")))
    check("抓取", "正文已抓到（front-matter source 正确、words≥100、有 sha256）",
          ok, "source 正确且 words≥100",
          f"{r4.status_code} | words={fm.get('words')} "
          f"source={fm.get('source')!r} title={fm.get('title')!r}")

    # 完整正文可取，含 front-matter
    ok = (r4.status_code == 200 and "---" in text[:400]
          and "source:" in text[:600] and "sha256:" in text[:600]
          and "text/markdown" in r4.headers.get("Content-Type", ""))
    check("正文", "GET /api/items/<id> 返回完整 markdown（含 front-matter）",
          ok, "200 且含 front-matter",
          f"{r4.status_code} | Content-Type={r4.headers.get('Content-Type')!r} "
          f"| 长度={len(text)}")

    # 队列应已清空（抓完就不该还留在 queue）
    r6, b6 = api_json("GET", "/api/health")
    print(f"  · health：{_redact(json.dumps(b6, ensure_ascii=False))}")
    return id_


# ---------------------------------------------------------------- 3 回收站闭环


def sec_trash_lifecycle(id_: str) -> None:
    section("3 回收站闭环（删除 → 恢复 → 再删 → 彻底删除）")

    # 3.1 移入回收站
    r = api("DELETE", f"/api/items/{id_}")
    check("回收站", "DELETE /api/items/<id> → 200（移入回收站，非删正文）",
          r.status_code == 200, 200, f"{r.status_code} | {_redact(r.text)}")

    # 移入回收站后，正文应该在 trash/ 里（GET /api/items/<id> 找不到它了）
    r = api("GET", f"/api/items/{id_}")
    check("回收站", "移入回收站后 /api/items/<id> → 404（正文不再出现在 done/）",
          r.status_code == 404, 404, f"{r.status_code}")

    # 3.2 回收站列表里应有它，且带 days_left / original_state
    r, b = api_json("GET", "/api/trash?limit=200")
    hit = [it for it in b.get("items", []) if it.get("id") == id_]
    check("回收站", "回收站列表包含该条目", bool(hit), "包含",
          f"total={b.get('total')} | {_redact(json.dumps(hit, ensure_ascii=False))}")
    if hit:
        it = hit[0]
        check("回收站", "回收站条目含 days_left（距自动清理天数）",
              "days_left" in it, "存在", f"days_left={it.get('days_left')}")
        check("回收站", "days_left ≤ trash_keep_days=30 且 ≥ 0",
              isinstance(it.get("days_left"), int)
              and 0 <= it["days_left"] <= 30, "0~30",
              str(it.get("days_left")))
        check("回收站", "original_state == done（来源状态被记录）",
              it.get("original_state") == "done", "done",
              str(it.get("original_state")))
        check("回收站", "trashed_at 非空（删除时间被记录）",
              bool(it.get("trashed_at")), "非空",
              str(it.get("trashed_at")))

    # 3.3 恢复
    r, b = api_json("POST", f"/api/trash/{id_}/restore")
    ok = r.status_code == 200 and b.get("ok") is True
    check("回收站", "POST /api/trash/<id>/restore → 200 且 ok=true", ok,
          "200 / ok=true", f"{r.status_code} | {_redact(r.text)}")
    check("回收站", "恢复后 state 回 done", b.get("state") == "done", "done",
          str(b.get("state")))

    # 恢复后正文又能取到，且 sha256 不变
    r = api("GET", f"/api/items/{id_}")
    fm = parse_fm(r.text)
    sha_before = fm.get("sha256")
    ok = r.status_code == 200 and bool(sha_before)
    check("回收站", "恢复后 /api/items/<id> 又能取到（200，含 front-matter）",
          ok, "200 且能解析出 sha256",
          f"{r.status_code} | sha256={sha_before!r} | 长度={len(r.text)}")

    # 列表里的 state 应回到 done（state 只在列表接口里）
    st = item_state(id_)
    check("回收站", "恢复后 /api/items 列表里 state == done", st == "done",
          "done", str(st))

    # 正文内容在恢复前后应当一致（恢复只是搬文件，不改内容）
    check("回收站", "恢复后正文 sha256 与入回收站前一致",
          bool(sha_before) and sha_before == SHA_BEFORE_TRASH, "一致",
          f"恢复后={sha_before!r} 恢复前={SHA_BEFORE_TRASH!r}")

    # 回收站里不该再有它
    r, b = api_json("GET", "/api/trash?limit=200")
    hit = [it for it in b.get("items", []) if it.get("id") == id_]
    check("回收站", "恢复后回收站列表不再包含它", not hit, "不包含",
          f"total={b.get('total')}")

    # 3.4 再删一次 → 进回收站
    r = api("DELETE", f"/api/items/{id_}")
    check("回收站", "第二次 DELETE /api/items/<id> → 200（再次入回收站）",
          r.status_code == 200, 200, f"{r.status_code}")

    # 3.5 彻底删除
    r = api("DELETE", f"/api/trash/{id_}")
    check("回收站", "DELETE /api/trash/<id> → 200（彻底删除正文，不可恢复）",
          r.status_code == 200, 200, f"{r.status_code} | {_redact(r.text)}")

    # 彻底删除后：回收站里没有、items 里没有
    r, b = api_json("GET", "/api/trash?limit=200")
    hit = [it for it in b.get("items", []) if it.get("id") == id_]
    check("回收站", "彻底删除后回收站不再包含它", not hit, "不包含",
          f"total={b.get('total')}")

    r = api("GET", f"/api/items/{id_}")
    check("回收站", "彻底删除后 /api/items/<id> → 404", r.status_code == 404,
          404, f"{r.status_code}")

    # 3.6 不存在的 id
    r = api("DELETE", "/api/trash/20200101-000000-dead")
    check("回收站", "彻底删除不存在的 id → 404", r.status_code == 404, 404,
          f"{r.status_code} | {_redact(r.text)}")

    r = api("POST", "/api/trash/20200101-000000-dead/restore")
    check("回收站", "恢复不存在的 id → 404", r.status_code == 404, 404,
          f"{r.status_code} | {_redact(r.text)}")

    # 3.7 id 格式合法性（app/store.py:482 valid_id + routes.py:60 _check_id）
    #
    # ⚠️ 上一版我拿 "not-a-valid-id" 当非法 id，实际它是**合法**的：
    #   _ID_RE = ^[0-9A-Za-z_.-]{1,64}$   —— 字母和连字符都在白名单里，
    #   所以服务端返回 404（格式合法但没这一条）是**正确**行为。
    # 真正非法的只有三类：① 含白名单外的字符 ② 含 ".." ③ 长度 > 64。
    from urllib.parse import quote

    # ① 格式合法但库中没有 → 404（不是 400）
    r = api("DELETE", "/api/items/not-a-valid-id")
    check("回收站", "格式合法但不存在的 id → 404（不是 400）",
          r.status_code == 404, 404, f"{r.status_code} | {_redact(r.text)}")

    # ② 单段路径 + 非法字符 → 400（命中 /api/items/{id}，走到 _check_id）
    for raw, label in (("id with space", "含空格"),
                       ("id?query=1", "含问号"),
                       ("a" * 65, "长度 65 > 64")):
        enc = quote(raw, safe="")
        r = api("DELETE", f"/api/items/{enc}")
        check("回收站", f"非法 id（{label}）→ 400（_check_id 拦截）",
              r.status_code == 400, 400,
              f"{r.status_code} | {_redact(r.text)[:120]}")

    # ③ 含斜杠的 id → 405，**不是** 400。
    #
    # ⚠️ 上一版我按「非法 id 一律 400」来断言，实测是 405，查清了原因：
    #   %2F 在**路由之前**就被解码成真正的 "/"，于是
    #   /api/items/a/b 不再匹配 /api/items/{id}（单段路径），而是落到
    #   main.py:77 挂载的 StaticFiles("/", html=True) 上——Starlette 的
    #   StaticFiles 只允许 GET/HEAD，其他动词一律 405。
    #   对照证据：DELETE /app.js 同样 405。
    #   → 结论：**请求根本没进 _check_id**，被更外层拦下了，且没有泄露任何
    #     文件内容（见下方「路径穿越」一组）。
    #   这比 400 更早拦截，是安全的；不是缺陷。
    for raw, label in (("id/with/slash", "含斜杠"),
                       ("../etc/passwd", "含路径穿越 ..")):
        enc = quote(raw, safe="")
        r = api("DELETE", f"/api/items/{enc}")
        check("回收站", f"含斜杠的 id（{label}）→ 405（被静态挂载拦下，非 _check_id）",
              r.status_code == 405, 405,
              f"{r.status_code} | {_redact(r.text)[:120]}")

    # ④ 路径穿越**读不到任何文件**——这是安全性的真正断言
    for p, label in (("/api/items/..%2F..%2Fetc%2Fpasswd", "多层穿越"),
                      ("/etc/passwd", "直连 /etc/passwd"),
                      ("/../app/config.ini", "穿越读 config.ini")):
        r = api("GET", p)
        leaked = ("root:" in r.text or "[auth]" in r.text
                  or "password" in r.text.lower())
        check("回收站", f"路径穿越读文件被拒且无内容泄露（{label}）",
              r.status_code in (400, 404) and not leaked,
              "4xx 且无敏感内容",
              f"{r.status_code} | body[{len(r.text)}B] 泄露={leaked}")

    # 同一个校验也管 DELETE /api/trash/<id> 和 restore
    enc = quote("id with space", safe="")
    r = api("DELETE", f"/api/trash/{enc}")
    check("回收站", "非法 id 调 DELETE /api/trash/<id> → 400",
          r.status_code == 400, 400, f"{r.status_code} | {_redact(r.text)[:120]}")

    r = api("POST", f"/api/trash/{enc}/restore")
    check("回收站", "非法 id 调 POST /api/trash/<id>/restore → 400",
          r.status_code == 400, 400, f"{r.status_code} | {_redact(r.text)[:120]}")


# ---------------------------------------------------------------- 4 清理核对


def sec_cleanup_verify() -> None:
    section("4 清理核对（/srv/idea/data 是否只剩原有条目）")

    r, b = api_json("GET", "/api/items?limit=200")
    items = b.get("items", [])
    leftovers = [it for it in items if it.get("id") in CREATED_IDS]
    check("清理", "本脚本创建的条目已全部从 /api/items 消失",
          not leftovers, "0 条残留",
          f"残留 {len(leftovers)} 条：{[x.get('id') for x in leftovers]}")

    r, b = api_json("GET", "/api/trash?limit=200")
    left_trash = [it for it in b.get("items", []) if it.get("id") in CREATED_IDS]
    check("清理", "本脚本创建的条目已全部从 /api/trash 消失",
          not left_trash, "0 条残留",
          f"残留 {len(left_trash)} 条：{[x.get('id') for x in left_trash]}")

    r, b = api_json("GET", "/api/health")
    print(f"  · health（清理后）：{_redact(json.dumps(b, ensure_ascii=False))}")
    r, b = api_json("GET", "/api/stats")
    print(f"  · stats（清理后）：{_redact(json.dumps(b, ensure_ascii=False))}")
    print(f"  · 库内现存条目（**非本脚本创建**）：{len(items)} 条")
    for it in items:
        print(f"      {it.get('id')} | {it.get('state')} | "
              f"{(it.get('source') or '')[:70]}")


# ---------------------------------------------------------------- main


def main() -> int:
    global VERBOSE, SESSION

    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    VERBOSE = args.verbose

    user, password = load_creds()
    SESSION = requests.Session()
    SESSION.auth = (user, password)
    SESSION.headers["User-Agent"] = UA

    print("=" * 70)
    print("qa_prod_write.py —— 线上写操作测试（提交 / 回收站闭环）")
    print(f"目标：{BASE}")
    print("=" * 70)

    created = None
    try:
        sec_submit_validation()
        created = sec_submit_and_fetch()
        if created:
            sec_trash_lifecycle(created)
        else:
            check("回收站", "因抓取未成功，跳过回收站闭环", False,
                  "完整闭环", "抓取失败", "严重")
    finally:
        acts = cleanup_all()
        if acts:
            print("\n[兜底清理] 本脚本创建的 id 的清理动作：")
            for a in acts:
                print(f"  · {a}")
        sec_cleanup_verify()

    # ---------------------------------------------------------------- 汇总
    npass = sum(1 for r in RESULTS if r["ok"])
    nfail = len(RESULTS) - npass
    print("\n" + "=" * 70)
    print(f"第二阶段小结：{npass} 通过 / {nfail} 失败（共 {len(RESULTS)} 项）")
    if nfail:
        print("\n失败项：")
        for r in RESULTS:
            if not r["ok"]:
                print(f"  !! [{r['severity']}] [{r['group']}] {r['name']}")
                print(f"       期望: {r['expected']}")
                print(f"       实测: {r['actual']}")
    # 证据文件
    stamp = int(time.time())
    out = ROOT / "test" / ("qa_prod_write_%d.json" % stamp)
    out.write_text(json.dumps(dict(
        target=BASE, when=stamp, results=RESULTS,
        passed=npass, failed=nfail,
    ), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n证据文件：{out.name}")
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())

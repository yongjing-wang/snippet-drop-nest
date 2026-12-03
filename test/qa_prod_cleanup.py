#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
qa_prod_cleanup.py —— 把线上库清空（用户已确认：4 条均为测试残留，全部清空）

流程（与前端「彻底删除」按钮完全一致）：
    DELETE /api/items/<id>    → 移入回收站
    DELETE /api/trash/<id>    → 彻底删除正文（不可恢复）

注意：done/ 来源的条目在彻底删除时会写 gone 日志（app/store.py:389-405，
§11.5「先写 gone 日志，再删文件」），所以 /api/stats 的 gone_logs 会从 0
变成 1——这是设计如此、不可撤销。failed/ 来源的不写 gone 日志。

用法
    python test/qa_prod_cleanup.py          # 执行清理
    python test/qa_prod_cleanup.py --dry    # 只看会删什么，不动手
"""
from __future__ import annotations

import argparse
import configparser
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://idea.flexpal.com.cn"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def load_creds():
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / "app" / "config.ini", encoding="utf-8")
    return cfg.get("auth", "username"), cfg.get("auth", "password")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只列出将删除的条目")
    args = ap.parse_args()

    user, password = load_creds()
    s = requests.Session()
    s.auth = (user, password)
    s.headers["User-Agent"] = UA

    def j(method, path):
        r = s.request(method, BASE + path, timeout=30)
        try:
            return r, r.json()
        except ValueError:
            return r, {}

    print("=" * 68)
    print("qa_prod_cleanup.py —— 清空线上库"
          + ("（DRY RUN，不动手）" if args.dry else ""))
    print("=" * 68)

    r, b = j("GET", "/api/health")
    print("\n[清理前] health：%s" % json.dumps(b, ensure_ascii=False))
    r, b = j("GET", "/api/stats")
    print("[清理前] stats ：%s" % json.dumps(b, ensure_ascii=False))

    r, b = j("GET", "/api/items?limit=200")
    items = b.get("items", [])
    print("\n[待清理] /api/items 共 %d 条：" % len(items))
    for it in items:
        print("  · %s | %-6s | %-46s | %s"
              % (it.get("id"), it.get("state"),
                 (it.get("source") or "")[:46], (it.get("title") or "")[:24]))

    r, b = j("GET", "/api/trash?limit=200")
    trash = b.get("items", [])
    print("[待清理] /api/trash 共 %d 条：" % len(trash))
    for it in trash:
        print("  · %s | %-6s | %s"
              % (it.get("id"), it.get("original_state"),
                 (it.get("source") or "")[:60]))

    if args.dry:
        print("\nDRY RUN 结束，未做任何改动。")
        return 0

    # ---- 1. 全部移入回收站 ------------------------------------------------
    print("\n[步骤 1] 移入回收站")
    for it in items:
        id_ = it.get("id")
        r = s.delete(BASE + "/api/items/%s" % id_, timeout=30)
        print("  · %s → DELETE /api/items/%s = %s"
              % (id_, id_, r.status_code))

    # ---- 2. 回收站里的（含步骤 1 移入的 + 原本就在的）全部彻底删除 --------
    print("\n[步骤 2] 彻底删除（写 gone 日志后删正文）")
    r, b = j("GET", "/api/trash?limit=200")
    for it in b.get("items", []):
        id_ = it.get("id")
        r = s.delete(BASE + "/api/trash/%s" % id_, timeout=30)
        print("  · %s → DELETE /api/trash/%s = %s"
              % (id_, id_, r.status_code))

    # ---- 3. 复核：各目录都要空 ------------------------------------------
    print("\n[步骤 3] 复核")
    ok = True

    r, b = j("GET", "/api/items?limit=200")
    n_items = len(b.get("items", []))
    print("  · /api/items  → %d 条" % n_items)
    if n_items:
        ok = False
        for it in b.get("items", []):
            print("      残留：%s | %s" % (it.get("id"),
                                          (it.get("source") or "")[:60]))

    r, b = j("GET", "/api/trash?limit=200")
    n_trash = len(b.get("items", []))
    print("  · /api/trash  → %d 条" % n_trash)
    if n_trash:
        ok = False
        for it in b.get("items", []):
            print("      残留：%s | %s" % (it.get("id"),
                                          (it.get("source") or "")[:60]))

    r, b = j("GET", "/api/health")
    print("  · health：%s" % json.dumps(b, ensure_ascii=False))
    q, dn, fl, tr = (b.get("queue"), b.get("done"), b.get("failed"),
                     b.get("trash"))
    if q or dn or fl or tr:
        ok = False
        print("      ⚠ 计数非零：queue=%s done=%s failed=%s trash=%s"
              % (q, dn, fl, tr))

    r, b = j("GET", "/api/stats")
    print("  · stats ：%s" % json.dumps(b, ensure_ascii=False))
    if b.get("total_words"):
        ok = False
        print("      ⚠ total_words 非零：%s" % b.get("total_words"))

    print("\n" + "=" * 68)
    if ok:
        print("清理完成：/api/items、/api/trash 均为空，队列为空。")
        print("注：gone_logs 变为 %s 属正常（done 来源条目按 §11.5 先记 gone "
              "日志再删正文，不可撤销）。" % b.get("gone_logs"))
    else:
        print("⚠ 清理未完全成功，请检查上面的残留条目。")
    print("=" * 68)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

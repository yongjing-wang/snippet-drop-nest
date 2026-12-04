# -*- coding: utf-8 -*-
"""每日维护（方案 §14.6）——cron 每天跑一次，做五件事：

  1. **环形上限 200 条** → 删最旧的已拉走条目，先写 gone 日志（§11.5）
  2. `failed/` **数量上限 50 条** → 删最旧的失败条目（§11.7，不写 gone）
  3. 磁盘水位 > 85% → 强制清理（先删最旧的已拉走条目，不够再删未拉走的）
  4. `gone/` 日志按月轮转保留 12 个；清理残留的 `done/*.tmp` / `failed/*.tmp`
  5. 回收站（`trash/`）里超过 `trash_keep_days`（默认 30 天）的条目彻底删除
  6. 检查 TLS 证书剩余天数，少于 15 天就告警

⚠️ 第 1、2 条都是**数量上限**，**没有一条是"超期 N 天"**（决策 12）。

用法：
    python /srv/idea/app/maintain.py     ← systemd/cron（顶层模块方式）
    python -m app.maintain                ← 本地开发（仓库根目录）
"""
import datetime
import os
import socket
import ssl
import sys

if not __package__:
    _HERE = os.path.dirname(os.path.abspath(__file__))
    _PARENT = os.path.dirname(_HERE)
    if _PARENT not in sys.path:
        sys.path.insert(0, _PARENT)
    __package__ = "app"

from . import frontmatter, store
from .config import get_config

TLS_WARN_DAYS = 15


# ---------------------------------------------------------------- 环形上限


def enforce_ring_limit(cfg, dry_run=False):
    """done/ 里已拉走的条目超过 ring_limit → 删最旧的（§11.5）。

    只删**已拉走**的；未拉走的条目永不因上限被删。
    顺序按 id 前缀（= 创建时间），删最早创建的。
    """
    ids, pulled, _uploaded = store.state_of_done(cfg.done_dir)

    # 顺手清掉孤儿标记：.pulled 存在但 .md 已经没了（上次删除崩在中间）
    orphans = pulled - set(ids)
    for id_ in sorted(orphans):
        path = os.path.join(cfg.done_dir, "%s.pulled" % id_)
        try:
            os.remove(path)
        except OSError:
            pass

    old = sorted(i for i in ids if i in pulled)
    extra = len(old) - cfg.ring_limit
    if extra <= 0:
        return []
    removed = []
    for id_ in old[:extra]:
        if not dry_run:
            fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, id_))
            # ⚠️ 顺序铁律：先写 gone 日志，再删文件（§11.5）
            store.log_gone(cfg.gone_dir,
                           store.gone_record(id_, fm, reason="ring_limit"))
            store.remove_item(cfg.done_dir, id_, remove_pulled=True,
                              done_dir=cfg.done_dir)
            store.remove_upload(cfg.uploads_dir, id_)
        removed.append(id_)
    return removed


# ---------------------------------------------------------------- failed 上限


def enforce_failed_limit(cfg, dry_run=False):
    """failed/ 超过 failed_limit → 删最旧的（§11.7）。

    失败条目**不写 gone 日志**——它本来就没有正文，记它没有信息量。
    """
    ids = sorted(store.list_ids(cfg.failed_dir, ".md"))
    extra = len(ids) - cfg.failed_limit
    if extra <= 0:
        return []
    removed = []
    for id_ in ids[:extra]:
        if not dry_run:
            store.remove_item(cfg.failed_dir, id_)
        removed.append(id_)
    return removed


# ---------------------------------------------------------------- 上传保留上限


def enforce_upload_limit(cfg, dry_run=False):
    """上传条目超过 upload_max_items → 按 id 从旧到新删除。

    与 ring_limit 解耦：ring_limit 只处理 pulled 的 URL 条目；这里只处理
    带 done/<id>.upload 标记的上传文档。先写 gone 日志，再删 md/原文件/标记。
    dry_run 只返回将被删除的 id。
    """
    ids, _pulled, uploaded = store.state_of_done(cfg.done_dir)
    ordered = sorted(i for i in ids if i in uploaded)
    extra = len(ordered) - cfg.upload_max_items
    if extra <= 0:
        return []
    removed = []
    for id_ in ordered[:extra]:
        if not dry_run:
            fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, id_))
            store.log_gone(cfg.gone_dir,
                           store.gone_record(id_, fm, reason="upload_limit"))
            store.remove_item(cfg.done_dir, id_)
            store.remove_upload(cfg.uploads_dir, id_)
            store.remove_upload_marker(cfg.done_dir, id_)
            store.remove_archive(cfg.archives_dir, id_)
        removed.append(id_)
    return removed


# ---------------------------------------------------------------- 磁盘兜底


def enforce_disk_limit(cfg, dry_run=False):
    """磁盘水位 > disk_clean_pct → 强制清理（§11.3）。

    第一轮只删 URL 条目（先已拉走、再未拉走），**跳过上传件**；
    如果只剩上传件且仍然超阈值，把最旧的上传件移入回收站（不是硬删），
    以便 30 天内还能恢复。gone 日志带 format/filename/size。
    """
    pct = store.disk_usage_pct(cfg.data_dir)
    if pct < cfg.disk_clean_pct:
        return {"pct": pct, "removed": [], "trashed_uploads": []}

    removed = []
    trashed_uploads = []
    ids, pulled, uploaded = store.state_of_done(cfg.done_dir)
    old_pulled = sorted(i for i in ids if i in pulled and i not in uploaded)
    old_unpulled = sorted(i for i in ids
                          if i not in pulled and i not in uploaded)

    for id_ in old_pulled:
        if pct < cfg.disk_clean_pct:
            break
        if not dry_run:
            fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, id_))
            store.log_gone(cfg.gone_dir,
                           store.gone_record(id_, fm, reason="disk_cleanup"))
            store.remove_item(cfg.done_dir, id_, remove_pulled=True,
                              done_dir=cfg.done_dir)
            store.remove_upload(cfg.uploads_dir, id_)
        removed.append(id_)
        pct = store.disk_usage_pct(cfg.data_dir)

    for id_ in old_unpulled:
        if pct < cfg.disk_clean_pct:
            break
        if not dry_run:
            fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, id_))
            store.log_gone(cfg.gone_dir,
                           store.gone_record(id_, fm, reason="disk_cleanup"))
            store.remove_item(cfg.done_dir, id_, remove_pulled=True,
                              done_dir=cfg.done_dir)
            store.remove_upload(cfg.uploads_dir, id_)
        removed.append(id_)
        pct = store.disk_usage_pct(cfg.data_dir)

    # 只剩上传件：移入回收站，保留可恢复性。与 upload_max_items 不冲突——
    # 条目已经离开 uploads/，保留策略不会再看到它。
    for id_ in sorted(i for i in ids if i in uploaded):
        if pct < cfg.disk_clean_pct:
            break
        if not dry_run:
            fm = frontmatter.read_frontmatter(store.md_path(cfg.done_dir, id_))
            store.log_gone(cfg.gone_dir,
                           store.gone_record(id_, fm, reason="disk_cleanup"))
            store.trash_item(cfg, id_, "done",
                             store.md_path(cfg.done_dir, id_))
        trashed_uploads.append(id_)
        pct = store.disk_usage_pct(cfg.data_dir)

    return {"pct": pct, "removed": removed,
            "trashed_uploads": trashed_uploads}


# ---------------------------------------------------------------- gone 轮转


def rotate_gone_logs(cfg, dry_run=False):
    """gone/ 保留最近 gone_keep_months 个月的日志，多余的删（§11.4）。"""
    try:
        names = os.listdir(cfg.gone_dir)
    except OSError:
        return []
    logs = sorted(n for n in names if n.endswith(".log"))
    extra = len(logs) - cfg.gone_keep_months
    if extra <= 0:
        return []
    removed = []
    for name in logs[:extra]:
        if not dry_run:
            try:
                os.remove(os.path.join(cfg.gone_dir, name))
            except OSError:
                continue
        removed.append(name)
    return removed


# ---------------------------------------------------------------- tmp 清理


def cleanup_temp_files(cfg, older_than=86400):
    """清理残留的 .tmp 文件（超过 1 天的才删，§4.3）。"""
    removed = []
    for d in (cfg.done_dir, cfg.failed_dir, cfg.queue_dir, cfg.uploads_dir):
        removed += store.cleanup_tmp(d, older_than_seconds=older_than)
    return removed


# ---------------------------------------------------------------- TLS


def tls_days_left(host, port=443, timeout=6):
    """TLS 证书还剩多少天。取不到就返回 None（不报错）。"""
    if not host:
        return None
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                cert = ssock.getpeercert()
    except (OSError, ssl.SSLError, ValueError):
        return None
    not_after = (cert or {}).get("notAfter")
    if not not_after:
        return None
    try:
        dt = datetime.datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z")
    except ValueError:
        return None
    now = datetime.datetime.now(dt.tzinfo) if dt.tzinfo else datetime.datetime.now()
    return int((dt - now).days)


# ---------------------------------------------------------------- 主流程


def run_all(cfg=None, dry_run=False):
    """跑全部维护项，返回一个摘要字典（maintain.py / /api/health 都用）。"""
    cfg = cfg or get_config()
    cfg.ensure_dirs()
    summary = {
        "ring_removed": enforce_ring_limit(cfg, dry_run=dry_run),
        "failed_removed": enforce_failed_limit(cfg, dry_run=dry_run),
        "disk": enforce_disk_limit(cfg, dry_run=dry_run),
        # 保留策略放在磁盘兜底之后：磁盘已经移入 trash 的条目不再参与计数。
        "upload_pruned": len(enforce_upload_limit(cfg, dry_run=dry_run)),
        "gone_removed": rotate_gone_logs(cfg, dry_run=dry_run),
        "trash_removed": store.cleanup_trash(cfg, dry_run=dry_run),
        "tmp_removed": cleanup_temp_files(cfg),
        # 上传接口先写 data/uploads/、再写 done/ + 标记；崩在中间会留下
        # 没有 md/标记的原始文件。只清 1 天前的，避免误删正在写入的上传。
        # dry_run 也要报告将删哪些（与其它清理项一致）。
        "upload_orphans_removed": store.cleanup_orphan_uploads(
            cfg.uploads_dir, cfg.done_dir, dry_run=dry_run),
        "archive_orphans_removed": store.cleanup_orphan_archives(
            cfg.archives_dir, cfg.done_dir, dry_run=dry_run),
        "disk_pct": store.disk_usage_pct(cfg.data_dir),
    }
    days = tls_days_left(cfg.domain)
    summary["tls_days_left"] = days
    if days is not None and days < TLS_WARN_DAYS:
        summary["tls_warning"] = ("TLS 证书只剩 %d 天了，检查 certbot 续期是否正常"
                                  % days)
    return summary


def main():
    cfg = get_config()
    summary = run_all(cfg)
    print("maintain:", summary)
    if summary.get("tls_warning"):
        print("WARNING:", summary["tls_warning"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

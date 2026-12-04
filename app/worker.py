# -*- coding: utf-8 -*-
"""后台线程（方案 §8.1）——每 3 秒轮询一次 queue/，一轮处理一条。

    loop:
        files = listdir('queue/')
        if not files: sleep(3); continue
        for f in files[:1]:              # 一轮只处理一条，串行
            url = read(f)                # queue 里是裸 URL
            try:
                result = extract(url)    # 适配器优先，失败降级 trafilatura（§6.4）
                md     = to_markdown(result)
                write_done(f, md)
            except Exception as e:
                move_to_failed(f, e)
            finally:
                reset_caches()           # 必须，释放 trafilatura 缓存

**为什么串行**：每天 2 条，串行反而是优点——内存峰值只有一份，
2G 机器永远不会被并发打爆；失败重试天然不会雪崩。

状态转移全是原子改名（§4.3）：
    成功： queue/<id>.url → done/<id>.tmp → 写 done/<id>.md → 删 .tmp
    失败： queue/<id>.url → failed/<id>.tmp → 写 failed/<id>.md → 删 .tmp

**磁盘水位**：每处理一条**之前**查一次水位（§11.3）——
70% 暂停抓取，85% 以上触发强制清理。
"""
import json
import os
import threading
import time

from . import convert, frontmatter, store, tagger
from .adapters import base as adapters_base
from .adapters.base import FetchError

# 失败原因 → 人话建议（§8.3 的三级文案）
_HINTS = {
    "gone": "这个链接已经没了（对方站点已删除或分享已失效），不用重试。",
    "extraction_empty": "站点可能改版了，需要更新适配器；也可以稍后再试一次。",
    "adapter_error": "适配器出错了，稍后重试通常能好。",
    "private_host": "链接指向内网地址，出于安全考虑拒绝抓取。",
    "unsupported_scheme": "只支持 http/https 链接。",
    "bad_url": "链接格式有问题，检查一下有没有复制全。",
    "too_large": "页面太大，没有抓取。",
    "network": "网络不通，稍后重试。",
    "timeout": "超时，稍后重试。",
}


class Worker(threading.Thread):
    """后台抓取线程。"""

    daemon = True

    def __init__(self, config, logger=None):
        super().__init__(name="idea-worker")
        self.cfg = config
        self.log = logger or _default_logger(config)
        self._stop = threading.Event()

    # ---------------- 主循环 ----------------

    def run(self):
        interval = max(1.0, float(self.cfg.poll_interval))
        self.log("worker started, poll_interval=%ss" % interval)
        while not self._stop.is_set():
            try:
                worked = self.tick()
            except Exception as e:                    # noqa: BLE001
                self.log("worker tick error: %s: %s" % (type(e).__name__, e))
                worked = False
            if not worked:
                self._stop.wait(interval)
        self.log("worker stopped")

    def stop(self):
        self._stop.set()

    # ---------------- 一轮 ----------------

    def tick(self):
        """处理一条队列任务。返回 True 表示这轮干了活。"""
        cfg = self.cfg

        # 顺手清掉崩在中间留下的 .tmp（1 天前的才算残留，§4.3）。
        # maintain.py 是每日 cron，但没装 cron 的机器上也得有人收尸。
        now = time.time()
        if now - getattr(self, "_last_tmp_sweep", 0) > 3600:
            self._last_tmp_sweep = now
            try:
                for d in (cfg.done_dir, cfg.failed_dir):
                    store.cleanup_tmp(d, older_than_seconds=86400)
            except Exception:                        # noqa: BLE001
                pass

        ids = store.list_queue_ids(cfg.queue_dir)
        if not ids:
            return False
        # 运行中 data/ 可能被人工/清理脚本删掉；queue 能读到说明有任务，
        # 此时把 done/failed/trash/archives 等目标目录补回来，避免 WinError 3。
        cfg.ensure_dirs()
        ids.sort()                      # 先进先出
        id_ = ids[0]

        # 磁盘水位：写入前拦截（§11.3）
        pct = store.disk_usage_pct(cfg.data_dir)
        if pct >= cfg.disk_clean_pct:
            self.log("disk %.1f%% >= %.1f%% — pause fetching" %
                     (pct, cfg.disk_clean_pct))
            return False
        if pct >= cfg.disk_pause_pct:
            self.log("disk %.1f%% >= %.1f%% — pause fetching" %
                     (pct, cfg.disk_pause_pct))
            return False

        url = store.read_queue_url(cfg.queue_dir, id_)
        if not url:
            # 空文件：直接清掉，别卡住队列
            self._drop_queue(id_, reason="empty_queue_file")
            return True

        started = time.time()
        try:
            self._process(id_, url, started)
        except Exception as e:                        # noqa: BLE001
            self._fail(id_, url, e, started)
        return True

    # ---------------- 单条任务 ----------------

    def _process(self, id_, url, started):
        cfg = self.cfg
        # 直接调用 _process（测试/未来调用方）也不能假设目录存在。
        cfg.ensure_dirs()
        created = store.id_to_created(id_)
        domain = store.url_domain(url)

        # 1) 先原子改名占位，避免下一轮重复处理（§4.3）
        placeholder = os.path.join(cfg.done_dir, "%s.tmp" % id_)
        try:
            os.replace(os.path.join(cfg.queue_dir, "%s.url" % id_), placeholder)
        except OSError as e:
            raise RuntimeError("无法把队列文件移到 done/：%s" % e)

        # 2) 抓取（适配器 → trafilatura 兜底）
        #    fetch_ua / timeout / max_bytes 来自 [fetch] 段（决策 11：一切可调项
        #    都在 config.ini，代码里不写死）。
        #    适配器也共用同一套超时/UA/上限（§8.2）。
        adapters_base.set_fetch_defaults(timeout=cfg.read_timeout,
                                         ua=cfg.user_agent,
                                         max_bytes=cfg.max_body_bytes)
        try:
            result = convert.extract(
                url, min_chars=cfg.min_content_chars,
                allow_private=cfg.allow_private_hosts,
                fetch_ua=cfg.user_agent, timeout=cfg.read_timeout,
                max_bytes=cfg.max_body_bytes)
        except Exception as e:                        # noqa: BLE001
            convert._reset_caches()
            self._fail_from_placeholder(id_, url, e, created, placeholder,
                                        started=started, in_done=True)
            return

        # 3) 组装正文
        title = convert.make_title(result, url, domain, created)
        body = convert.result_to_markdown(result, url, title_hint=title)

        # 4) sha256 算的是 front-matter 之后的**全部正文**（§5.2）
        sha = frontmatter.sha256_of_body(body)
        words = frontmatter.count_words(body)

        # 5) 自动打标（失败不影响抓取，§5.4.7）
        tags = tagger.tag_one_safe(
            url, title, body, engine=result.engine,
            tagwords_path=cfg.tagwords_path,
            threshold=cfg.tag_threshold,
            max_tags=cfg.tag_max_tags,
            min_ratio=cfg.tag_min_ratio,
            title_bonus=cfg.tag_title_bonus,
            lead_bonus=cfg.tag_lead_bonus,
            max_chars=cfg.tag_max_chars,
        )

        meta = {
            "id": id_,
            "title": title,
            "source": url,
            "domain": domain,
            "created": created,
            "tags": tags,
            "tags_manual": False,
            "engine": result.engine,
            "words": words,
            "sha256": sha,
        }
        md = frontmatter.compose(meta, body)

        # 6) 原子写（tmp + os.replace），再删占位
        store.write_atomic(store.md_path(cfg.done_dir, id_), md)
        try:
            os.remove(placeholder)
        except OSError:
            pass

        self.log(json.dumps({
            "event": "fetched", "id": id_, "engine": result.engine,
            "chars": len(body), "words": words, "tags": tags,
            "elapsed_ms": int((time.time() - started) * 1000),
        }, ensure_ascii=False))
        convert._reset_caches()

    # ---------------- 失败路径 ----------------

    def _fail(self, id_, url, exc, started):
        """队列文件还没挪走时的失败（挪动本身出错）。"""
        self._fail_from_placeholder(id_, url, exc, store.id_to_created(id_),
                                    None, started=started, in_done=False)

    def _fail_from_placeholder(self, id_, url, exc, created, placeholder,
                               started=None, in_done=False):
        cfg = self.cfg
        # 失败路径同样自愈：failed/ 可能被删，placeholder 搬移不能失败。
        cfg.ensure_dirs()
        error_kind = getattr(exc, "kind", None) or "error"
        detail = str(getattr(exc, "message", None) or exc)[:400]
        status = getattr(exc, "status", None)

        if placeholder and os.path.exists(placeholder):
            target = os.path.join(cfg.failed_dir, "%s.tmp" % id_)
            try:
                os.replace(placeholder, target)
                placeholder = target
            except OSError:
                placeholder = None
        else:
            # 还没占位（原队列文件还在）——先挪到 failed/ 占位
            src = os.path.join(cfg.queue_dir, "%s.url" % id_)
            dst = os.path.join(cfg.failed_dir, "%s.tmp" % id_)
            try:
                os.replace(src, dst)
                placeholder = dst
            except OSError:
                placeholder = None

        md = self._error_md(id_, url, created, error_kind, detail, status)
        store.write_atomic(store.md_path(cfg.failed_dir, id_), md)
        if placeholder and os.path.exists(placeholder):
            try:
                os.remove(placeholder)
            except OSError:
                pass

        self.log(json.dumps({
            "event": "failed", "id": id_, "error": error_kind,
            "detail": detail,
            "elapsed_ms": (int((time.time() - started) * 1000)
                           if started else 0),
        }, ensure_ascii=False))
        convert._reset_caches()

    def _error_md(self, id_, url, created, error_kind, detail, status=None):
        """失败说明的 md（§8.3）——列表页能直接读出标题和域名。"""
        domain = store.url_domain(url)
        title = "抓取失败"
        hint = _HINTS.get(error_kind, "稍后点【重试】再试一次。")
        if error_kind == "gone":
            title = "链接已失效"

        meta = {
            "id": id_,
            "title": title,
            "source": url,
            "domain": domain,
            "created": created,
            "tags": [],
            "tags_manual": False,
            "engine": "failed:%s" % error_kind,
            "words": 0,
            "sha256": frontmatter.sha256_of_body(""),
            # extra 字段追加在标准 10 个字段之后（§5.1），
            # 让列表页能直接读出 error / detail。
            "extra": {
                "error": error_kind,
                "detail": detail,
            },
        }
        body = [
            "# 抓取失败",
            "",
            "**原因**：%s" % error_kind,
            "**详情**：%s" % detail,
            "**原始地址**：%s" % url,
            "",
            hint,
        ]
        if status:
            body.insert(3, "**HTTP 状态**：%s" % status)
        return frontmatter.compose(meta, "\n".join(body) + "\n")

    # ---------------- 工具 ----------------

    def _drop_queue(self, id_, reason="empty"):
        path = os.path.join(self.cfg.queue_dir, "%s.url" % id_)
        try:
            os.remove(path)
        except OSError:
            pass
        self.log(json.dumps({"event": "dropped", "id": id_, "reason": reason},
                             ensure_ascii=False))


# ---------------------------------------------------------------- 日志


def _default_logger(config):
    """logs/app.log，每任务一行 JSON（§8.2）。"""
    path = os.path.join(config.log_dir, "app.log")

    def log(message):
        try:
            os.makedirs(config.log_dir, exist_ok=True)
            stamp = store.now_iso()
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write("%s %s\n" % (stamp, message))
        except OSError:
            pass

    return log


def start_worker(config, logger=None):
    """启动后台线程（main.py 在启动时调用）。"""
    w = Worker(config, logger=logger)
    w.start()
    return w

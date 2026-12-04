# -*- coding: utf-8 -*-
"""配置加载 —— 唯一配置文件 config.ini（方案 §3.1，决策 11）

要点：
  * 全部可调项（路径、上限值、轮询间隔、阈值）都在 config.ini 里，代码里不出现硬编码。
  * INI 的行尾注释默认不生效（configparser 的 inline_comment_prefixes 默认 None），
    所以注释必须整行写，否则 int() 会崩。
  * 相对路径按「配置文件所在目录」解析，方便本地开发。
  * 用 IDEA_CONFIG 环境变量可以指向另一个配置文件（本地调试用），默认 config.ini。

唯一例外：密码在 config.ini 的 [auth] 段，但**应用层不读它**——
鉴权全部由 nginx 的 auth_basic 完成（方案 §12.2）。
"""
import configparser
import os

DEFAULT_CONFIG_NAME = "config.ini"

# 缺省值：config.ini 里没写的项用这里的，保证「改配置 = 改一个文件 + 重启」
DEFAULTS = {
    "site": {
        "domain": "idea.flexpal.com.cn",
        "base_url": "https://idea.flexpal.com.cn",
    },
    "auth": {
        "username": "",
        "password": "",
    },
    "server": {
        "host": "127.0.0.1",
        "port": "8000",
        "workers": "1",
    },
    "paths": {
        "data_dir": "../data",
        "static_dir": "../static",
        "log_dir": "../logs",
        "tagwords": "tagwords.txt",
    },
    "limits": {
        "ring_limit": "200",
        "failed_limit": "50",
        "page_size": "200",
        "max_urls": "20",
        "disk_pause_pct": "70",
        "disk_clean_pct": "85",
        "gone_keep_months": "12",
        "trash_keep_days": "30",
        "min_content_chars": "100",
        "max_body_bytes": "5242880",
        # 上传文档单文件大小上限（字节），默认 10 MiB
        "upload_max_bytes": "10485760",
        # 单次请求文件数上限、单次请求总字节上限、上传条目保留上限
        "upload_max_files": "20",
        "upload_max_total_bytes": "41943040",
        "upload_max_items": "500",
        # zip 解压安全边界
        "archive_max_files": "200",
        "archive_max_uncompressed_bytes": "104857600",
        "archive_max_entry_bytes": "20971520",
        "archive_max_path_depth": "20",
    },
    "worker": {
        "poll_interval": "3",
    },
    "tagger": {
        "threshold": "3.0",
        "max_tags": "2",
        "min_ratio": "0.6",
        "title_bonus": "6.0",
        "lead_bonus": "2.0",
        "max_tag_chars": "100000",
    },
    "fetch": {
        "allow_private_hosts": "false",
        "connect_timeout": "5",
        "read_timeout": "15",
        "total_timeout": "20",
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    },
}


def _expand(base_dir, value):
    """把配置里的路径值展开成绝对路径（相对路径按配置文件所在目录解析）。"""
    v = os.path.expanduser((value or "").strip())
    if not v:
        return v
    if not os.path.isabs(v):
        v = os.path.join(base_dir, v)
    return os.path.normpath(v)


class Config:
    """一次性读入的配置对象（改配置 = 改文件 + 重启）。"""

    def __init__(self, path=None):
        self.path = os.path.abspath(
            path
            or os.environ.get("IDEA_CONFIG")
            or os.path.join(os.path.dirname(os.path.abspath(__file__)), DEFAULT_CONFIG_NAME)
        )
        self.base = os.path.dirname(self.path)
        if not os.path.isfile(self.path):
            raise FileNotFoundError("找不到配置文件：%s" % self.path)

        parser = configparser.ConfigParser(interpolation=None)
        # interpolation=None：值里出现 % 不会被当成占位符（密码里可能有 %）
        parser.read(self.path, encoding="utf-8")

        self._raw = {}
        for section, items in DEFAULTS.items():
            for key, default in items.items():
                value = parser.get(section, key, fallback=None)
                if value is None:
                    value = default
                self._raw[(section, key)] = value.strip() if isinstance(value, str) else value

        # ---- 路径 ----
        self.data_dir = _expand(self.base, self._raw[("paths", "data_dir")])
        self.static_dir = _expand(self.base, self._raw[("paths", "static_dir")])
        self.log_dir = _expand(self.base, self._raw[("paths", "log_dir")])
        self.tagwords_path = _expand(self.base, self._raw[("paths", "tagwords")])

        self.queue_dir = os.path.join(self.data_dir, "queue")
        self.done_dir = os.path.join(self.data_dir, "done")
        self.failed_dir = os.path.join(self.data_dir, "failed")
        self.gone_dir = os.path.join(self.data_dir, "gone")
        self.trash_dir = os.path.join(self.data_dir, "trash")
        # 上传文档的原始文件（data/uploads/<id>.<ext>）——与 done/ 里的
        # 处理稿分开存：预览二进制文件、原样下载都靠它。
        self.uploads_dir = os.path.join(self.data_dir, "uploads")
        self.archives_dir = os.path.join(self.data_dir, "archives")

        # ---- 上限值 ----
        self.ring_limit = self._int("limits", "ring_limit")
        self.failed_limit = self._int("limits", "failed_limit")
        self.page_size = self._int("limits", "page_size")
        self.max_urls = self._int("limits", "max_urls")
        self.disk_pause_pct = self._int("limits", "disk_pause_pct")
        self.disk_clean_pct = self._int("limits", "disk_clean_pct")
        self.gone_keep_months = self._int("limits", "gone_keep_months")
        self.trash_keep_days = self._int("limits", "trash_keep_days")
        self.min_content_chars = self._int("limits", "min_content_chars")
        self.max_body_bytes = self._int("limits", "max_body_bytes")
        self.upload_max_bytes = self._int("limits", "upload_max_bytes")
        self.upload_max_files = self._int("limits", "upload_max_files")
        self.upload_max_total_bytes = self._int("limits", "upload_max_total_bytes")
        self.upload_max_items = self._int("limits", "upload_max_items")
        self.archive_max_files = self._int("limits", "archive_max_files")
        self.archive_max_uncompressed_bytes = self._int(
            "limits", "archive_max_uncompressed_bytes")
        self.archive_max_entry_bytes = self._int(
            "limits", "archive_max_entry_bytes")
        self.archive_max_path_depth = self._int("limits", "archive_max_path_depth")

        # ---- worker ----
        self.poll_interval = self._float("worker", "poll_interval")

        # ---- tagger ----
        self.tag_threshold = self._float("tagger", "threshold")
        self.tag_max_tags = self._int("tagger", "max_tags")
        self.tag_min_ratio = self._float("tagger", "min_ratio")
        self.tag_title_bonus = self._float("tagger", "title_bonus")
        self.tag_lead_bonus = self._float("tagger", "lead_bonus")
        self.tag_max_chars = self._int("tagger", "max_tag_chars")

        # ---- fetch ----
        self.allow_private_hosts = self._bool("fetch", "allow_private_hosts")
        self.connect_timeout = self._int("fetch", "connect_timeout")
        self.read_timeout = self._int("fetch", "read_timeout")
        self.total_timeout = self._int("fetch", "total_timeout")
        self.user_agent = self._raw[("fetch", "user_agent")]

        # ---- site（应用层不用密码，仅记录供健康检查显示域名）----
        self.domain = self._raw[("site", "domain")]
        self.base_url = self._raw[("site", "base_url")]

    # ---------------- 内部工具 ----------------

    def _int(self, section, key):
        raw = self._raw.get((section, key), 0)
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return int(DEFAULTS[section][key])

    def _bool(self, section, key):
        raw = str(self._raw.get((section, key), "")).strip().lower()
        return raw in ("1", "true", "yes", "on")

    def _float(self, section, key):
        raw = self._raw.get((section, key), 0)
        try:
            return float(str(raw).strip())
        except (TypeError, ValueError):
            return float(DEFAULTS[section][key])

    # ---------------- 对外 ----------------

    def ensure_dirs(self):
        """建好所有目录（幂等）。"""
        for d in (self.data_dir, self.queue_dir, self.done_dir,
                  self.failed_dir, self.gone_dir, self.trash_dir,
                  self.uploads_dir, self.archives_dir, self.log_dir):
            os.makedirs(d, exist_ok=True)


_CACHED = None


def get_config():
    """进程内单例（改配置要重启，改这里没有意义）。"""
    global _CACHED
    if _CACHED is None:
        _CACHED = Config()
    return _CACHED

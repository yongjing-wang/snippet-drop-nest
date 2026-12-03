# -*- coding: utf-8 -*-
"""idea 采集站 —— 后端包。

模块划分（方案 §14.1）：
    main.py         FastAPI 入口
    routes.py       接口
    store.py        目录读写：queue/done/failed/gone
    worker.py       后台线程
    maintain.py     每日维护
    convert.py      统一 extract()：适配器优先 → trafilatura 兜底
    frontmatter.py  front-matter 拼装与解析
    tagger.py       自动打标
    title.py        标题生成
    config.py       唯一配置文件 config.ini 的加载
    adapters/       按站适配器
"""
__all__ = ["config", "convert", "frontmatter", "routes", "store",
           "tagger", "title", "worker", "maintain"]

# SnippetDropNest

把「刷到一个好链接」变成「存下来 + 抓成正文 + 打标签 + 以后能搜到」。
**单用户、自托管、无数据库**——目录树本身就是状态。

完整设计与决策见 **[idea-site-plan.md](idea-site-plan.md)**（权威文档，本文只是索引）。

---

## 这个仓库里有什么

| 目录 / 文件 | 是什么 |
|---|---|
| `idea-site-plan.md` | **方案书**。需求、架构、API、部署、20 条决策，全在这里 |
| `app/` | FastAPI 后端（约 2700 行，只用 stdlib + 4 个第三方包） |
| `static/` | 前端（原生 HTML/CSS/JS，marked + DOMPurify 本地化，无构建步骤） |
| `sync/idea-pull.py` | 本地同步脚本（把服务器上的条目拉进本地笔记库，见 §10） |
| `deploy/` | 离线部署全套（`deploy.sh` + systemd + nginx + 打包脚本），见 `deploy/README.md` |
| `test/` | 多套自动化测试（含上传/安全回归）+ 线上实例综合测试报告 `test/REPORT_PROD.md` + 联调问题单 `test/ISSUES.md` |
| `tagger_proto.py` `title_proto.py` `tagwords.txt` | 打标 / 取标题的**原型**，方案书要求保留（§14.5） |
| `verify_extractors.py` `probe_matrix.json` | 抽取链实测脚本与原始探测数据（§6.6 各适配器的证据） |

---

## 设计上的三个硬约束

1. **没有数据库。** 一条 idea = 一个 `.md` 文件，目录位置就是状态：
   `data/queue/`（待抓）→ `data/done/`（已抓）→ `data/failed/`（失败）。
   删了就没了，所以**所有删除前先写 `data/gone/` 日志**。

2. **应用层一行鉴权都没有。** HTTPS 和 Basic Auth 全部由 nginx 承担（§12.2）。
   `app/config.ini` 里的 `[auth]` 只是给 `deploy.sh` 生成 `.htpasswd` 用的。

3. **离线优先。** 服务器上不需要 PyPI / CDN。依赖只有 4 个
   （fastapi、uvicorn[standard]、trafilatura、python-multipart），
   其余全部 stdlib；前端 JS 库也是本地文件（`static/vendor.txt` 记录来源与校验）。

---

## 快速开始（本地跑起来）

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp app/config.example.ini app/config.ini    # 然后按本机情况改
#   ⚠️ 本地自检时要把 [fetch] allow_private_hosts 改成 true，
#      否则 worker 抓不到本机测试服务器（这是 SSRF 防护，生产必须 false）

cd app && uvicorn main:app --reload --port 8000
```

浏览器打开 <http://127.0.0.1:8000/>，粘贴一个链接即可。

**服务器上部署**请看 [deploy/README.md](deploy/README.md)——流程不一样，
要先把 wheel 打包成离线 bundle。

---

## 跑测试

```bash
# 后端（不需要起服务）
python test/qa_contract.py      # API 契约，122 条
python test/qa_format.py        # md 格式与 front-matter，24 条
python test/qa_routes.py        # 路由注册顺序 + API 索引，18 条（进程内 TestClient）
python test/qa_upload.py        # 上传/去重/标记/回收站/并发，141 条
python test/qa_worker.py        # 目录自愈 / 队列 / 失败重试，21 条
python test/qa_archive.py       # ZIP 安全解析/条目预览/回收站，74 条
python test/qa_security.py      # CSRF、请求级上限、保留策略、磁盘兜底，64 条
python test/qa_oserror_unit.py  # 路径异常处理单元
python test/qa_hidden_audit.py  # 静态审计：CSS display 有没有盖掉 [hidden]

# 部署脚本自测（是 bash 脚本，不是 python）
bash test/qa_deploy.py           # 45 条
bash test/qa_set_auth.sh         # set-auth.sh 临时目录测试

# 需要起服务（脚本自己会用独立临时目录拉一个，不用手动起）
python test/qa_live.py          # 真实 HTTP，45 条

# 浏览器端到端（需要 playwright + chrome）
python test/serve_for_browser.py 8766 &
python test/seed_browser_env.py --reset
python test/qa_browser.py 8766    # 122 条（含首次点击、状态机、上传 md / zip 主路径）

# BUG-5 竞态专项（⚠️ 依赖 test/_blocks/，别把它当垃圾删了）
python test/qa_race_extra.py 8766 # 14 条

# 本地同步脚本
python test/qa_pull.py            # 23 条

# 线上实例综合测试（只读 + 写操作 + 收尾复核，共 176 通过 / 0 失败 / 1 跳过）
# 详见 test/REPORT_PROD.md
python test/qa_prod.py            # 只读 119 项
python test/qa_prod_write.py      # 写操作 41 项
python test/qa_prod_final_verify.py  # 收尾独立复核 17 项
```

---

## 已知边界（不是 bug，是设计选择）

- **队列条目不出现在列表里。** 提交后要先在「待抓」里等，抓完才进 `done/`。
- **标签可能为空。** 打标靠词表证据（强词 + 弱词的数量门槛），凑不够就不硬贴
  （§5.4.2）。词表在 `app/tagwords.txt`，改词表 = 改这个文件，没有网页编辑入口（决策 20）。
- **`failed/` 的标题改不了。** 失败记录没有正文，标题是错误摘要，改了下次重试也会被覆盖。
- **不会按时间删东西。** 只按数量（环形上限 200 / failed 上限 50）和磁盘水位删，
  且只删**已拉走**的（§11.5）。
- **SSH 加固不自动化。** 改端口、关 root 登录、关密码登录这些"做错一次就把自己锁在门外"
  的操作，`deploy.sh` 故意不做（决策 7 / 14）。**这是当前最弱的一环，请手动处理。**

---

## 状态

后端 + 前端 + 同步脚本 + 部署产物全部完成并通过上述测试。
联调期间发现并修复的 7 个缺陷（BUG-1 ~ BUG-5、BUG-3b、以及失败条目上多出来的
「改标题」铅笔）记录在 **[test/ISSUES.md](test/ISSUES.md)**。

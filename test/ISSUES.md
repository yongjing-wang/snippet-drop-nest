# 前后端联调测试报告 · 问题单

> 测试人：集成测试会话
> 测试时间：2026-12-02 首测 / 2026-12-03 BUG-5 修复后独立复验
> 被测版本：后端 `app/`（后端开发会话已完成）+ 前端 `static/`（前端HTML文件会话，含 BUG-5 修复）
> 测试工作区：`M:\idea center\test\`
> 结论：**BUG-1 ~ BUG-5 全部关闭，无遗留**（详见 §九）

---

## 一、测试资产

| 脚本 | 层级 | 说明 | 当前结果 |
|---|---|---|---|
| `test/qa_contract.py` | 契约 | TestClient 直接打路由，111 项断言 | **111 / 111 通过** ✅ |
| `test/qa_live.py` | 真实 HTTP | 真实 uvicorn 子进程 + urllib，45 项 | **45 / 45 通过** ✅ |
| `test/qa_browser.py` | 浏览器 E2E | Playwright + 真实 Chrome，68 项 | **68 / 68 通过** ✅（BUG-5 修复后连续两次独立复验，0 FAIL，exit 0） |
| `test/qa_backend_probe.py` | 后端专项 | BUG-1 / BUG-2 根因定位与修复验证 | 已复现→已修复 |
| `test/qa_oserror_unit.py` | 后端单元 | BUG-2 的 `OSError` 异常处理器逐项覆盖 | 全部通过 ✅ |
| `test/qa_hidden_audit.py` | 源码静态审计 | 扫描 CSS 里所有会盖掉 `[hidden]` 的 `display` 声明 | 全部通过 ✅ |
| `test/qa_hidden_audit_selftest.py` | 自检 | 验证上面的审计脚本本身没漏报（注入故障看能不能抓到） | 全部通过 ✅ |
| `test/qa_race_extra.py` | 浏览器竞态 | BUG-5 修复后的附加回归：连点筛选 tab、过期响应不覆盖新筛选、定时刷新不堆积 | **14 / 14 通过**（exit 0）✅ |
| `test/serve_for_browser.py` | 测试服务 | 隔离浏览器测试环境（端口可指定，独立 data 目录）。本轮复验用 **8766** | — |
| `test/seed_browser_env.py` | 数据 | 造 done/failed/queue 三种状态的种子数据，`--reset` 可重置 | — |

截图证据：`test/shots/`（01_load / 02_list / 04_read / 08_tags / 12_empty_state_overlay …）

诊断探针（保留作证据，不参与日常回归）：

| 探针 | 用途 | 结论 |
|---|---|---|
| `test/_probe_race_det.py` | **确定性**复现筛选竞态（注入 3 秒 fetch 延迟） | 修复前**必现**（items=6、请求无 `state=done`），修复后**未复现**（items=3、带 `state=done`） |
| `test/qa_race_extra.py` | BUG-5 竞态回归（连点 tab / 过期响应不覆盖 / 定时刷新不堆积） | 集成测试会话独立复跑 **14 / 14**，exit 0（`_race_extra_indep.txt`）；依赖 `test/_blocks/`（已重建） |
| `test/_probe_regress.py` | 筛选竞态（旧版，时序敏感） | 证据保留，但**会时有时无**，不能当验收标准 |
| `test/_probe_focus_shift.py` | 提交框 `:focus-within` 致工具栏位移 17.63px | 位移确实存在，但**不足以单独**让 Playwright 判定失败 |
| `test/_probe_tip_shift.py` | tip 文案长度是否改变 `.submit-box` 高度 | 真实提交的 tip **不改变**高度（161.66 恒定），仅超长文案位移 5px |
| `test/_probe_stable.py` | 完整复刻旧版流程后连续 40 次采样 | 元素**零位移**，旧版定位器点击**成功** |
| `test/_probe_frames.py` | rAF 逐帧采样（2161 帧）+ 完整未截断错误 | 位移是**一次性**的（~5 帧 / 200ms），其余时间完全静止 |
| `test/_probe_unstable.py` | 注入持续动画 | 持续位移 → Playwright 日志是**一大坨**重试行；**与旧版签名不同** |
| `test/_probe_hidden.py` | 标签页可见性对照实验 | 焦点被抢走 → rAF 被节流 4 倍 → 点击变慢/超时；**但报错签名与旧版不同** |
| `test/_probe_frozen.py` | CDP 冻结页面 | **未复现** —— Playwright 的 stable 检查不走页面 rAF |
| `test/_probe_saturate.py` | 主线程占满 | 验证「rAF/actionability 饿死 → 日志戛然而止」 |

---

## 二、后端问题（后端开发会话）—— ✅ 已全部修复

### BUG-1：`GET /api/` 返回 404 ✅ 已修

**严重度**：中（前端不调用，但属于对外 API 索引；后端自测曾误判为通过）

**根因**：`app/main.py` 里 `Mount("/")` 的注册顺序早于 `@app.get("/api/")`。
Starlette 按路由表顺序做前缀匹配，`Mount("/")` 匹配一切路径，所以它后面的路由永远不会命中。

原顺序（修前）：
```
52: app.include_router(router)     ← /api/health 等在这里，能命中
65: app.mount("/", StaticFiles(...))  ← 吞掉一切
69: @app.get("/api/")               ← 永远匹配不到
```

**复现**：
```bash
curl -i http://127.0.0.1:8000/api/
# 修前：404 {"detail":"Not Found"}
```

**期望**：200，返回 API 索引 JSON。

**实际（修前）**：404。

**修复状态**：后端已把 `_mount_static()` 调用移到 `@app.get("/api/")` 之后（`app/main.py:94`），
并在 89–93 行加了注释说明为什么顺序不能反。实测 `GET /api/` → 200，
返回 `{"name":"idea 采集站","api":[...]}`。

**验证**：`test/qa_backend_probe.py` 在临时目录造了一个同构 app 对照，
确认「`@app.get` 在 `mount` 之前」可修复，且不影响其它 `/api/*` 路由。

---

### BUG-2：非法静态路径 → HTTP 500 ✅ 已修

**严重度**：中（可被外部构造请求触发；Windows 上尤其容易撞上）

**根因**：Starlette `StaticFiles.lookup_path` 只捕获 `FileNotFoundError` / `NotADirectoryError`。
Windows 上 `os.stat()` 遇到非法文件名字符（`< > : " | ? *`）抛的是 `OSError(WinError 123)`，
不在捕获范围 → 冒到应用层 → 500。

`static/index.html` 第 9 行的 favicon 是 data URI：
```html
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' ...">
```
浏览器/爬虫把它当相对路径请求，就变成 `/data:image/svg+xml,<svg>` → 500。

**复现**：
```bash
curl -i "http://127.0.0.1:8000/data:image/svg+xml,<svg>"
# 修前：500，stderr 里 starlette/staticfiles.py:123 → OSError: [WinError 123]
```
其它触发字符：`<` `>` `|` `"` 以及 NUL 字节（`%00`，跨平台都会抛）。

**期望**：404（这类请求本质是「没有这个资源」）。

**实际（修前）**：500。

**修复状态**：后端加了 `@app.exception_handler(OSError)`（`app/main.py:110-123`），
把路径类 errno（`ENOENT` / `ENOTDIR` / `EINVAL` / `ENAMETOOLONG`）映射成 404，
其余 OSError（`EACCES` / `ENOSPC` 等真磁盘故障）仍走 500，不掩盖真实问题。

**验证**：`test/qa_backend_probe.py` 逐个字符实测，修后全部 404，且 `/api/health` 仍 200（服务不挂）。

---

### 附：依赖版本漂移（非阻塞，仅记录）

`requirements.txt` 钉的是 `fastapi==0.115.*`，但本机实装的是：

| 包 | requirements.txt | 实机版本 |
|---|---|---|
| fastapi | `0.115.*` | **0.165.0** |
| starlette | （未钉，随 fastapi） | **1.10.0** |
| uvicorn | `0.32.*` | **0.55.0** |

本轮所有测试都是在实机版本上跑通的，但**生产部署如果按 requirements.txt 装 fastapi 0.115，
会拿到 starlette 0.4x，行为可能与实测不同**（尤其 `StaticFiles` 的异常行为）。
建议后端确认一下这是有意的还是漏更新。

---

## 三、前端问题（前端HTML文件会话）—— ✅ 已修复（2026-12-02）

### BUG-3（严重）：`hidden` 属性被 CSS `display` 覆盖，空状态遮罩永远盖在正文上

**严重度**：**高**。用户打开任意条目后，右侧本该显示正文，实际显示的还是
「点左侧任意条目开始阅读」空状态，**正文被完全遮住，等于核心功能不可用**。

**根因**：`static/app.css` 里凡是设了 `display` 的类，都盖掉了 HTML `hidden` 属性的
UA 默认样式（`[hidden]{display:none}` 是浏览器内置的作者样式优先级最低）。
全文件只有一条 `[hidden]` 规则，且只针对 modal：

```
static/app.css:356  .viewer-empty{ ... display:flex; ... }
static/app.css:385  .ph-btn{ display:inline-flex; ... }
static/app.css:581  .to-top{ ... display:flex; ... }
static/app.css:501  .modal[hidden]{display:none}     ← 只有 modal 有兜底
```

而 `static/app.js` 全篇用 `.hidden` 属性做显隐切换：
```
app.js:163  loading.hidden = false;     app.js:164  empty.hidden = true;
app.js:185  empty.hidden = false;       app.js:189  loading.hidden = true;
app.js:199  empty.hidden = false;       app.js:210  empty.hidden = true;
app.js:320  $("#viewer-empty").hidden = true;    ← 打开条目时
app.js:371  open.hidden = false;        app.js:374  open.hidden = true;
app.js:584  $("#tag-modal").hidden = false;      app.js:613  $("#tag-modal").hidden = true;
```

**复现步骤**：
1. 打开站点，首页正常，左侧列表有条目。
2. 点任意一条正常文章（例如「FastAPI 官方文档：中间件」）。
3. 观察右侧阅读区。

**期望**：显示文章正文（标题 + 渲染后的 markdown），空状态提示消失。

**实际**：正文确实渲染在 DOM 里，但空状态遮罩（`#viewer-empty`，
`height:100%; display:flex`）仍然叠在上面，把正文完全盖住。

**证据**：`test/shots/12_empty_state_overlay.png` —— 截图里右侧显示的还是
「点左侧任意条目开始阅读」，点开的 FastAPI 条目内容一点都看不到。

**程序化证据**（`test/qa_browser.py` 断言）：
```
BUG-3 空状态真正隐藏  FAIL
  {'hiddenProp': True, 'display': 'flex', 'visible': True, 'coversViewer': True}
```
`hidden` 属性已经是 `true`，但 computed `display` 仍是 `flex`，
boundingBox 是 `{x:389, y:0, width:1051, height:900}` —— 铺满整个阅读区。

**影响范围**（同根因，全部实测确认）：

| 元素 | CSS | 症状 |
|---|---|---|
| `#viewer-empty` | `.viewer-empty{display:flex}` | **空状态遮罩盖住正文** |
| `#view-open` / `#view-open2` | `.ph-btn{display:inline-flex}` | 无 source 时按钮**该隐藏却仍显示**，点了是死链 |
| `#to-top` | `.to-top{display:flex}` | 靠 `visibility:hidden` 兜住了，暂无可见症状，但同一类隐患 |

**建议修法**（任选其一，推荐第 1 个）：

1. **加一条全局兜底规则**（改动最小，一处解决全部）：
   ```css
   /* app.css 末尾或基础层 */
   [hidden]{display:none !important}
   ```
   注意 `!important` 是必需的——`.viewer-empty{display:flex}` 的特异性
   (0,1,0) 高于 UA 的 `[hidden]`(0,1,0)，但加上 `!important` 后作者样式内部
   `!important` 优先，能盖住类选择器的 `display`。若担心影响 `.modal[hidden]`
   等已有行为，这条规则与之方向一致，不会冲突。

2. **改用 class 切换**，把 `.hidden` 语义统一：
   ```js
   el.classList.toggle("is-hidden", cond)
   ```
   ```css
   .is-hidden{display:none !important}
   ```
   改动面大，但语义更清晰，且不会和未来的 `display` 规则打架。

3. **逐个元素修**（不推荐）：给 `.viewer-empty`、`.ph-btn`、`.to-top` 各自加
   `&[hidden]{display:none}`。容易漏，且以后新增元素还会踩同样的坑。

---

### BUG-3b（同一根因的独立症状）：无原文链接时「原文」按钮变死链

**严重度**：中

`app.js:371-375`：
```js
open.href = fm.source; open.hidden = false;
if (open2) { open2.href = fm.source; open2.hidden = false; }
...
open.hidden = true;   // 无 source 时
if (open2) open2.hidden = true;
```

`hidden=true` 但 `.ph-btn{display:inline-flex}` 让按钮依然显示，href 为空 → 点开是空白页。

**断言**：
```
BUG-3b 无原文链接时「原文」按钮应真正隐藏  FAIL
  {'open_display': 'flex', 'open_stillVisible': True,
   'open2_display': 'flex', 'open2_stillVisible': True}
```

**修复**：随 BUG-3 一起解决（全局 `[hidden]{display:none !important}` 即可覆盖）。

---

### BUG-3 的实际修法（已落地）

按上面「建议修法」的第 1 个方案做，全局兜底规则加在 `static/app.css` 的**重置块之后**
（不是文件末尾 —— 放末尾会让同优先级下更早的规则赢得更明显）：

```css
/* app.css 重置块之后 */
[hidden]{display:none !important}
```

为什么 `!important` 是必需的（这段推理留在代码注释里，避免以后有人"优化"掉）：
- 浏览器 UA 样式表里有一条 `[hidden]{display:none}`，优先级 (0,1,0)。
- 作者样式里的 `.viewer-empty{display:flex}` 也是 (0,1,0)。
- 同优先级时**后写的赢**，而作者样式表整体排在 UA 之后 → 作者的 `display:flex` 赢。
- 所以必须 `!important` 才能压住。
- 补一条 `:not([hidden])` 反而更糟 —— 那等于主动覆盖 UA 的 `[hidden]`。

原来那条 `.modal[hidden]{display:none}` 已被全局规则覆盖，删除
（**保留它没有害处，但也没有帮助** —— 它自己没带 `!important`，同样是作者样式，
压不住 `.modal{display:flex}`；全局规则才是真正起作用的那一条）。

**验证**：`test/qa_browser.py` 三条断言全绿：
```
PASS  BUG-3 空状态真正隐藏（hidden=true 时 display:none 且不可见）
      {'hiddenProp': True, 'display': 'none', 'visible': False, 'coversViewer': False}
PASS  BUG-3 空状态不再遮挡正文
      {'hiddenProp': True, 'display': 'none', 'visible': False, 'coversViewer': False}
PASS  BUG-3b 无原文链接时「原文」按钮应真正隐藏
      {'open_display': 'none', 'open_stillVisible': False,
       'open2_display': 'none', 'open2_stillVisible': False}
```

---

### BUG-4（严重）：定时刷新会冲掉正在编辑的标题，用户输入直接丢失

**严重度**：**高**。数据丢失类问题，用户无感知。

**根因**：`static/app.js:681-686` 有一个 10 秒定时器：
```js
setInterval(() => {
  if (document.hidden) return;
  if (!$("#tag-modal").hidden) return;
  if (state.filter && state.filter !== "done") return;
  loadList();
}, 10000);
```

而 `loadList()` → `renderList()`（`app.js:194-243`）会 **整段重建列表 DOM**：
```js
ul.innerHTML = state.items.map(renderItem).join("");
```
`renderItem`（`app.js:279-298`）渲染出来的是原始列表行，不含 `.title-input`。

用户点标题铅笔（`app.js:531` `startTitleEdit`）后，正是在 `.item-title` 里
**动态插入**一个 `<input class="title-input">`：
```js
const input = document.createElement("input");
input.className = "title-input";
titleEl.innerHTML = "";
titleEl.appendChild(input);
```

10 秒定时器一到 → `renderList()` → `ul.innerHTML = ...` → **输入框连同用户已输入的文字一起被抹掉**。

**复现步骤**：
1. 打开站点。
2. 点列表里任意一条的标题铅笔图标（改标题）。
3. 在输入框里打字。
4. 什么都不做，等 10 秒。

**期望**：正在编辑的输入框和已输入内容保持不变，直到用户按 Enter / Esc 或失焦。

**实际**：输入框消失，已输入的内容全部丢失。

**程序化证据**（确定性复现，不用等 10 秒）：
```
点击后立刻          : .title-input = 1
填字后              : .title-input = 1
触发 loadList() 后  : .title-input = 0   输入框内容还在吗 = False
输入框自行消失的耗时: 5.6s
```
最后一行是纯被动等待（不主动调用任何函数），实测 **5.6 秒**输入框就自己消失了 ——
说明连列表第一次自动刷新都不用等满 10 秒。

**建议修法**（任选其一）：

1. **刷新时保留编辑状态**（推荐）：
   在 `renderList()` 重建 DOM 之前，把当前编辑中的 id 和输入值记下来，
   重建后恢复：
   ```js
   function renderList() {
     const editing = $(".title-input");
     const editingId = editing?.closest(".item")?.dataset.id;
     const editingVal = editing?.value;
     ul.innerHTML = ...;
     if (editingId) {
       const row = $(`.item[data-id="${CSS.escape(editingId)}"]`, ul);
       if (row) startTitleEdit(editingId, row, editingVal);
     }
   }
   ```
   注意 `startTitleEdit` 目前有 `if ($(".title-input", rowEl)) return;` 的守卫，
   需要允许传入初值并跳过守卫。

2. **编辑期间暂停自动刷新**（改动更小，和已有的 tag-modal 守卫同风格）：
   ```js
   // startTitleEdit 里
   state.editingId = id;
   // 定时器里
   if (state.editingId) return;
   ```
   同一个守卫思路已经用在 `#tag-modal` 上了（`app.js:683`），照抄即可。

3. **改用不重建 DOM 的更新方式**：列表刷新时做 diff 而不是 `innerHTML` 全量替换。改动最大，不建议为这个 bug 做。

**顺带**：`app.js:682` 有 `if (document.hidden) return;` —— 标签页在后台时不刷新，
这对省流量是对的，但它挡不住「用户盯着页面编辑标题」这个场景，所以不是解法。

---

### BUG-4 的实际修法（已落地）

**采用了上面的方案 1 + 方案 2（两层都做）**，因为单做哪一层都不够：

**第 1 层：重绘后恢复编辑框**（`app.js`）
- `state` 增加 `editingId` / `editingVal` / `redrawing` 三个字段。
- `startTitleEdit(id, rowEl, restoreVal)` 增加第 3 个参数：恢复时传用户已输入的内容。
- `renderList()` 重绘完后，如果 `state.editingId` 还在，就找到对应行，
  用 `state.editingVal` 把编辑框装回去，光标落到末尾（不 `select()`，
  否则用户下一次击键会把刚敲的字全替换掉）。

**第 2 层：编辑期间不自动刷新**（`app.js` 定时器）
```js
if (state.editingId) return;   // 正在改标题时不刷新
```
光靠第 1 层只能保住**内容**，保不住**焦点和光标位置** —— 刷新一次光标就跳回开头，
中文输入法的候选窗也会被关掉。

**第 3 层（关键，实测踩出来的）：重绘期间屏蔽 blur**（`app.js`）

前两层做完仍然失败。探针（`test/_probe_bug4.py`）打出的真实时序是：

```
startTitleEdit(20261202-113000-dd04, restoreVal=undefined)      ← 用户点铅笔
FETCH PATCH title body={"title":"QA 改过的标题"} editingId=null  ← 出现了本不该有的 PATCH！
```

原因是 **Chromium 在 `innerHTML` 覆盖掉带焦点的元素时会「同步」派发 `blur`**：
`ul.innerHTML = ...` 这一行还没执行完，blur 就已经同步跑完了 `finish(true)` ——
它清空了 `state.editingId`、发了一次 PATCH（把用户正在编辑的标题提前提交了！）、
还递归调了一次 `renderList()`。等外层重绘走到恢复逻辑时，`editingId` 已经是 `null`，
编辑框当然装不回来。

修法是加一个显式旗子，**先立旗、再动 DOM**：
```js
function renderList() {
  state.redrawing = true;
  try { renderListInner(); } finally { state.redrawing = false; }
}
// title-input 的 blur 回调里：
if (state.redrawing) return;   // 重绘造成的失焦不算"用户离开了"
```
（试过用 `input.isConnected` 判断，不可靠：blur 派发的时刻节点仍在文档里，
`isConnected` 还是 `true`，拦不住。显式旗子才可靠。）

**顺带发现并修掉的第 5 个前端缺陷**：失败条目上仍然画着「改标题」铅笔。
后端 `PATCH /api/items/<id>/title` 对 `failed/` 一律返回 400
（`app/routes.py`：「失败条目标题是固定的」——失败记录没有正文，标题是错误摘要，
改了也会在下次重试时被覆盖）。前端却照样渲染铅笔，点了只会弹「改标题失败」。
现在 `renderItem()` 对失败条目不再渲染该按钮（与「失败条目不给编辑标签」保持一致）。

**验证**：`test/qa_browser.py` 全绿 **66/66**（基线是 61 PASS + 4 FAIL = 65 条；
现在多出 1 条是「标题保存后回显」—— 之前因为输入框消失被跳过了，现在能跑到了）。
```
PASS  BUG-4 标题编辑不被列表刷新冲掉  {'count': 1, 'value': 'QA 改过的标题'}
```

---

## 四、新发现的前端问题（前端会话已修复 ✅ 2026-12-03）

### BUG-5（✅ 已修 2026-12-03）：切换筛选标签时，如果上一次加载还没完成，这次切换会被**静默丢弃**

**严重度**：中。功能性缺陷，用户会看到「点了筛选但列表没变」。

**根因**：`static/app.js:166-168`，`loadList()` 开头有一个「防重入」早退：

```js
async function loadList() {
  if (state.loading) return;   // ← 这一行
  state.loading = true;
  ...
```

筛选 tab 的点击处理（`app.js:726-734`）会同步改 `state.filter` 然后调 `loadList()`：

```js
$$("#filter-tabs .seg").forEach(tab => {
  tab.addEventListener("click", () => {
    $$("#filter-tabs .seg").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    state.filter = tab.dataset.state;   // ← 状态已经改了
    state.offset = 0;
    loadList();                          // ← 但这里可能被吞掉
  });
});
```

于是出现这个组合：**`state.filter` 已经切到新筛选，但这一次请求根本没发出去**，
列表还停在旧筛选的数据上。tab 的高亮（`.active`）却已经变了 ——
所以用户看到的是「tab 选中了，但内容还是旧的」。

**为什么会命中**：页面加载时 `DOMContentLoaded` 会调一次 `loadList()`（`app.js:794`），
另外还有 10 秒一次的定时刷新（`app.js:770-784`）。
只要用户在某次加载的响应窗口内点了筛选 tab，就会命中。

**复现步骤**：
1. 打开站点（此时初始 `loadList()` 正在飞）。
2. 立刻点「待拉取」tab（**不要等列表加载完**）。
3. 观察列表内容。

**期望**：点完 tab，列表显示的是新筛选的结果。

**实际**：列表还是旧筛选的数据，tab 高亮却已经切过去了。

**确定性证据**（`test/_probe_race_det.py` —— 注入 3 秒 `fetch` 延迟，把竞态窗口锁死）：

```
对照组（等 networkidle 再点 done tab）：
  items=3  done_badges=3  state.filter='done'
  期间请求: ['/api/items?limit=200&offset=0&state=done']
  → 请求里带 state=done ? 是

实验组（注入 3 秒 fetch 延迟，立刻点 done tab）：
  items=6  done_badges=3  state.filter='done'     ← 6 条 = 全量，不是 done 的 3 条
  期间请求: ['/api/items?limit=200&offset=0']      ← 没有 state=done！
  → 请求里带 state=done ? 否
```

**同一份数据、同一段代码，只差「点之前有没有等加载完」**，
结果就是 3 条 vs 6 条、请求带不带 `state=done` 的区别。
后端已确认 `GET /api/items?state=done` 正确返回 3 条（`test/qa_live.py` 覆盖），
所以**问题在前端，不在后端**。

> **为什么用注入延迟而不是「立刻点」？**
> 旧探针（`_probe_regress.py` 探针 C）靠 `domcontentloaded` 后立刻点 tab 来撞竞态窗口，
> **时序敏感**：本地后端响应够快时，Playwright 自身的 actionability 检查
> （本身要 100~300ms）就足以让初始请求先返回、`state.loading` 复位 → **撞不上**。
> 实测本轮复验就没撞上（`items=3`，正常）。
> 一个**验收探针**如果时有时无，就没法用来判断前端修没修好 ——
> 所以改用 `add_init_script` 延迟第一个 `/api/items` 请求 3 秒，
> **确定性 100%**。

**建议修法**（任选其一，推荐第 1 个）：

1. **用请求序号丢弃过期响应**（推荐，最稳）：
   ```js
   let loadSeq = 0;
   async function loadList() {
     const mySeq = ++loadSeq;
     ...
     const r = await api(`${API.items}?${params}`);
     if (mySeq !== loadSeq) return;   // 已经有更新的请求了，丢弃这次的结果
     state.items = r.items || [];
     ...
   }
   ```
   同时把 `if (state.loading) return;` 去掉 —— 有了序号就不需要「防重入」了，
   并发请求由「只认最后一次」来收敛。

2. **用 AbortController 取消上一次请求**：
   ```js
   let ctrl = null;
   async function loadList() {
     if (ctrl) ctrl.abort();
     ctrl = new AbortController();
     const r = await api(url, { signal: ctrl.signal });
     ...
   }
   ```
   ✅ `api()` 的 `signal` 透传**已确认可行**：`app.js:107-111` 里
   `fetch(path, { headers: {...}, ...opts })` 的 `...opts` 排在 `headers` **之后**，
   所以 `opts.signal` 会正确传给 `fetch`。
   ⚠️ 但要注意 `api()` 在 `!res.ok` 时会 `throw`，而 abort 也会 reject ——
   得在 `loadList()` 的 `catch` 里区分 AbortError，别把它当成「加载失败」清空列表。

3. **最小改动：早退时补一次加载**（治标，但改动最小）：
   ```js
   async function loadList() {
     if (state.loading) { state.pendingReload = true; return; }
     ...
     finally {
       state.loading = false;
       if (state.pendingReload) { state.pendingReload = false; loadList(); }
     }
   }
   ```
   注意：`state.filter` 在请求发出前就被改了，所以补发的那次会带上**正确的新**筛选参数。
   但这个方案仍有一个窗口：早退期间如果用户连点多个 tab，补发只发一次——
   由于 `state.filter` 始终是最新值，一次就够。
   ✅ `state.loading` 在 `finally` 里复位（`app.js:203-205`），补发逻辑有地方挂。

**验收方法（确定性）**：修好后跑下面这个探针，
**「实验组」那一段必须变成「请求带 `state=done`」且「`items == done_badges`」**：

```bash
cd "M:\idea center"
python test/seed_browser_env.py --reset
python test/_probe_race_det.py 8766
```

> 修复前的实测（作为对照）：
> ```
> 实验组（延迟 3s）：items=6  done_badges=3  state.filter='done'
>                     期间请求: ['/api/items?limit=200&offset=0']   ← 没有 state=done
> 对照组（无延迟）  ：items=3  done_badges=3  state.filter='done'
>                     期间请求: ['/api/items?limit=200&offset=0&state=done']
> ```
> 修好后实验组应该变成 `items=3  done_badges=3` + 请求带 `state=done`。

> 注：本次 E2E 脚本 `test/qa_browser.py` 里的 `switch_filter()` 助手**已经在等列表重绘**，
> 所以它测的是「筛选功能本身对不对」，绕开了这个竞态 —— 竞态要靠上面的探针复现。

### BUG-5 的实际修法（已落地）

**采用建议 1：请求序号 `loadSeq`（只认最后一次）**。改动只在 `static/app.js`：
```js
let loadSeq = 0;

async function loadList() {
  const mySeq = ++loadSeq;      // 原来的 if (state.loading) return; 删掉
  state.loading = true;
  ...
  try {
    const r = await api(`${API.items}?${params}`);
    if (mySeq !== loadSeq) return;   // 必须在写 state.items 之前判断
    state.items = r.items || [];
    ...
  } catch (e) {
    if (mySeq !== loadSeq) return;   // 过期请求的失败也不能污染最新列表
    ...
  } finally {
    if (mySeq === loadSeq) {         // 只有最新那一次有资格收尾
      loading.hidden = true;
      state.loading = false;
    }
  }
}
```

加上定时刷新那一拍的节流（`bind()` 里的 10 秒 `setInterval`）：

```js
    if (state.editingId) return;
    if (state.loading) return;   // 新增：上一拍还没回来就跳过这一拍
    loadList();
```

**为什么不用建议 2（AbortController）**：实测 abort 会在 Playwright 里留下
`requestfailed (net::ERR_ABORTED)`，直接把 E2E 里「无 5xx / 请求失败」这条断言打断；
而且 `api()` 对非 2xx 也是 `throw`，还得在 `catch` 里二次识别 AbortError，
免得把「用户切走」当成「加载失败」清空列表。序号法没有这两处额外复杂度，收敛行为一样。

**为什么不用建议 3（pendingReload 补发）**：早退仍然发生，用户的点击只是被「延后」而不是「生效」，
依赖一个跨调用的标志位；窗口期内多次触发时补发只有一次，仍可能停在旧筛选上。
序号法是每次都真发、按序号取最新，严格优于补发。

**验证**（`test/seed_browser_env.py --reset` 之后）：

```
_probe_race_det.py  实验组 items=3 done_badges=3, 请求带 state=done  未复现  ✅
qa_browser.py       68 / 68 通过, 0 失败, exit 0（BUG-4 用例仍 PASS）      ✅
qa_contract.py      111 / 111 通过, 0 失败, exit 0                         ✅
qa_race_extra.py    14 / 14 通过（连点收敛 / 无闪回 / 定时刷新不堆积）      ✅
```

> 附加验证脚本 `test/qa_race_extra.py`（原 `_probe_bug5_extra.py`）是 BUG-5 的回归用例：
> A 连点 4 个 tab 只看最后一次；B 3.5 秒内每 250ms 轮询列表条数，确认过期响应不会让列表闪回全量；
> C 静置 25 秒数请求，确认定时刷新一拍一次、`state.loading` 不卡死。

> 本轮复验的原始输出留档：`test/qa_bug5_race.txt`、`test/qa_bug5_e2e.txt`、
> `test/qa_bug5_contract.txt`、`test/qa_bug5_extra.txt`；
> 修复前的 `app.js` 备份在 `test/app.js.pre-bug5-fix.bak`（用于 diff 复核）。

---

## 五、排除的疑似问题（我方断言错误，非产品 bug）

记录下来避免下次重复排查：

| 疑似问题 | 结论 | 依据 |
|---|---|---|
| 源码模式不含 front-matter | **符合设计** | 方案书 §9.4.1 明确：源码模式显示原始 markdown 正文；front-matter 只在「复制 Markdown」时才有 |
| `index.html` 里没有 `id=toast` | **正常** | `app.js:440-447` 的 `toast()` 是惰性创建元素，首次调用时 `createElement` |
| 标签/标题编辑入口不在阅读区头部 | **位置不同，功能正常** | 入口在**列表项**里：`.edit-btn`（编辑标签，title="编辑标签"）和 `.title-edit`（改标题，title="改标题"），见 `app.js:261-262`、`app.js:285` |
| 控制台 404 `/favicon.ico` | **良性** | `index.html` 用的是 `data:` URI favicon，浏览器仍会自动请求 `/favicon.ico` |
| 控制台 404 `/x` | **测试自造** | XSS 测试故意插入 `<img src=x>`，浏览器去取该 URL 拿到 404 |
| 阅读区没有「标记拉走」按钮 | **符合设计** | 方案书 §7.5 明确 `POST /api/items/<id>/pulled` 是给**同步脚本**调的（"脚本拉完调用"）；§9.1 的 UI 稿里阅读区右上角只有「下载 md」。前端 `app.js` 里没有任何调用 `/pulled` 的代码，符合契约 |

### 上一轮 E2E「第 8 节 FAIL / 第 9 节 Traceback」的真正原因

上一轮 `test/_final_e2e.txt` 里第 8、9 节连续失败，Playwright 报的原文是：

```
waiting for element to be visible, enabled and stable
```

> ⚠️ **注意**：旧代码用 `str(e)[:150]` 把错误截断了，日志刚好停在
> "stable" 这三个字上，**后面的行全丢了** —— 所以当时的报错**并不完整**，
> 真正的失败原因（Playwright 会把「哪个属性在变、变了多少」写在后面几行）
> 我们至今没有看到。下面是用帧级采样器（`_probe_frames.py`）重新复刻后的结论。

**已确认的两个事实**：

1. **第 8 节的定位器选错了目标**。
   `page.locator("text=/已拉走|标记|拉走/").first` 匹配到的是**工具栏的筛选 tab**
   （`static/index.html:73` 的 `<button class="seg" data-state="pulled">已拉走</button>`），
   而不是阅读区的「标记拉走」按钮 —— 因为**阅读区根本没有这个按钮**（见上表）。
   帧级探针实测该定位器 `resolved` 到的确实是 `BUTTON.seg | 已拉走`（匹配数 3）。

2. **提交框的 `:focus-within` 确实会让工具栏垂直位移**，位移来源与幅度已量化：

   ```css
   #submit-urls{ ... min-height:40px; transition:min-height .15s }
   .submit-field:focus-within #submit-urls{min-height:74px}
   ```

   `app.js:130` 在空提交时调 `ta.focus()` → 触发该规则。

**帧级探针 `_probe_frames.py` 的实测数据**（rAF 逐帧记录，共 2161 帧）：

```
t= 27114  refresh=[335, 239.70]  taH=56.38  active=TEXTAREA#submit-urls
t= 27310  refresh=[335, 257.33]  taH=74.00  active=TEXTAREA#submit-urls   ← 聚焦，+17.63px
t= 30099  refresh=[335, 257.33]  taH=74.00  active=BODY  tip='提交中…'
t= 30127  refresh=[335, 252.98]  taH=69.66  active=BODY  tip='提交中…'      ← 失焦，回落
t= 30145  refresh=[335, 244.27]  taH=60.94  active=BODY  tip='提交中…'
t= 30166  refresh=[335, 239.70]  taH=56.38  active=BODY  tip='提交中…'      ← 回到原位

refresh-btn 出现过的坐标分布：
  (335, 239.70) × 21   ← 静止态，占绝大多数
  (335, 257.33) × 4    ← 聚焦态
  (335, 252.98)/(244.27)/(244.34)/(249.81)/(253.38)/(256.80)/(252.94)/(244.16) × 各 1
```

**关键观察**：

- 位移是**一次性**的，整个过渡只持续 **5 帧（约 200ms）**，之后就完全静止。
- 元素在两次点击之间的**绝大部分时间是静止的**。
- 但旧版日志显示 Playwright 在 **5000ms（第 8 节）** 和 **30000ms（第 9 节）**
  里**一次都没成功** —— 这与「一次性 200ms 位移」**对不上**。

> 也就是说：**「工具栏位移」本身不足以解释旧版的长时间失败**。
> 真正的失败条件是别的 —— 见下面的对照实验。

**对照实验 2（`_probe_unstable.py`）：「持续位移」和「旧版失败」的日志签名不同**

先看**持续位移**时 Playwright 的完整日志（注入一个 `.2s` 无限循环的 CSS 动画，
让 `.toolbar` 持续上下摆动 3px）：

```
Page.click: Timeout 8000ms exceeded.
Call log:
  - waiting for locator("#refresh-btn")
    - locator resolved to <button title="刷新" id="refresh-btn" ...>
  - attempting click action
      2 × waiting for element to be visible, enabled and stable
        - element is not stable
    - retrying click action
    - waiting 20ms
      2 × waiting for element to be visible, enabled and stable
        - element is not stable
    - retrying click action
      - waiting 100ms
    11 × waiting for element to be visible, enabled and stable
       - element is not stable
     - retrying click action
       - waiting 500ms
```

对照实验（静止 → 动画 → 移除动画）结果：**A 成功(0.9s) / B 失败(8.0s) / C 成功(0.8s)**。

**关键差异**：元素**持续位移**时，Playwright 会**反复重试**，
日志里有一堆 `element is not stable` + `retrying click action` + `waiting Nms`。

而**旧版的真实日志**是：

```
  - waiting for locator("#refresh-btn")
    - locator resolved to <button title="刷新" id="refresh-btn" ...>
  - attempting click action
    - waiting for element to be visible, enabled and stable
```

**只有这一行，后面什么都没有** —— 连 `element is not stable` 都没有。

> 🔑 **两者签名完全不同**。这说明旧版失败**不是**「元素在持续位移」，
> 而是 **stable 判定那个 Promise 从未 resolve** ——
> Playwright 卡在「等两帧 rAF」上，而 **rAF 根本没被调度**。

**对照实验 1（`_probe_hidden.py`）：标签页可见性会改变 rAF 调度**

Playwright 判定元素 stable 的实现是**取两帧**：

```js
const rect = element.getBoundingClientRect();
await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
const rect2 = element.getBoundingClientRect();
```

**要取两帧就得等两次 rAF。** 实测 A/B/C 三段对照：

| 段 | 状态 | `visibilityState` | rAF 实际耗时 | 点击 |
|---|---|---|---|---|
| A | 前台可见 | `visible` | 1515ms（正常） | ✅ 成功（1.4s） |
| B | 被第二个标签页抢前台 | `visible` | **5922ms**（被节流 ~4 倍） | ❌ 失败（5.0s 超时） |
| C | 切回前台 | `visible` | 1513ms（恢复） | ✅ 成功（0.4s） |

**要点**：B 段 `document.visibilityState` 依然报 `visible`（Chromium 的
`bring_to_front` 不一定立刻改 `visibilityState`），**但 rAF 已经被节流** ——
`rAF 1500ms 内是否被调度` 那个探针耗时从 1515ms 暴涨到 **5922ms**。
rAF 一旦被节流，Playwright 的 stable 判定就要等更久。

> ⚠️ **这是一个重要的测试夹具教训**：E2E 跑浏览器时，
> **任何其他窗口抢焦点都会让点击变慢甚至超时**。
> 这类失败**与产品代码无关**，但会以「产品缺陷」的形态出现在报告里。
> 本次 E2E 两次连续 68/68 全绿，很大程度上也取决于跑测试时没有别的窗口抢焦点。

> 📌 B 段报错是 `waiting for locator("#refresh-btn")`（**连元素都没找到**），
> 与旧版的 `waiting for element to be visible, enabled and stable` **不是同一种**。
> 所以「标签页隐藏」**不是**旧版失败的直接原因。

**对照实验 3（`_probe_frozen.py`）：CDP 冻结页面 → 未复现**

用 CDP `Page.setWebLifecycleState: 'frozen'` **直接冻结页面**，rAF 停摆是确定性的，
不依赖窗口焦点这类不确定因素。结果：**A 成功(1.5s) / B 冻结仍成功(1.1s) / C 成功(0.6s)**。
→ 说明 Playwright 的 stable 判定**不走页面的 `requestAnimationFrame`**。

**对照实验 4（`_probe_saturate.py`）：主线程占满 → 未复现**

注入 `setTimeout(0)` 忙循环 + 每轮改 `#list-count`（模拟 `renderPager()` 反复重绘
会改变 `#refresh-btn` 的横向位置）。结果：**A 成功(0.4s) / B 占满仍成功(2.2s) / C 成功(0.7s)**。
→ 主线程饱和**不足以**让 Playwright 判定失败。

### 旧版失败的最终定性

**五个假设全部被排除**：

| 假设 | 验证方式 | 结果 |
|---|---|---|
| 元素持续位移 | `_probe_unstable.py` 注入持续动画 | ❌ 签名不同（日志是一大坨重试行） |
| 标签页隐藏 / 焦点丢失 | `_probe_hidden.py` A/B/C 对照 | ❌ 签名不同（`waiting for locator`） |
| rAF 停摆（CDP 冻结） | `_probe_frozen.py` | ❌ 完全没复现 |
| 主线程饱和 | `_probe_saturate.py` | ❌ 完全没复现 |
| `:focus-within` 一次性位移 | `_probe_frames.py` 2161 帧逐帧 | ❌ 只持续 5 帧 / 200ms，之后完全静止 |

**结论：旧版第 8/9 节的失败是**一次性的、无法稳定复现的事件**，
且所有**产品侧**的可疑因素都被逐一排除：

- 帧级数据（2161 帧）证明产品代码里**没有任何持续位移** ——
  唯一的位移是提交框 `:focus-within` 引发的一次性过渡（200ms）。
- 完整复刻旧版流程后，元素连续 20 秒**零位移**，旧版定位器点击**成功**。
- 修复后**连续两次**跑 `test/qa_browser.py`，均 **68 / 68 通过，0 FAIL**（exit 0）。

**因此定性为：偶发的测试夹具 / 环境问题，不是产品缺陷。**

> 其中**唯一确定性的**、属于我方的缺陷是：
> **旧版第 8 节的定位器选错了目标** ——
> `text=/已拉走|标记|拉走/` 匹配到的是工具栏筛选 tab（`index.html:73`），
> 而不是阅读区的按钮（阅读区**本来就没有**这个按钮，见 §7.5）。
> 这一条与产品无关，但**必须修**（已修）。

**已做的修正**（都在 `test/qa_browser.py`，属测试自身修复）：

| 位置 | 改动 | 原因 |
|---|---|---|
| `switch_filter()` 助手 | 点 tab 后等「列表条目集合真的变了」再断言 | 绕开 BUG-5 竞态，测的是筛选功能本身 |
| 第 8 节 | 改为断言「阅读区没有『标记拉走』按钮」+ 用后端 API 验证 `POST /pulled` 契约 | 原定位器匹配到了工具栏 tab，测的不是这个功能 |
| 第 9 节 | 用 `click_with_diag()`，失败时打印**完整** Playwright 错误 + 连续采样 | 旧代码 `str(e)[:150]` 把真实原因截断了 |

**复验结果**：连续两次跑 `test/qa_browser.py`，均 **68 / 68 通过，0 FAIL**（exit 0）。

---

## 六、复现命令（供两侧自查）

```bash
cd "M:\idea center"

# 后端契约测试（应 111/111）
python test/qa_contract.py

# 后端真实 HTTP 测试（应 45/45）
python test/qa_live.py

# 后端专项探针（BUG-1 / BUG-2 根因 + 修复验证）
python test/qa_backend_probe.py

# 前端浏览器 E2E
# 1) 起隔离测试服务（独立 data 目录；本轮用 8766）
python test/serve_for_browser.py 8766
# 2) 重置种子数据
python test/seed_browser_env.py --reset
# 3) 跑 E2E（端口要与起服务时一致）
python test/qa_browser.py 8766

# BUG-5 竞态验收（确定性，前端修复后的验收标准）
python test/_probe_race_det.py 8766

# BUG-5 竞态附加回归（连点收敛 / 过期响应不闪回 / 定时刷新不堆积）
# ⚠️ 依赖 test/_blocks/ 下的三个 JS 片段（js_ids / hook_slow / hook_all）
python test/qa_race_extra.py 8766
```

> 注：`serve_for_browser.py` 用独立 `test/.browser_env/` 目录，不会碰真实的 `data/`。
> 所有测试数据都在临时目录里，真实的 `M:\idea center\data\` 全程未被写入。
>
> 🔴 **改完前端/后端代码必须重启服务再测**（uvicorn 没开 `--reload`）。
> 本轮最大的一次假失败就来自这里：8765 上挂着一个**改代码之前**启动的旧进程，
> 测出来的是旧行为，看起来像「修复没生效」。现在统一在 **8766** 跑新代码。
> 换端口后 `serve_for_browser.py` 会用同一个 env 目录**覆写** `config.ini`，
> 所以**不能同时起两个不同端口的服务**。
>
> ⚠️ **不要并行跑两个浏览器测试**：它们共用 8766 端口和同一个
> `test/.browser_env/`（`serve_for_browser.py` 启动时还会覆写 config.ini）。
> 本轮就吃过亏：E2E 与 `qa_race_extra.py` 同时跑，互相污染了对方的请求数据。

---

## 七、结论

- **后端**：BUG-1、BUG-2 已修复并通过全部自动化验证（契约 **111/111**、真实 HTTP **45/45**、
  `qa_oserror_unit.py` 全通过）。✅
- **前端**：BUG-3（+BUG-3b）、BUG-4、**BUG-5 已修复**，`test/qa_browser.py` **68/68 全绿**（exit 0，连续两次）。✅
  - BUG-3 修法：`static/app.css` 全局 `[hidden]{display:none !important}`。
  - BUG-4 修法：`static/app.js` 三层（恢复编辑框 + 编辑期间不刷新 + 重绘期间屏蔽 blur）。
  - BUG-5 修法：`static/app.js` 请求序号 `loadSeq`（只认最后一次）+ 定时刷新单拍节流。
  - 额外修掉：失败条目上的「改标题」铅笔（后端对 failed 一律 400）。
- BUG-3 / BUG-4 / BUG-5 都是**用户可直接感知的功能性缺陷**，BUG-3 尤其严重（正文被完全遮挡）。
  现已全部关闭。

### BUG-5（前端，2026-12-03 已关闭）

**原缺陷**：上一次加载未完成时点筛选 tab，这次切换会被 `loadList()` 开头的
`if (state.loading) return;` **静默丢弃** —— `state.filter` 已切、tab 高亮已变，
但**请求没发出去**，列表还是旧数据（用户看到「点了筛选，列表没变」）。

- 复现：**确定性**（`test/_probe_race_det.py`，注入 3 秒 fetch 延迟）
  → 修复前实验组 `items=6`（全量）而应为 `items=3`（done），请求里**没有** `state=done`。
- 修复：`static/app.js` 改用**请求序号 `loadSeq`（只认最后一次）**，并给 10 秒定时
  刷新单独加一拍节流。详见 **§四「BUG-5 的实际修法（已落地）」**。
- 复验（集成测试会话**独立**跑，非采信前端会话自报）：
  - `test/_probe_race_det.py` → 实验组 `items=3`、`done_badges=3`、
    请求**带** `state=done` → **竞态未复现** ✅（留档 `test/_probe_race_fix.txt`）
  - `test/qa_browser.py` → **68 / 68，0 失败，exit 0**，**连续两次**
    （留档 `test/_e2e_fix1.txt`、`test/_e2e_fix2.txt`）
  - `test/qa_contract.py` → **111 / 111，exit 0**；`test/qa_live.py` → **45 / 45，exit 0**
    （留档 `test/_final_contract.txt`、`test/_final_live.txt`）—— 前端改动**无后端回归**
  - `test/qa_race_extra.py` → 连点 tab / 过期响应不闪回 / 定时刷新不堆积（留档 `test/_race_extra_indep.txt`）
- 改动范围复核：与修复前备份 `test/app.js.pre-bug5-fix.bak` 做 diff，
  855 → 886 行，**删除的只有 3 行**（`if (state.loading) return;` 早退 + 收尾两行移入守卫内），
  新增全是 `loadSeq` 序号逻辑与注释。`app.css` / `index.html` / `app/` **一行未动**。
  9 个 `loadList()` 调用点逐个复核：用户主动发起的（切筛选 / 翻页 / 点刷新 / 存标签）
  一律照发、由序号收敛；唯一的自动触发（10 秒定时器）自带一拍节流，不会堆积。

### 本轮排除的伪问题（6 项）

源码模式不含 front-matter、index.html 无 `id=toast`、编辑入口在列表项、
favicon 404、XSS 测试自造的 `/x` 404、阅读区无「标记拉走」按钮 ——
理由逐条见 **§五**。

### 旧版 E2E「第 8/9 节失败」的定性

**一次性的测试夹具/环境问题，不是产品缺陷。**
五个假设（持续位移 / 标签页隐藏 / rAF 停摆 / 主线程饱和 / `:focus-within` 位移）
全部被逐一对照实验排除，2161 帧逐帧数据证明产品代码**没有任何持续位移**。
详见 **§五** 的「旧版 E2E『第 8 节 FAIL / 第 9 节 Traceback』的真正原因」。

> ⚠️ 但由此暴露一条**流程教训**：E2E 跑浏览器时，任何其他窗口抢焦点都会让
> Playwright 的点击变慢甚至超时（实测 rAF 被节流 4 倍）。
> 这类失败**与产品无关**，却会以「产品缺陷」的形态出现在报告里 ——
> 以后跑 E2E 前应**确保没有别的窗口抢焦点**。

### BUG-5 复验期间发现的两处测试资产缺陷（我方问题，已修）

复验 BUG-5 修复的过程中，发现并修正了两个**测试自身**的问题，
与产品代码无关，记录下来避免下次重复排查：

1. **「提交后 textarea 被清空」是时序敏感断言**（`qa_browser.py`）。
   旧断言在 `click` 后固定等 2000ms 就去查 `input_value` ——
   但 `ta.value = ""`（`app.js:149`）只在 POST **成功返回后**才执行，
   而 tip 在 `await` **之前**（`app.js:136`）就写成了「提交中…」，
   所以固定等待「看起来有反馈」**不能证明提交已落地**。
   本轮独立复验时 POST 偶发慢于 2s → 假 FAIL（67/68）；
   前端会话同一断言却 PASS（68/68）—— 恰好证明它在抖。
   **已修**：改为 `wait_for_function` 显式等「textarea 被清空」这一
   唯一只在 POST 成功后发生的信号（上限 8s），并输出实际等待毫秒数。
   修复后实测等待仅 240ms，两次 E2E 全绿。

2. **`qa_race_extra.py` 依赖的 `test/_blocks/` 被误删**。
   前端会话修复 BUG-5 后清理临时文件时，把 `_blocks/js_ids.js`、
   `hook_slow.js`、`hook_all.js` 一起删了，导致该脚本
   `FileNotFoundError` 无法运行。**已重建**（内容按脚本用法反推），
   并已在 §六 复现命令里标注这层依赖，防止再次被当垃圾清理。
   > 教训：清理临时文件前，先 `grep` 一遍 `_blocks`、`_probe_*` 的引用；
   > 「看起来没人用」的片段可能正被验收脚本 `io.open` 着。

---

## 八、当前状态总览

| 编号 | 归属 | 状态 | 严重度 |
|---|---|---|---|
| BUG-1 `GET /api/` 404 | 后端 | ✅ 已修并复验 | 中 |
| BUG-2 非法静态路径 500 | 后端 | ✅ 已修并复验 | 中 |
| BUG-3 `hidden` 被 CSS 覆盖，正文被遮 | 前端 | ✅ 已修并复验 | **高** |
| BUG-3b 无原文链接时「原文」按钮变死链 | 前端 | ✅ 已修并复验 | 中 |
| BUG-4 定时刷新冲掉正在编辑的标题 | 前端 | ✅ 已修并复验 | **高** |
| BUG-5 切筛选被 `state.loading` 早退吞掉 | 前端 | ✅ 已修并复验 | 中 |
| 第 5 个前端缺陷：失败条目仍画「改标题」铅笔 | 前端 | ✅ 顺手修掉 | 低 |
| 依赖版本漂移（fastapi 0.115 vs 实机 0.165） | 后端 | ⚪ 非阻塞，仅记录 | 低 |

**测试资产当前状态**（BUG-5 修复后，集成测试会话独立复跑，2026-12-03）：

```
qa_contract.py             111 / 111  exit 0  ✅   （_final_contract.txt）
qa_live.py                  45 /  45  exit 0  ✅   （_final_live.txt）
qa_browser.py               68 /  68  exit 0  ✅   连续两次（_e2e_fix1.txt / _e2e_fix2.txt）
qa_race_extra.py            14 /  14  exit 0  ✅   （_race_extra_indep.txt）
_probe_race_det.py          竞态未复现        ✅   （_probe_race_fix.txt）
qa_oserror_unit.py          全部通过   exit 0  ✅
qa_hidden_audit.py          全部通过   exit 0  ✅   （CSS 隐患已被 app.css:117 全局兜底覆盖）
qa_hidden_audit_selftest.py 全部通过   exit 0  ✅
qa_backend_probe.py         全部通过   exit 0  ✅
node --check static/app.js  语法 OK           ✅
```

**真实数据目录未被污染**：`M:\idea center\data\` 全程 **0 个文件**，只有
`done/ failed/ gone/ queue/` 四个空子目录，所有测试数据都在 `test/.browser_env/` 里。

**当前运行状态**：复验结束后，8766 上的隔离测试服务**已停止**（前端 `static/`、
后端 `app/` 的代码改动都还在工作区里，本目录不是 git 仓库，**两侧均未提交**）。
下次按 §六 复现前，需要先重新起服务并 `seed_browser_env.py --reset`。

**BUG-5 修复的改动范围**：仅 `static/app.js`（855 → 886 行，删除 3 行）；
`static/app.css`、`static/index.html`、`app/` 一行未动。
修复前备份留档 `test/app.js.pre-bug5-fix.bak`。

---

## 九、最终结论

**5 个产品缺陷（BUG-1 ~ BUG-5）全部关闭，无遗留。**

| 归属 | 缺陷 | 用户影响 | 状态 |
|---|---|---|---|
| 后端 | BUG-1 `GET /api/` 404 | API 索引不可用 | ✅ 已修并复验 |
| 后端 | BUG-2 非法静态路径 500 | 服务器错误 | ✅ 已修并复验 |
| 前端 | BUG-3 `hidden` 被 CSS 覆盖 | **正文被完全遮挡** | ✅ 已修并复验 |
| 前端 | BUG-3b 「原文」按钮变死链 | 点击无反应 | ✅ 已修并复验 |
| 前端 | BUG-4 定时刷新冲掉编辑中的标题 | **用户输入丢失** | ✅ 已修并复验 |
| 前端 | BUG-5 切筛选被静默丢弃 | **点了筛选列表没变** | ✅ 已修并复验 |

**本轮复验的性质说明**：所有结论均由集成测试会话**独立执行**得到，
未采信前端/后端会话的自报结果。复验过程中确实发现前端报告与实测有过一处不符：
BUG-5 修复后我独立跑 E2E 得到 67/68（「提交后 textarea 被清空」FAIL），
而前端留档是 68/68。经定位，**两边都没错** —— 该断言本身是时序敏感的
（固定等 2000ms，但清空只在 POST 返回后才发生），一次抖动一次通过正是抖动的特征。
改为显式等待后连续两次 68/68。详见 **§七「BUG-5 复验期间发现的两处测试资产缺陷」**。

**唯一非阻塞遗留**：`requirements.txt` 钉的版本（fastapi 0.115.* / uvicorn 0.32.*）
与实机（fastapi 0.165.0 / starlette 1.10.0 / uvicorn 0.55.0 / pydantic 2.14.4）不一致。
测试全部通过说明实机版本可用，但**部署环境应按 requirements.txt 或反向同步**，
否则换机器跑可能出现未验证过的版本组合。见 **§二「附：依赖版本漂移」**。

/* ============================================================
 * SnippetDropNest 前端（纯静态，原生 JS）
 * §9 布局：左侧列表 + 右侧阅读区
 * §9.4 marked + DOMPurify 渲染
 * 接口契约见方案 §7
 * ============================================================ */

"use strict";

/* ---------- 配置 ---------- */
const API = {
  links:    "/api/links",
  uploads:  "/api/uploads",
  texts:    "/api/texts",
  items:    "/api/items",
  trash:    "/api/trash",
};
const PAGE_SIZE = 200;   // §9.2 / §7.2

/* 11 个领域标签 → CSS class（§5.4.3 词表） */
const TAG_CLASS = {
  "AI":       "tag-ai",
  "编程":     "tag-code",
  "前端":     "tag-fe",
  "操作系统": "tag-os",
  "开源":     "tag-oss",
  "效率工具": "tag-tool",
  "硬件":     "tag-hw",
  "设计":     "tag-design",
  "职场":     "tag-work",
  "安全":     "tag-sec",
  "生活":     "tag-life",
};
function tagClass(t) {
  const key = String(t == null ? "" : t);
  // 用 hasOwnProperty，避免 "constructor"/"toString" 之类原型键命中。
  // 返回值统一 esc，模板里 class="${tagClass(t)}" 不再依赖调用方。
  if (Object.prototype.hasOwnProperty.call(TAG_CLASS, key)) {
    return esc(TAG_CLASS[key]);
  }
  return "tag-default";
}

/* 站点头像：按域名算一个稳定色相（0~359），英文首字母作标识 */
function hueOf(domain) {
  const d = (domain || "?").toLowerCase();
  let h = 0;
  for (let i = 0; i < d.length; i++) h = (h * 31 + d.charCodeAt(i)) >>> 0;
  return h % 360;
}
function initialOf(domain) {
  const d = (domain || "?").replace(/^www\./, "").trim();
  return (d.charAt(0) || "?").toUpperCase();
}

/* ---------- 状态 ---------- */
const state = {
  items: [],
  total: 0,
  offset: 0,
  filter: "",
  submitMode: "link",       // link | upload | text
  uploading: false,
  // 阅读区当前是不是纯文本条目（决定阅读模式走 textContent 还是 marked）
  isPlainText: false,
  expandedArchives: new Set(),
  archiveEntries: {},       // id -> {archive, items}
  activeEntryKey: null,     // archiveId:index
  activeId: null,
  activeEl: null,
  loading: false,
  // 阅读区当前内容，供「阅读 / 源码」切换
  currentBody: "",
  currentMd: "",
  viewMode: "read",
  deepLinked: false,
  // 正在内联改标题的条目（id + 实时内容）。
  // 为什么需要这两个字段：列表是 innerHTML 整体重绘的，重绘会把正在编辑的
  // <input class="title-input"> 连同用户已经输入的内容一起冲掉（BUG-4）。
  // 有了这两个字段，重绘之后可以把编辑框恢复回去。
  editingId: null,
  editingVal: "",
  // 列表重绘中。为 true 时忽略 title-input 的 blur —— 见 startTitleEdit 注释。
  redrawing: false,
  // 批量选择模式：列表每项前出现勾选框，选中的可批量移入回收站。
  batchMode: false,
  selected: new Set(),
  // 回收站弹层里的批量选择
  trashItems: [],
  trashSelected: new Set(),
};

/* ---------- 工具 ---------- */
const $  = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const HH = String(d.getHours()).padStart(2, "0");
  const MM = String(d.getMinutes()).padStart(2, "0");
  return `${mm}-${dd} ${HH}:${MM}`;
}

function fmtTimeFull(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const y = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const HH = String(d.getHours()).padStart(2, "0");
  const MM = String(d.getMinutes()).padStart(2, "0");
  return `${y}-${mm}-${dd} ${HH}:${MM}`;
}

function truncate(s, n) {
  s = s == null ? "" : String(s);
  return s.length > n ? s.slice(0, n) + "…" : s;
}

function fmtSize(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function fmtLabel(format) {
  return String(format || "md").toUpperCase();
}

/* 上传拒绝原因 → 用户看得懂的一句话（后端 reason 是稳定枚举） */
const UPLOAD_REASON = {
  unsupported_type: "格式不支持（PDF 等即将支持）",
  too_large: "文件超过大小上限",
  empty: "空文件",
  invalid_encoding: "不是 UTF-8 文本",
  not_text: "不是有效的文本文件",
  io_error: "写入失败，请重试",
  archive_invalid: "压缩包无效或已损坏",
  archive_encrypted: "压缩包不能加密",
  archive_too_many_files: "压缩包文件数量超限",
  archive_too_large: "压缩包解压后体积超限",
  archive_empty: "压缩包是空的",
  archive_unsafe_path: "压缩包包含不安全路径",
};
function uploadReason(reason) {
  return UPLOAD_REASON[reason] || "上传失败";
}

function isUploadItem(it) {
  return !!it && (it.origin === "upload" || it.state === "uploaded");
}

/* 纯文本录入的条目：和上传件同构（origin=upload），但前端要按纯文本
 * 区分徽标、标题推断、下载名与「原文外链」。判据是 format="txt" +
 * engine="text:plain"（老条目没有 engine，不会误判）。 */
function isTextItem(it) {
  if (!it) return false;
  return String(it.format || "").toLowerCase() === "txt"
    && (it.origin === "upload" || it.state === "uploaded");
}
function isTextFm(fm) {
  return !!fm && String(fm.format || "").toLowerCase() === "txt"
    && String(fm.engine || "") === "text:plain";
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body && body.detail) msg = body.detail;
      else if (body && body.errors) msg = body.errors.join("; ");
    } catch (_) {}
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : res.text();
}

/* ---------- 提交链接 §7.1 ---------- */
async function submitLinks() {
  const ta = $("#submit-urls");
  const urls = ta.value.split("\n").map(s => s.trim()).filter(Boolean);
  if (!urls.length) { ta.focus(); return; }
  if (urls.length > 20) {
    _failProcess("一次最多提交 20 条链接");
    return;
  }
  const btn = $("#submit-btn");
  const original = ta.value;
  btn.disabled = true;
  ta.value = "";                 // 立刻清空：点了就有反馈
  _startProcess("提交中…");
  try {
    const r = await api(API.links, {
      method: "POST",
      body: JSON.stringify({ urls }),
    });
    const accRows = r.accepted || [];
    const acc = accRows.length;
    const dup = (r.duplicated || []).length;
    const rej = (r.rejected || []).length;
    const ids = accRows.map(x => x && x.id).filter(Boolean);
    _addProcessIds(ids, "link", acc, rej, dup);

    // 立即刷新；若当前筛选会把新链接藏起来，切到「全部」。
    if (acc && state.filter && state.filter !== "done") {
      setFilter("");                 // 内部会 loadList()
    } else {
      loadList();
    }

    if (acc && ids.length) {
      _ensureProcessPolling();
    } else if (acc) {
      // 合同里 accepted 应带 id；万一没有，至少别让状态卡在解析中。
      _showProcess(_processCounts() + " · 解析完成", "ok");
      _scheduleProcessClear(2000);
    } else {
      const parts = [];
      if (dup) parts.push(`重复 ${dup}`);
      if (rej) parts.push(`拒绝 ${rej}`);
      _failProcess("提交完成：" + (parts.join(" · ") || "没有新增链接"), 4500);
    }
  } catch (e) {
    ta.value = original;        // 失败恢复，别丢用户粘贴的内容
    _failProcess("提交失败：" + e.message);
  } finally {
    btn.disabled = false;
  }
}

function showTip(el, text, kind) {
  el.textContent = text;
  el.className = "tip" + (kind ? " " + kind : "");
  if (kind === "ok") setTimeout(() => { if (el.textContent === text) el.textContent = ""; }, 3500);
}

/* ---------- 提交/上传后的持续状态机 ----------
 *
 * 不依赖固定 setTimeout 猜“完成”：提交成功后按 accepted ids 轮询
 * /api/items，直到这些 id 出现在 done/pulled/failed 列表里。
 * 列表刷新、筛选、批量、回收站都不会碰这个元素。
 */
const PROCESS = {
  pending: new Set(),
  linkTotal: 0,
  uploadTotal: 0,
  linkRejected: 0,
  uploadRejected: 0,
  duplicated: 0,
  failed: 0,
  pollTimer: 0,
  clearTimer: 0,
  finishTimer: 0,
  startedAt: 0,
  visible: false,
  phase: "idle",
};

function _processEl() {
  return $("#process-status");
}

function _processCounts() {
  const parts = [];
  const accepted = PROCESS.linkTotal + PROCESS.uploadTotal;
  if (accepted) parts.push(`已提交 ${accepted}`);
  const rejected = PROCESS.linkRejected + PROCESS.uploadRejected;
  if (rejected) parts.push(`失败 ${rejected}`);
  if (PROCESS.duplicated) parts.push(`重复 ${PROCESS.duplicated}`);
  return parts.join(" · ");
}

function _showProcess(text, kind) {
  const el = _processEl();
  if (!el) return;
  el.hidden = false;
  el.classList.remove("closing");
  el.className = "process-status" + (kind ? " " + kind : "");
  $("#process-status-text").textContent = text;
  PROCESS.visible = true;
}

function _cancelProcessClear() {
  if (PROCESS.clearTimer) {
    clearTimeout(PROCESS.clearTimer);
    PROCESS.clearTimer = 0;
  }
  const el = _processEl();
  if (el) el.classList.remove("closing");
}

function _resetProcess() {
  if (PROCESS.pollTimer) {
    clearInterval(PROCESS.pollTimer);
    PROCESS.pollTimer = 0;
  }
  if (PROCESS.finishTimer) {
    clearTimeout(PROCESS.finishTimer);
    PROCESS.finishTimer = 0;
  }
  _cancelProcessClear();
  PROCESS.pending.clear();
  PROCESS.linkTotal = 0;
  PROCESS.uploadTotal = 0;
  PROCESS.linkRejected = 0;
  PROCESS.uploadRejected = 0;
  PROCESS.duplicated = 0;
  PROCESS.failed = 0;
  PROCESS.visible = false;
  PROCESS.phase = "idle";
  const el = _processEl();
  if (el) {
    el.hidden = true;
    el.className = "process-status";
    $("#process-status-text").textContent = "";
  }
}

function _startProcess(text) {
  _cancelProcessClear();
  if (PROCESS.finishTimer) {
    clearTimeout(PROCESS.finishTimer);
    PROCESS.finishTimer = 0;
  }
  PROCESS.startedAt = Date.now();
  // 上一轮已经淡出清理过 → 重新从零开始；仍在显示则保留累计计数。
  if (!PROCESS.visible) {
    PROCESS.linkTotal = 0;
    PROCESS.uploadTotal = 0;
    PROCESS.linkRejected = 0;
    PROCESS.uploadRejected = 0;
    PROCESS.duplicated = 0;
    PROCESS.failed = 0;
    PROCESS.pending.clear();
  }
  PROCESS.phase = "pending";
  _showProcess(text || "处理中…", "pending");
}

function _pendingText() {
  return (_processCounts() || "处理中") + " · 解析中…";
}

function _scheduleProcessClear(ms) {
  _cancelProcessClear();
  PROCESS.clearTimer = setTimeout(() => {
    PROCESS.clearTimer = 0;
    const el = _processEl();
    if (!el) return;
    el.classList.add("closing");
    PROCESS.clearTimer = setTimeout(_resetProcess, 280);
  }, ms);
}

function _finishProcess() {
  if (PROCESS.pending.size) return;
  // 让“解析中”至少可见 800ms，避免响应太快时用户只看到结果、
  // 看不到过程；完成判定本身仍完全由轮询结果驱动。
  const remain = 800 - (Date.now() - PROCESS.startedAt);
  if (remain > 0) {
    if (PROCESS.finishTimer) clearTimeout(PROCESS.finishTimer);
    PROCESS.finishTimer = setTimeout(_finishProcess, remain);
    return;
  }
  PROCESS.finishTimer = 0;
  if (PROCESS.pollTimer) {
    clearInterval(PROCESS.pollTimer);
    PROCESS.pollTimer = 0;
  }
  PROCESS.phase = "done";
  let text = (_processCounts() || "处理完成") + " · 解析完成";
  if (PROCESS.failed) text += `（${PROCESS.failed} 条失败）`;
  _showProcess(text, PROCESS.failed ? "err" : "ok");
  _scheduleProcessClear(2000);
}

async function _pollProcess() {
  if (!PROCESS.pending.size) {
    _finishProcess();
    return;
  }
  let changed = false;
  try {
    const r = await api(`${API.items}?limit=500&offset=0`);
    const byId = new Map((r.items || []).map(x => [x.id, x]));
    for (const id of Array.from(PROCESS.pending)) {
      const item = byId.get(id);
      if (!item) continue;
      PROCESS.pending.delete(id);
      changed = true;
      if (item.state === "failed") PROCESS.failed++;
    }
  } catch (_) {
    // 网络抖动不判失败，下一轮继续
  }
  if (changed) loadList();
  if (!PROCESS.pending.size) {
    _finishProcess();
  } else {
    PROCESS.phase = "pending";
    _showProcess(_pendingText(), "pending");
  }
}

function _ensureProcessPolling() {
  if (!PROCESS.pollTimer) {
    PROCESS.pollTimer = setInterval(_pollProcess, 1000);
    // 不要用固定等待猜完成；这里只是立刻查一次，之后仍以接口结果为准。
    _pollProcess();
  }
}

function _addProcessIds(ids, kind, accepted, rejected, duplicated) {
  if (kind === "link") {
    PROCESS.linkTotal += accepted || 0;
    PROCESS.linkRejected += rejected || 0;
  } else {
    PROCESS.uploadTotal += accepted || 0;
    PROCESS.uploadRejected += rejected || 0;
  }
  PROCESS.duplicated += duplicated || 0;
  for (const id of ids || []) if (id) PROCESS.pending.add(id);
  if (PROCESS.pending.size) {
    PROCESS.phase = "pending";
    _showProcess(_pendingText(), "pending");
    _ensureProcessPolling();
  }
}

function _failProcess(text, ms) {
  if (PROCESS.pollTimer) {
    clearInterval(PROCESS.pollTimer);
    PROCESS.pollTimer = 0;
  }
  PROCESS.pending.clear();
  PROCESS.phase = "error";
  _showProcess(text, "err");
  _scheduleProcessClear(typeof ms === "number" ? ms : 4500);
}

/* ---------- 链接 / 文本 / 上传文档 三模式 ---------- */
function setSubmitMode(mode) {
  state.submitMode = mode;
  $$("#submit-mode .seg").forEach(b => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  const link = $("#pane-link"), upload = $("#pane-upload"), text = $("#pane-text");
  if (link) link.hidden = mode !== "link";
  if (upload) upload.hidden = mode !== "upload";
  if (text) text.hidden = mode !== "text";
  if (mode === "link") {
    const ta = $("#submit-urls");
    if (ta) setTimeout(() => ta.focus(), 0);
  } else if (mode === "upload") {
    const dz = $("#dropzone");
    if (dz) setTimeout(() => dz.focus(), 0);
  } else {
    const ta = $("#text-body");
    if (ta) setTimeout(() => ta.focus(), 0);
  }
  // 文本模式：回到这一页时把上次没提交的草稿的标题推断提示同步出来
  if (mode === "text") updateTextHit();
}

/* 文本模式标题推断预览：与后端 textingest.infer_title 同口径
 * （首个非空行 → 去行首结构标记 → 再去**成对**强调符）。
 * 不成对的 * 保留（*args / a*b 是正常正文）。
 * 只用于给用户吃个定心丸，真正的标题以后端返回的 accepted.title 为准。 */
function inferTextTitle(body) {
  const rePrefix = /^(?:#{1,6}\s+|>\s*|[ \t]*[-*+]\s+(?:\[[ xX]\]\s+)?|(?:\d+[.)])\s+|[=\-*_]{3,}\s*$)/;
  const lines = String(body || "").replace(/\r\n?/g, "\n").split("\n");
  for (const line of lines) {
    let s = line.trim().replace(rePrefix, "");
    // 成对强调符去掉（与后端 _INLINE_PAIRS 一一对应）；不成对的保留
    s = s.replace(/\*\*(?=\S)((?:[^*\n])+?)(?<=\S)\*\*/g, "$1")
         .replace(/__(?=\S)((?:[^_\n])+?)(?<=\S)__/g, "$1")
         .replace(/~~(?=\S)(.+?)(?<=\S)~~/g, "$1")
         .replace(/`([^`\n]+)`/g, "$1")
         .replace(/(?<!\S)\*([\w\u4e00-\u9fff]+?)\*(?!\w)/g, "$1");
    s = s.trim();
    if (s) return s.slice(0, 300);
  }
  return "";
}

function updateTextHit() {
  const box = $(".text-hit");
  const ta = $("#text-body");
  const titleInput = $("#text-title");
  if (!box || !ta) return;
  const typed = (titleInput && titleInput.value || "").trim();
  const hasBody = !!(ta.value || "").trim();
  if (typed) {
    box.classList.remove("on");
    box.innerHTML = "";
    return;
  }
  if (!hasBody) {
    box.classList.add("on");
    box.innerHTML = `<span class="th-label">正文为空</span>
      <span class="th-value">粘贴文本，或切换到「链接 / 上传」</span>`;
    return;
  }
  const guess = inferTextTitle(ta.value);
  box.classList.add("on");
  box.innerHTML = `<span class="th-label" title="正文按纯文本保存，标题取正文首行">自动标题</span>
    <span class="th-value">${esc(guess || "（未填标题，按时间生成）")}</span>`;
}

/* ---------- 纯文本录入 §7.1c ----------
 * 与上传 md 同一条链路：POST /api/texts → done 条目 → 共享状态机
 * 「已提交 N · 解析中… → 解析完成 → 淡出」+ 列表刷新。
 * 正文按纯文本处理：后端只做文本清洗与落盘，HTML/脚本一律当字符存。 */
async function submitText() {
  const ta = $("#text-body");
  const titleInput = $("#text-title");
  const btn = $("#text-submit");
  if (!ta || !btn) return;
  const text = ta.value;
  const title = (titleInput && titleInput.value || "").trim();

  if (!text.trim()) {
    ta.focus();
    const field = $(".text-body-field");
    if (field) field.classList.add("invalid");
    updateTextHit();
    _failProcess("正文不能为空", 2500);
    return;
  }
  const field = $(".text-body-field");
  if (field) field.classList.remove("invalid");
  updateTextHit();

  btn.disabled = true;
  _startProcess("提交中…");
  try {
    const r = await api(API.texts, {
      method: "POST",
      body: JSON.stringify({ title, text }),
    });
    const accRows = r.accepted || [];
    const acc = accRows.length;
    const dup = (r.duplicated || []).length;
    const rej = (r.rejected || []).length;
    const ids = accRows.map(x => x && x.id).filter(Boolean);
    _addProcessIds(ids, "upload", acc, rej, dup);

    // 提交成功才清空草稿；失败保留，别丢用户输入的正文。
    ta.value = "";
    if (titleInput) titleInput.value = "";
    updateTextHit();

    // 文本条目就是普通 done 条目（待拉取）：当前筛选会藏起来就切到「待拉取」。
    if (acc && state.filter && state.filter !== "done") {
      setFilter("done");
    } else {
      loadList();
    }

    if (acc && ids.length) {
      _ensureProcessPolling();
    } else if (acc) {
      _showProcess(_processCounts() + " · 解析完成", "ok");
      _scheduleProcessClear(2000);
    } else if (dup) {
      // 重复：沿用状态机——**不能**走 _failProcess，那会把上一轮还在等待的
      // pending 一起清掉（用户先录入一条、再贴一段重复内容，第一条就永远
      // 停在「解析中」）。这里只把计数并进 PROCESS，让上一轮照常收尾。
      if (PROCESS.pending.size) {
        PROCESS.phase = "pending";
        _showProcess(_pendingText() + `（其中 ${dup} 条内容已存在）`, "pending");
        _ensureProcessPolling();
      } else {
        _showProcess(`提交完成：内容已存在（重复 ${dup}）`, "ok");
        _scheduleProcessClear(3000);
      }
    } else if (rej) {
      _failProcess(`提交完成：${rej} 条没有入库`, 4500);
    } else {
      _showProcess("提交完成：没有新增内容", "ok");
      _scheduleProcessClear(2500);
    }
  } catch (e) {
    _failProcess("提交失败：" + e.message);
  } finally {
    btn.disabled = false;
  }
}

/* 上传不再常驻列文件行；成功/失败只进共享状态区。
 * 多文件仍走一次 multipart 请求，逐文件错误压成状态区的一句摘要。 */
async function uploadFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length || state.uploading) return;

  _startProcess(`上传中…（${files.length} 个文件）`);

  const form = new FormData();
  files.forEach(f => form.append("files", f, f.name));

  state.uploading = true;
  const dz = $("#dropzone");
  if (dz) dz.classList.add("busy");
  try {
    const res = await fetch(API.uploads, { method: "POST", body: form });
    let body = {};
    try { body = await res.json(); } catch (_) {}
    if (!res.ok) {
      throw new Error((body && body.detail) || `${res.status} ${res.statusText}`);
    }

    const accRows = body.accepted || [];
    const acc = accRows.length;
    const dup = (body.duplicated || []).length;
    const rejected = body.rejected || [];
    const rej = rejected.length;
    const acceptedIds = accRows.map(x => x && x.id).filter(Boolean);
    _addProcessIds(acceptedIds, "upload", acc, rej, dup);

    // 上传件现在就是普通 done 条目；当前筛选若会藏起来就切到「待拉取」。
    if (acc && state.filter && state.filter !== "done") {
      setFilter("done");
    } else {
      loadList();
    }

    if (acc && acceptedIds.length) {
      _ensureProcessPolling();
    } else if (acc) {
      _showProcess(_processCounts() + " · 解析完成", "ok");
      _scheduleProcessClear(2000);
    } else if (rej) {
      const reason = uploadReason((rejected[0] || {}).reason);
      _failProcess(`上传完成：${rej} 个文件失败（${reason}）`, 4500);
    } else {
      _showProcess(`上传完成：重复 ${dup}`, "ok");
      _scheduleProcessClear(2500);
    }
  } catch (e) {
    _failProcess("上传失败：" + e.message);
  } finally {
    state.uploading = false;
    if (dz) dz.classList.remove("busy");
  }
}

/* ---------- 列表 §7.2 ----------
 *
 * BUG-5：以前这个函数开头是 `if (state.loading) return;`（防重入）。
 * 可调用方是「先改状态、再调加载」：筛选 tab 的点击处理会同步改掉
 * state.filter / state.offset 和 tab 高亮，然后才调 loadList()。
 * 上一次加载没结束时点 tab，这次切换就被静默丢弃 —— 状态切了、
 * 高亮变了，请求却没发出去，列表仍是旧筛选的数据，
 * 用户看到的是「点了筛选，但列表没变」。
 *
 * 现在改成「只认最后一次」：每次都真发请求，用 loadSeq 记序号，
 * 回来时若已有更新的请求发出（mySeq !== loadSeq）就整个丢弃：
 * 不渲染、不报错、也不动加载提示。并发由序号收敛，
 * 既不会丢掉用户刚点的筛选，也不会让「后发先至」的旧响应盖掉新数据。
 */
let loadSeq = 0;

async function loadList() {
  const mySeq = ++loadSeq;   // 本次请求的序号：只有它仍是最新才落地
  state.loading = true;
  const loading = $("#list-loading");
  const empty = $("#list-empty");
  loading.hidden = false;
  empty.hidden = true;
  try {
    const params = new URLSearchParams({ limit: PAGE_SIZE, offset: state.offset });
    if (state.filter) params.set("state", state.filter);
    const r = await api(`${API.items}?${params}`);
    // BUG-5：期间若又发了新的请求（切筛选 / 翻页 / 定时刷新），这次结果
    // 已经过期，整个丢掉。必须在写 state.items 之前判断：一旦把旧筛选的
    // 数据写进 state，之后任何一次重绘都会把它显示出来。
    if (mySeq !== loadSeq) return;
    state.items = r.items || [];
    state.total = r.total || 0;
    // 批量模式下：只保留仍在当前页的勾选（翻页/筛选后旧选择清掉）
    if (state.batchMode) {
      const visible = new Set(state.items.map(x => x.id));
      state.selected = new Set([...state.selected].filter(id => visible.has(id)));
    }
    renderList();
    renderPager();
    updateBatchBar();
    // 深链：#id=<itemId> 自动打开该条（便于分享/刷新后恢复阅读）
    if (!state.deepLinked) {
      const m = location.hash.match(/^#id=(.+)$/);
      if (m) {
        state.deepLinked = true;
        const id = decodeURIComponent(m[1]);
        const el = $(`.item[data-id="${CSS.escape(id)}"]`);
        if (el) openItem(id, el);
      }
    }
  } catch (e) {
    // 过期请求的失败同样要丢：否则一次旧的、已作废的请求出错，
    // 会把最新一次已经渲染好的列表清空并显示「加载失败」。
    if (mySeq !== loadSeq) return;
    // 清列表同样是整体重绘，会同步派发 title-input 的 blur（BUG-4 同源），
    // 所以这里也要立 redrawing 旗子，否则加载失败会把没写完的草稿当成提交。
    state.redrawing = true;
    try {
      $("#list").innerHTML = "";
    } finally {
      state.redrawing = false;
    }
    empty.hidden = false;
    $(".empty-title", empty).textContent = "加载失败";
    $(".empty-sub", empty).textContent = e.message;
  } finally {
    // 只有「最新那一次」才有资格收尾：过期请求提前返回时，最新请求还在
    // 飞，这里要是把加载提示关掉，用户就看不到进度了。
    if (mySeq === loadSeq) {
      loading.hidden = true;
      state.loading = false;
    }
  }
}

function renderList() {
  // 重绘期间置位，用来屏蔽 title-input 的 blur（详见 startTitleEdit 里的注释）。
  // Chromium 在 innerHTML 覆盖掉带焦点的元素时会**同步**派发 blur，
  // 所以必须先立旗子、再动 DOM，否则 finish() 会在同一拍里把编辑状态清空。
  state.redrawing = true;
  try {
    renderListInner();
  } finally {
    state.redrawing = false;
  }
}

function renderListInner() {
  const ul = $("#list");
  const empty = $("#list-empty");
  if (!state.items.length) {
    ul.innerHTML = "";
    empty.hidden = false;
    // 恢复默认空状态文案
    if (state.filter) {
      $(".empty-title", empty).textContent = "这个分类下没有条目";
      $(".empty-sub", empty).textContent = "切换到「全部」看看";
    } else {
      $(".empty-title", empty).textContent = "这里还什么都没有";
      $(".empty-sub", empty).textContent = "粘贴一个链接，或上传 Markdown 文档";
    }
    return;
  }
  empty.hidden = true;
  ul.innerHTML = state.items.map(renderItem).join("");
  $$(".item", ul).forEach(el => {
    const id = el.dataset.id;
    el.addEventListener("click", e => {
      if (state.batchMode) {
        // 批量模式：点整行 = 切换勾选（外链不跳转，避免误开新标签）
        if (e.target.closest(".item-link")) e.preventDefault();
        toggleSelect(id);
        return;
      }
      if (e.target.closest(".edit-btn")) return;
      if (e.target.closest(".title-edit")) return;   // 标题铅笔：进入编辑
      if (e.target.closest(".title-input")) return;  // 编辑框内的点击不触发打开
      if (e.target.closest(".item-link")) return;   // 标题外链：交给浏览器打开原网页
      const act = e.target.closest(".act-btn");
      if (act) return;                       // 动作按钮自己处理
      openItem(id, el);
    });
    const titleEdit = $(".title-edit", el);
    if (titleEdit) titleEdit.addEventListener("click", e => {
      e.stopPropagation();
      startTitleEdit(id, el);
    });
    const editBtn = $(".edit-btn", el);
    if (editBtn) editBtn.addEventListener("click", e => {
      e.stopPropagation();
      openTagModal(id);
    });
    $$(".act-btn", el).forEach(actBtn => {
      actBtn.addEventListener("click", e => {
        e.stopPropagation();
        if (actBtn.dataset.act === "retry") retryItem(id, el);
        else deleteItem(id, el);
      });
    });
    const zipToggle = $(".zip-toggle", el);
    if (zipToggle) zipToggle.addEventListener("click", e => {
      e.stopPropagation();
      toggleArchive(id);
    });
  });
  if (state.activeId) {
    const cur = $(`.item[data-id="${CSS.escape(state.activeId)}"]`, ul);
    if (cur) { cur.classList.add("active"); state.activeEl = cur; }
  }

  // 重绘后恢复正在进行的标题内联编辑（BUG-4）
  //
  // 背景：列表是 innerHTML 整体重绘的。10 秒一次的自动刷新会在用户打字时
  // 把 <input class="title-input"> 从 DOM 里抹掉，用户输入的内容**静默丢失**，
  // 连字符和中文输入法组合还会被打断。
  //
  // 修法：把「正在编辑哪一条 + 编辑框里现在是什么」记在 state 里，
  // 重绘完再把编辑框装回去，并把内容还原成 editingVal。
  if (state.editingId) {
    const row = $(`.item[data-id="${CSS.escape(state.editingId)}"]`, ul);
    if (row) {
      startTitleEdit(state.editingId, row, state.editingVal);
    } else {
      // 这一条已经不在列表里了（删掉了 / 翻页了）→ 放弃编辑
      state.editingId = null;
      state.editingVal = "";
    }
  }
}

function renderItem(it) {
  const isPulled = it.state === "pulled";
  const isFailed = it.state === "failed";
  const isUpload = isUploadItem(it);
  const isText = isTextItem(it);
  const isZip = isUpload && String(it.format || "").toLowerCase() === "zip";
  const fmt = fmtLabel(it.format);
  const expanded = state.expandedArchives.has(it.id);
  const cls = ["item"];
  if (isPulled) cls.push("pulled");
  if (isFailed) cls.push("failed");
  if (isUpload) cls.push("upload-item");
  if (isZip) cls.push("zip-item");
  if (it.id === state.activeId) cls.push("active");
  if (state.batchMode && state.selected.has(it.id)) cls.push("selected");

  const badge = isPulled ? '<span class="badge pulled">已拉取</span>'
              : isFailed  ? '<span class="badge failed">失败</span>'
              : '<span class="badge done">待拉取</span>';

  const tags = (it.tags || []).map(t =>
    `<span class="chip ${tagClass(t)}">${esc(t)}</span>`).join("");
  // 失败条目：不能改标签（没有正文可打标），给【重试】【删除】
  const editChip = isFailed ? "" :
    `<span class="chip edit-btn" title="编辑标签"><svg><use href="#i-edit"/></svg></span>`;
  // 正常条目：给【删除】（失败条目已在 failActions 里带删除，避免重复）
  const deleteChip = isFailed ? "" :
    `<span class="chip act-btn danger" data-act="delete" title="移入回收站（30 天后自动清理）"><svg><use href="#i-trash"/></svg></span>`;
  const failActions = isFailed ?
    `<span class="fail-actions">
       <span class="chip act-btn" data-act="retry" title="重新抓取（移回队列）"><svg><use href="#i-refresh"/></svg>重试</span>
       <span class="chip act-btn danger" data-act="delete" title="移入回收站（30 天后自动清理）"><svg><use href="#i-trash"/></svg>删除</span>
     </span>` : "";

  const titleText = isFailed
    ? `<svg width="13" height="13" style="vertical-align:-2px;color:var(--danger)"><use href="#i-alert"/></svg> ${esc(truncate(it.title || "抓取失败", 48))}`
    : esc(truncate(it.title || "(无标题)", 48));
  // 标题做成外链：点标题 → 新标签页打开原网页（§9.2）；点卡片其他区域 → 右侧读正文。
  // 上传文档没有「原网页」，标题就是纯文本（原文外链在阅读区也隐藏）。
  const title = (it.source && !isUpload)
    ? `<a class="item-link" href="${esc(it.source)}" target="_blank" rel="noopener noreferrer" title="${esc(it.source)}">${titleText}<svg class="ext" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><use href="#i-external"/></svg></a>`
    : titleText;

  const words = it.words ? `${it.words} 字` : "";
  // 上传文档来源行显示文件名 + 格式徽标；URL 条目保持「域名 · 时间」。
  const sourceLine = isText
    // 文本条目：徽标用中性色区分于 md/zip，来源写"纯文本录入"
    ? `<span class="item-domain" title="${esc(it.filename || "纯文本")}">
         <span class="fmt-badge txt">文本</span>纯文本录入
         <span class="dot"></span>${fmtTime(it.created)}
       </span>`
    : isUpload
    ? `<span class="item-domain" title="${esc(it.filename || "原文件")}">
         <span class="fmt-badge">${esc(fmt)}</span>${esc(truncate(it.filename || "原文件", 34))}
         ${isZip ? `<span class="archive-count">${it.entries || 0} 个文件</span>` : ""}
         <span class="dot"></span>${fmtTime(it.created)}
       </span>`
    : `<span class="item-domain">${esc(it.domain || "未知来源")}<span class="dot"></span>${fmtTime(it.created)}</span>`;

  const zipToggle = (isZip && !state.batchMode)
    ? `<button class="zip-toggle${expanded ? " open" : ""}" type="button"
         title="${expanded ? "收起压缩包" : "展开压缩包"}"
         aria-expanded="${expanded ? "true" : "false"}">
         <svg><use href="#i-chevron-r"/></svg>
       </button>`
    : "";

  // 改标题的铅笔：失败条目不给。后端 PATCH /title 对 failed 一律 400
  // （routes.py「失败条目标题是固定的」——失败记录里没有正文，标题是错误摘要，
  //  改了也会在下次重试时被覆盖）。上面已经不给失败条目画「编辑标签」，
  // 这里同理，否则点了只弹"改标题失败"。
  const titleEditBtn = isFailed ? "" :
    `<button class="title-edit" title="改标题"><svg><use href="#i-edit"/></svg></button>`;

  return `
    <li class="${cls.join(" ")}" data-id="${esc(it.id)}">
      ${state.batchMode ? `<span class="item-check"><input type="checkbox" ${state.selected.has(it.id) ? "checked" : ""} aria-label="选择这条"></span>` : ""}
      ${zipToggle}
      ${isUpload
        ? `<div class="site-avatar file${isZip ? " zip" : ""}${isText ? " txt" : ""}" style="--h:${hueOf(it.filename || it.title)}" title="${esc(isText ? "纯文本" : fmt + " 文件")}">${isZip ? '<svg class="zip-avatar"><use href="#i-archive"/></svg>' : (isText ? "TXT" : esc(fmt))}</div>`
        : `<div class="site-avatar" style="--h:${hueOf(it.domain)}">${esc(initialOf(it.domain))}</div>`}
      <div class="item-body">
        <div class="item-title-row">
          <div class="item-title">${title}</div>
          ${titleEditBtn}
        </div>
        <div class="item-line">
          ${sourceLine}
          ${badge}
        </div>
        <div class="item-tags">
          ${tags}
          ${editChip}
          ${deleteChip}
          ${failActions}
          ${words ? `<span class="item-words">${words}</span>` : ""}
        </div>
      </div>
    </li>
    ${isZip && expanded ? renderArchiveChildren(it) : ""}`;
}

function renderArchiveChildren(it) {
  const data = state.archiveEntries[it.id];
  if (!data) {
    return `<li class="archive-children"><div class="archive-loading">加载中…</div></li>`;
  }
  const rows = (data.items || []).map(item => {
    const key = `${it.id}:${item.index}`;
    const active = state.activeEntryKey === key ? " active" : "";
    const noPrev = item.is_md ? "" : " no-preview";
    const size = fmtSize(item.size);
    return `<div class="archive-child${active}${noPrev}"
              data-archive-id="${esc(it.id)}" data-entry-index="${item.index}"
              title="${esc(item.name)}">
      <svg class="ac-ico"><use href="#${item.is_md ? "i-file" : "i-archive"}"/></svg>
      <span class="ac-name">${esc(item.name)}</span>
      <span class="ac-size">${esc(size)}</span>
    </div>`;
  }).join("");
  return `<li class="archive-children">${rows || '<div class="archive-loading">（空）</div>'}</li>`;
}

function renderPager() {
  const limit = PAGE_SIZE;
  const total = state.total;
  const curPage = Math.floor(state.offset / limit) + 1;
  const totalPages = Math.max(1, Math.ceil(total / limit));
  $("#pager-info").textContent = `第 ${curPage}/${totalPages} 页 · 共 ${total}`;
  const cnt = $("#list-count");
  if (cnt) cnt.textContent = total;
  $("#prev-btn").disabled = state.offset <= 0;
  $("#next-btn").disabled = state.offset + limit >= total;
}

/* ---------- 压缩包树 ---------- */
async function loadArchiveEntries(id) {
  if (state.archiveEntries[id]) return state.archiveEntries[id];
  const r = await api(`${API.items}/${encodeURIComponent(id)}/entries`);
  state.archiveEntries[id] = r;
  return r;
}

async function toggleArchive(id) {
  if (state.expandedArchives.has(id)) {
    state.expandedArchives.delete(id);
    renderList();
    return;
  }
  state.expandedArchives.add(id);
  renderList();
  try {
    await loadArchiveEntries(id);
  } catch (e) {
    state.expandedArchives.delete(id);
    toast("压缩包内容加载失败：" + e.message);
  }
  renderList();
}

function _markArchiveActive(id, entryKey) {
  state.activeId = id;
  state.activeEntryKey = entryKey;
  $$("#list .item").forEach(el => {
    const on = el.dataset.id === id;
    el.classList.toggle("active", on);
    if (on) state.activeEl = el;
  });
  $$("#list .archive-child").forEach(el => {
    const key = `${el.dataset.archiveId}:${el.dataset.entryIndex}`;
    el.classList.toggle("active", key === entryKey);
  });
}

async function openArchiveEntry(id, entry, index) {
  // 首次点击时不依赖父行是否选中，也不依赖 list 重绘是否刚好完成：
  // 缓存缺失就先把 manifest 拉完，再按 index 找到条目进入预览。
  let data = state.archiveEntries[id];
  if (!data) {
    try {
      data = await loadArchiveEntries(id);
    } catch (e) {
      toast("压缩包内容加载失败：" + e.message);
      return;
    }
  }
  const archiveMeta = data.archive || {};
  const zipName = archiveMeta.filename || "";
  const wanted = (entry && entry.index !== undefined) ? entry.index : index;
  entry = (data.items || []).find(x => x.index === wanted) || entry;
  if (!entry) {
    toast("压缩包条目不存在");
    return;
  }

  _markArchiveActive(id, `${id}:${entry.index}`);
  // 直接点树内条目时也必须自己把阅读区显示出来；不能依赖之前点过父行。
  $("#viewer-empty").hidden = true;
  $("#viewer").hidden = false;
  const viewerPane = $(".viewer");
  if (viewerPane) viewerPane.scrollTop = 0;

  if (!entry.is_md) {
    renderArchiveUnsupported(id, entry, zipName, archiveMeta);
    return;
  }
  const fileUrl = `${API.items}/${encodeURIComponent(id)}/file?entry=${entry.index}`;
  try {
    const md = await api(fileUrl, { headers: { "Accept": "text/markdown" } });
    renderMarkdown(id, md, {
      entry,
      zipId: id,
      zipName,
      title: entry.name.split("/").pop() || entry.name,
      filename: entry.name,
      size: entry.size,
      breadcrumb: [zipName, entry.name],
    });
  } catch (e) {
    $("#view-content").innerHTML =
      `<p style="color:var(--danger)">条目加载失败：${esc(e.message)}</p>`;
  }
}

function bindArchiveDelegation() {
  const list = $("#list");
  if (!list || list.dataset.archiveBound === "1") return;
  list.dataset.archiveBound = "1";
  // 事件委托：列表因轮询/筛选重绘时，子条目点击不会丢。
  list.addEventListener("click", e => {
    const child = e.target.closest(".archive-child");
    if (!child || !list.contains(child)) return;
    e.preventDefault();
    e.stopPropagation();
    if (state.batchMode) return;
    const id = child.dataset.archiveId;
    const index = parseInt(child.dataset.entryIndex, 10);
    const data = state.archiveEntries[id];
    const entry = data && (data.items || []).find(x => x.index === index);
    openArchiveEntry(id, entry, index);
  });
}

function renderArchiveUnsupported(id, entry, zipName, archiveMeta) {
  const name = entry.name.split("/").pop() || entry.name;
  const fileUrl = `${API.items}/${encodeURIComponent(id)}/file?entry=${entry.index}`;
  const zipUrl = `${API.items}/${encodeURIComponent(id)}/file?dl=1`;
  $("#viewer-empty").hidden = true;
  $("#viewer").hidden = false;
  $("#view-src-text").textContent = `${zipName} / ${entry.name}`;
  const av = $("#view-avatar");
  if (av) {
    av.textContent = fmtLabel((entry.name.split(".").pop() || "?"));
    av.style.setProperty("--h", hueOf(entry.name));
    av.classList.add("file");
  }
  $("#view-title").textContent = name;
  $("#view-meta").innerHTML =
    `<span class="fmt-badge">${esc(fmtLabel(entry.name.split(".").pop()))}</span>
     <span class="meta-words">${esc(fmtSize(entry.size))}</span>`;
  setBreadcrumb([zipName, entry.name]);
  const dl = $("#view-dl");
  dl.href = `${fileUrl}&dl=1`;
  dl.setAttribute("download", name);
  dl.title = "下载此文件";
  dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载此文件';
  const dl2 = $("#view-dl2");
  // 页尾不再重复“下载此文件”，只保留整包下载。
  if (dl2) dl2.hidden = true;
  $("#view-zip").hidden = true;
  const zip2 = $("#view-zip2");
  if (zip2) {
    zip2.href = zipUrl;
    zip2.hidden = false;
  }
  $("#view-open").hidden = true;
  const open2 = $("#view-open2");
  if (open2) open2.hidden = true;
  const modeBox = $("#viewmode");
  if (modeBox) modeBox.hidden = true;
  const copyBtn = $("#view-copy");
  if (copyBtn) copyBtn.hidden = true;
  const copyBtn2 = $("#view-copy2");
  if (copyBtn2) copyBtn2.hidden = true;
  const c = $("#view-content");
  c.className = "view-content";
  c.innerHTML = `<div class="archive-unsupported">
      <svg class="au-ico"><use href="#i-file"/></svg>
      <h3>该格式不支持预览，可下载</h3>
      <p>压缩包内文件：${esc(entry.name)}</p>
      <p>请使用顶部「下载此文件」，或页尾「下载整个压缩包」。</p>
    </div>`;
  const inner = $(".viewer-inner");
  if (inner) inner.classList.remove("has-toc");
  const tocList = $("#toc-list");
  if (tocList) tocList.innerHTML = "";
  // 二进制预览没有正文/源码，必须把"纯文本条目"标记一起清掉：
  // 否则用户先看文本条目、再看 PDF/图片，再点「阅读」会把 iframe 换成空的 pre。
  state.isPlainText = false;
  state.currentBody = "";
  state.currentMd = "";
  state.viewMode = "read";
  updateProgress();
}

function setBreadcrumb(parts) {
  const el = $("#view-breadcrumb");
  if (!el) return;
  const clean = (parts || []).filter(Boolean);
  if (!clean.length) { el.hidden = true; el.innerHTML = ""; return; }
  el.hidden = false;
  el.innerHTML = clean.map((p, i) => {
    const cls = i === clean.length - 1 ? "crumb crumb-current" : "crumb";
    return `${i ? '<span class="crumb-sep">/</span>' : ""}<span class="${cls}" title="${esc(p)}">${esc(p)}</span>`;
  }).join("");
}

/* ---------- 正文 §7.3 + §9.4 ---------- */
// 阅读区请求序号：与 loadList 的 loadSeq 同思路——用户快速连点 A、B 时，
// 只允许"最后一次点击"的响应落地，避免后到的旧正文盖掉新条目。
let viewSeq = 0;

async function openItem(id, el) {
  const mySeq = ++viewSeq;
  if (state.activeEl) state.activeEl.classList.remove("active");
  if (el) el.classList.add("active");
  state.activeId = id;
  state.activeEl = el;
  state.activeEntryKey = null;
  setBreadcrumb([]);

  $("#viewer-empty").hidden = true;
  $("#viewer").hidden = false;
  $("#view-content").innerHTML = '<div class="list-loading" style="padding:40px"><div class="spinner"></div>加载中…</div>';
  // 滚到顶
  $(".viewer").scrollTop = 0;

  const it = state.items.find(x => x.id === id);
  // 二进制预览分支：format != md 的上传文档直接用 /file 塞进 iframe。
  // 现在后端只收 md，但 PDF/图片以后放开扩展名即可走这里，前端不用改。
  // ⚠️ 纯文本录入（format=txt）**必须排除**：它要走下面的 marked 预览，
  //    不能掉进 iframe（/file 对 txt 强制 attachment，iframe 里会白屏）。
  const itemFmt = String((it && it.format) || "md").toLowerCase();
  if (isUploadItem(it) && itemFmt !== "md" && itemFmt !== "zip"
      && !isTextItem(it)) {
    renderFilePreview(id, it);
    return;
  }

  try {
    const md = await api(`${API.items}/${encodeURIComponent(id)}`, {
      headers: { "Accept": "text/markdown" },
    });
    if (mySeq !== viewSeq) return;   // 已经点了别的条目，这次结果作废
    const plainText = !!it && isTextItem(it);
    if (plainText) {
      // 纯文本录入：整段正文当字面量显示，连内联 HTML 也不解析。
      // why：正文是用户原样粘贴的，里面完全可能带 <b>/<img onerror>/<script>；
      // 走 marked 的话这些"长得像标签"的内容会被当内联 HTML 解析（DOMPurify
      // 还会放行 <b>/<img> 这类白名单标签，img 会真的发请求）。
      // 文本条目的语义就是"纯文本"，这里给它一条和 md 不同的硬保证：
      // 正文只渲染字面量，一个元素标签都不生成。
      renderPlainText(id, md, it);
    } else if (it && String(it.format || "").toLowerCase() === "zip") {
      renderMarkdown(id, md, {
        zip: it,
        breadcrumb: [it.filename || it.title, `${it.entries || 0} 个文件`],
      });
    } else {
      renderMarkdown(id, md);
    }
  } catch (e) {
    if (mySeq !== viewSeq) return;
    $("#view-content").innerHTML =
      `<p style="color:var(--danger)">正文加载失败：${esc(e.message)}</p>`;
  }
}

/* 纯文本条目的渲染：正文只以 textContent 形式进 DOM（不经过 marked）。
 * 阅读区 = 保留换行的等宽段落；源码 = 原始正文（无行号前缀），
 * 所以「源码 / 阅读」切换与复制源码对文本条目同样可用。 */
function renderPlainText(id, mdText, it) {
  const { fm, body } = splitFrontmatter(mdText);
  const title = fm.title || (it && it.title) || "(无标题)";
  const created = fmtTimeFull(fm.created);
  const words = fm.words ? `${fm.words} 字` : "";
  const rtime = fm.words ? ` · 约 ${Math.max(1, Math.round(fm.words / 300))} 分钟` : "";
  const filename = fm.filename || `${id}.txt`;
  const size = fmtSize(fm.size);

  $("#view-src-text").textContent = `TXT · ${filename} · ${created}`;
  const av = $("#view-avatar");
  if (av) {
    av.textContent = "TXT";
    av.style.setProperty("--h", hueOf(filename || title));
    av.classList.add("file", "txt");
  }
  $("#view-title").textContent = title;
  setBreadcrumb([]);
  $("#view-meta").innerHTML =
    `<span class="fmt-badge txt">文本</span>`
    + ` <span class="meta-words">${esc(words)}${size ? " · " + esc(size) : ""}${esc(rtime)}</span>`
    + ` <span style="color:var(--text-tertiary)">· 纯文本录入</span>`;

  const dl = $("#view-dl");
  const dl2 = $("#view-dl2");
  const fileUrl = `${API.items}/${encodeURIComponent(id)}/file`;
  const txtName = filename;
  dl.href = `${fileUrl}?dl=1`;
  dl.setAttribute("download", txtName);
  dl.title = "下载纯文本";
  dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载';
  if (dl2) {
    dl2.hidden = false;
    dl2.href = `${API.items}/${encodeURIComponent(id)}?dl=1`;
    dl2.setAttribute("download", `${id}.md`);
    dl2.innerHTML = '<svg><use href="#i-dl"/></svg>下载 md';
  }
  $("#view-zip").hidden = true;
  const zip2 = $("#view-zip2");
  if (zip2) zip2.hidden = true;
  $("#view-open").hidden = true;
  const open2 = $("#view-open2");
  if (open2) open2.hidden = true;

  const modeBox = $("#viewmode");
  if (modeBox) modeBox.hidden = false;
  const copyBtn = $("#view-copy");
  if (copyBtn) copyBtn.hidden = false;
  const copyBtn2 = $("#view-copy2");
  if (copyBtn2) copyBtn2.hidden = false;

  state.currentBody = body;
  state.currentMd = mdText;
  state.isPlainText = true;
  setViewMode("read");
}

function renderMarkdown(id, mdText, ctx) {
  const { fm, body } = splitFrontmatter(mdText);
  ctx = ctx || {};
  const entry = ctx.entry || null;
  const archiveId = ctx.zipId || (ctx.zip && ctx.zip.id) || null;
  const isArchiveEntry = !!entry;
  const isZip = !!(ctx.zip || archiveId);
  const title = ctx.title || fm.title || "(无标题)";
  const domain = fm.domain || "";
  const created = fmtTimeFull(fm.created);
  const tags = (fm.tags || []).map(t =>
    `<span class="chip ${tagClass(t)}">${esc(t)}</span>`).join("");
  const words = fm.words ? `${fm.words} 字` : "";
  const rtime = fm.words ? ` · 约 ${Math.max(1, Math.round(fm.words / 300))} 分钟` : "";
  const engine = fm.engine || "";
  const isText = isTextFm(fm);
  const isUpload = fm.origin === "upload" || isArchiveEntry || isZip || isText;
  const fmt = isArchiveEntry ? "MD" : fmtLabel(fm.format);
  const filename = ctx.filename || fm.filename || "";
  const size = fmtSize(isArchiveEntry ? ctx.size : fm.size);
  const engineLabel = isText
    ? `<span style="color:var(--text-tertiary)">· 纯文本录入</span>`
    : engine.startsWith("fetch:")
    ? `<span style="color:var(--text-tertiary)">· ${esc(engine.slice(6))} 抓取</span>`
    : engine.startsWith("upload:")
      ? `<span style="color:var(--text-tertiary)">· 本地上传</span>` : "";

  $("#view-src-text").textContent = isArchiveEntry
    ? `${ctx.zipName || ""} / ${filename}`
    : isZip
      ? `${fmt} · ${filename} · ${created}`
      : isUpload
        ? `${fmt} · ${filename || "原文件"} · ${created}`
        : `${domain} · ${created}`;
  const av = $("#view-avatar");
  if (av) {
    av.textContent = isText ? "TXT" : (isUpload ? fmt : initialOf(domain));
    av.style.setProperty("--h",
      hueOf(isUpload ? (filename || title) : domain));
    av.classList.toggle("file", isUpload);
    av.classList.toggle("txt", isText);
  }
  $("#view-title").textContent = title;
  setBreadcrumb(ctx.breadcrumb || (isZip ? [filename, `${fm.entries || 0} 个文件`] : []));
  const fmtChip = isText
    ? '<span class="fmt-badge txt">文本</span>'
    : (isUpload ? `<span class="fmt-badge">${esc(fmt)}</span>` : "");
  const sizeText = isUpload && size ? ` · ${esc(size)}` : "";
  const entryText = isZip && !isArchiveEntry && fm.entries
    ? ` · ${fm.entries} 个文件` : "";
  $("#view-meta").innerHTML =
    `${fmtChip}${tags} <span class="meta-words">${words}${sizeText}${entryText}${rtime}</span> ${engineLabel}`;

  // 下载：压缩包条目/整包优先；普通上传走原文件；URL 条目下载处理稿。
  const dl = $("#view-dl");
  const dl2 = $("#view-dl2");
  const zipUrl = `${API.items}/${encodeURIComponent(id)}/file?dl=1`;
  const zipBtn = $("#view-zip");
  const zipBtn2 = $("#view-zip2");
  if (dl2) dl2.hidden = false;
  if (isArchiveEntry) {
    const fileUrl = `${API.items}/${encodeURIComponent(id)}/file?entry=${entry.index}`;
    const dlName = filename.split("/").pop() || filename || "entry";
    dl.href = `${fileUrl}&dl=1`;
    dl.setAttribute("download", dlName);
    dl.title = "下载此文件";
    dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载此文件';
    // 条目顶部只下载此文件；页尾只保留整包下载，不再重复单文件。
    if (dl2) dl2.hidden = true;
    zipBtn.hidden = true;
    if (zipBtn2) {
      zipBtn2.href = zipUrl;
      zipBtn2.hidden = false;
    }
  } else if (isZip) {
    const dlName = filename || `${id}.zip`;
    dl.href = zipUrl;
    dl.setAttribute("download", dlName);
    dl.title = "下载整个压缩包";
    dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载整个压缩包';
    // 顶层索引只保留顶部这一个“下载整个压缩包”，页尾不再重复。
    if (dl2) dl2.hidden = true;
    zipBtn.hidden = true;
    if (zipBtn2) zipBtn2.hidden = true;
  } else if (isText) {
    // 文本条目：下载原始 .txt（与采集端同构的 uploads/<id>.txt），
    // 同时在页尾保留「下载 md」—— 正文索引/同步脚本要的是 done md。
    const fileUrl = `${API.items}/${encodeURIComponent(id)}/file`;
    const txtName = filename || `${id}.txt`;
    dl.href = `${fileUrl}?dl=1`;
    dl.setAttribute("download", txtName);
    dl.title = "下载纯文本";
    dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载';
    if (dl2) {
      const mdUrl = `${API.items}/${encodeURIComponent(id)}?dl=1`;
      dl2.href = mdUrl;
      dl2.setAttribute("download", `${id}.md`);
      dl2.innerHTML = '<svg><use href="#i-dl"/></svg>下载 md';
    }
    zipBtn.hidden = true;
    if (zipBtn2) zipBtn2.hidden = true;
  } else if (isUpload) {
    const fileUrl = `${API.items}/${encodeURIComponent(id)}/file`;
    const dlName = filename || `${id}.${fm.format || "md"}`;
    dl.href = `${fileUrl}?dl=1`;
    dl.setAttribute("download", dlName);
    dl.title = "下载原文件";
    dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载';
    if (dl2) {
      dl2.href = `${fileUrl}?dl=1`;
      dl2.setAttribute("download", dlName);
      dl2.innerHTML = '<svg><use href="#i-dl"/></svg>下载原文件';
    }
    zipBtn.hidden = true;
    if (zipBtn2) zipBtn2.hidden = true;
  } else {
    const mdUrl = `${API.items}/${encodeURIComponent(id)}?dl=1`;
    dl.href = mdUrl;
    dl.setAttribute("download", `${id}.md`);
    dl.title = "下载 Markdown";
    dl.innerHTML = '<svg><use href="#i-dl"/></svg>下载';
    if (dl2) {
      dl2.href = mdUrl;
      dl2.setAttribute("download", `${id}.md`);
      dl2.innerHTML = '<svg><use href="#i-dl"/></svg>下载 md';
    }
    zipBtn.hidden = true;
    if (zipBtn2) zipBtn2.hidden = true;
  }

  const open = $("#view-open");
  const open2 = $("#view-open2");
  if (fm.source && !isUpload) {
    open.href = fm.source; open.hidden = false;
    if (open2) { open2.href = fm.source; open2.hidden = false; }
  } else {
    open.hidden = true;
    if (open2) open2.hidden = true;
  }

  // md 走 marked，源码模式 / 复制源码都在；二进制预览会自己隐藏这些控件。
  const modeBox = $("#viewmode");
  if (modeBox) modeBox.hidden = false;
  const copyBtn = $("#view-copy");
  if (copyBtn) copyBtn.hidden = false;
  const copyBtn2 = $("#view-copy2");
  if (copyBtn2) copyBtn2.hidden = false;

  // 记住当前正文，供「阅读 / 源码」切换
  state.isPlainText = false;
  state.currentBody = body;
  state.currentMd = mdText;
  setViewMode("read");
}

/* 二进制文件预览（PDF/图片等，format != md）：
 * 用原始文件端点塞 iframe，正文区不再走 marked。 */
function renderFilePreview(id, it) {
  const fmt = fmtLabel(it.format);
  const filename = it.filename || `${id}.${it.format || "bin"}`;
  const created = fmtTimeFull(it.created);
  const size = fmtSize(it.size);
  const fileUrl = `${API.items}/${encodeURIComponent(id)}/file`;

  $("#view-src-text").textContent = `${fmt} · ${filename} · ${created}`;
  const av = $("#view-avatar");
  if (av) {
    av.textContent = fmt;
    av.style.setProperty("--h", hueOf(filename));
    av.classList.add("file");
  }
  $("#view-title").textContent = it.title || filename;
  $("#view-meta").innerHTML =
    `<span class="fmt-badge">${esc(fmt)}</span>
     ${size ? `<span class="meta-words">${esc(size)}</span>` : ""}`;

  const dl = $("#view-dl");
  dl.href = `${fileUrl}?dl=1`;
  dl.setAttribute("download", filename);
  dl.title = "下载原文件";
  const dl2 = $("#view-dl2");
  if (dl2) {
    dl2.href = `${fileUrl}?dl=1`;
    dl2.setAttribute("download", filename);
    dl2.innerHTML = '<svg><use href="#i-dl"/></svg>下载原文件';
  }
  $("#view-open").hidden = true;
  const open2 = $("#view-open2");
  if (open2) open2.hidden = true;
  setBreadcrumb([]);
  $("#view-zip").hidden = true;
  const zip2 = $("#view-zip2");
  if (zip2) zip2.hidden = true;

  // 二进制没有「源码」可读，也没有 Markdown 可复制。
  const modeBox = $("#viewmode");
  if (modeBox) modeBox.hidden = true;
  const copyBtn = $("#view-copy");
  if (copyBtn) copyBtn.hidden = true;
  const copyBtn2 = $("#view-copy2");
  if (copyBtn2) copyBtn2.hidden = true;

  const c = $("#view-content");
  c.className = "view-content file-preview-wrap";
  c.innerHTML = `<div class="file-preview">
      <iframe src="${esc(fileUrl)}" title="${esc(filename)}"></iframe>
    </div>
    <p class="file-preview-note">浏览器不支持内嵌预览时，请
      <a href="${esc(fileUrl)}?dl=1" download="${esc(filename)}">下载原文件</a>。</p>`;
  const inner = $(".viewer-inner");
  if (inner) inner.classList.remove("has-toc");
  const tocList = $("#toc-list");
  if (tocList) tocList.innerHTML = "";

  // 同 renderArchiveUnsupported：清掉纯文本标记，避免切「阅读」时把 iframe 换成空 pre
  state.isPlainText = false;
  state.currentBody = "";
  state.currentMd = "";
  state.viewMode = "read";
  updateProgress();
}

/* 阅读模式 / 源码模式切换（§9.4） */
function setViewMode(mode) {
  state.viewMode = mode;
  $$("#viewmode .seg").forEach(b => b.classList.toggle("active", b.dataset.mode === mode));
  const c = $("#view-content");
  if (!c) return;
  const inner = $(".viewer-inner");
  if (mode === "source") {
    c.className = "view-content md-source-wrap";
    // 文本条目的源码也是"纯文本"，用纸张底色（.txt-src），不要深色代码块
    c.innerHTML = `<pre class="md-source${state.isPlainText ? " txt-src" : ""}"><code>${esc(state.currentBody || "")}</code></pre>`;
    if (inner) inner.classList.remove("has-toc");   // 源码模式无目录
  } else if (state.isPlainText) {
    // 纯文本条目：整段正文以 textContent 进 DOM —— 不经过 marked，
    // 连内联 HTML（<b>/<img onerror>…）都只显示成字面量。
    c.className = "view-content plain-text";
    const pre = document.createElement("pre");
    pre.className = "plain-body";
    pre.textContent = state.currentBody || "";
    c.innerHTML = "";
    c.appendChild(pre);
    if (inner) inner.classList.remove("has-toc");
  } else {
    c.className = "view-content prose";
    let html;
    try {
      html = DOMPurify.sanitize(marked.parse(state.currentBody || ""), {
        // 上传的 md 不能带进 <style>/<form>/iframe 等能覆盖阅读区 UI 或
        // 绕过同源策略的标签；style 属性同样禁掉。
        FORBID_TAGS: ["style", "form", "iframe", "object", "embed"],
        FORBID_ATTR: ["style"],
      });
    } catch (e) {
      html = `<p style="color:var(--danger)">渲染失败：${esc(e.message)}</p>`;
    }
    c.innerHTML = html;
    // AI 对话角色标题特殊处理（适配器产出 ## 我 / ## AI，§6.6.5）
    decorateRoles(c);
    buildToc();
  }
  updateProgress();
}

/* 从正文标题生成目录（TOC）。< 2 个标题不显示。 */
function buildToc() {
  const nav = $("#toc"), list = $("#toc-list"), content = $("#view-content"), inner = $(".viewer-inner");
  if (!nav || !list || !content || !inner) return;
  list.innerHTML = "";
  const heads = [...content.querySelectorAll("h1,h2,h3")]
    .filter(h => !h.classList.contains("role"));   // 排除 AI 对话的 我/AI 角色标题
  if (heads.length < 2) { inner.classList.remove("has-toc"); return; }
  inner.classList.add("has-toc");
  placeTocToggle();   // 同步定位（强制布局，确保拖拽条已有宽度）

  const minLvl = Math.min(...heads.map(h => +h.tagName[1]));
  const used = new Set();
  heads.forEach((h, i) => {
    const text = (h.textContent || "").trim();
    let slug = text.replace(/\s+/g, "-").replace(/[^\w\u4e00-\u9fff-]/g, "").slice(0, 48) || ("h" + i);
    let id = "toc-" + slug, n = 1;
    while (used.has(id)) id = "toc-" + slug + "-" + (n++);
    used.add(id);
    h.id = id;

    const li = document.createElement("li");
    const a = document.createElement("a");
    a.textContent = text;
    a.href = "#" + id;
    a.dataset.target = id;
    a.style.paddingLeft = (10 + (+h.tagName[1] - minLvl) * 13) + "px";
    a.addEventListener("click", ev => { ev.preventDefault(); scrollToHeading(h); });
    li.appendChild(a);
    list.appendChild(li);
  });
  applyTocHidden();
}

/* 跳到标题（滚 .viewer，留出吸顶头部高度）+ 短暂高亮目标 */
function scrollToHeading(h) {
  const v = $(".viewer");
  if (!v) return;
  const top = h.getBoundingClientRect().top - v.getBoundingClientRect().top + v.scrollTop - 72;
  v.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
  // 重播高亮动画（先移除再加，强制回流）
  h.classList.remove("toc-flash");
  void h.offsetWidth;
  h.classList.add("toc-flash");
  clearTimeout(h._flashT);
  h._flashT = setTimeout(() => h.classList.remove("toc-flash"), 1500);
}

/* 应用目录显隐偏好 */
function applyTocHidden() {
  const hidden = localStorage.getItem("idea:toc-hidden") === "1";
  document.body.classList.toggle("toc-hidden", hidden);
}

/* 目录 / 正文 之间的拖拽条：调整目录宽度（150~420px，双击复位 212）
   做法同 Split.js：pointer 事件 + rAF 节流；拖动期间给 <html> 加 .resizing
   关闭过渡，否则每帧都从旧宽过渡到新宽，跟不上鼠标（橡皮筋）。 */
function bindTocResizer() {
  const rs = $("#toc-resizer");
  const root = document.documentElement;
  if (!rs) return;

  try {
    const saved = localStorage.getItem("idea:toc-w");
    const n = saved ? parseInt(saved, 10) : NaN;
    if (Number.isFinite(n) && n >= 150 && n <= 420) {
      root.style.setProperty("--toc-w", n + "px");
    } else {
      root.style.setProperty("--toc-w", "212px");
    }
  } catch (_) {
    root.style.setProperty("--toc-w", "212px");
  }

  const clamp = (w) => {
    const min = 150;
    const max = Math.max(min, Math.min(420, Math.floor(window.innerWidth * 0.28)));
    return Math.max(min, Math.min(max, w));
  };
  let left = 0, raf = 0, pending = null, pid = null;

  const apply = (w) => {
    root.style.setProperty("--toc-w", clamp(w) + "px");
  };
  const flush = () => {
    raf = 0;
    if (pending == null) return;
    apply(pending);
    try { localStorage.setItem("idea:toc-w", clamp(pending) + "px"); } catch (_) {}
    pending = null;
    placeTocToggle();
  };

  rs.addEventListener("pointerdown", (e) => {
    if (e.target.closest("#toc-toggle")) return;   // 点中间按钮不启动拖拽
    e.preventDefault();
    const toc = $("#toc");
    left = toc ? toc.getBoundingClientRect().left : 0;
    rs.classList.add("dragging");
    root.classList.add("resizing");
    try { rs.setPointerCapture(e.pointerId); } catch (_) {}
    pid = e.pointerId;
  });
  rs.addEventListener("pointermove", (e) => {
    if (!rs.classList.contains("dragging")) return;
    pending = e.clientX - left;
    if (!raf) raf = requestAnimationFrame(flush);
  });
  const end = () => {
    if (!rs.classList.contains("dragging")) return;
    rs.classList.remove("dragging");
    root.classList.remove("resizing");
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    if (pending != null) { apply(pending); pending = null; }
    // 释放指针捕获，否则后续点击会被拖拽条吃掉（箭头点不动）
    if (pid != null) { try { rs.releasePointerCapture(pid); } catch (_) {} pid = null; }
  };
  rs.addEventListener("pointerup", end);
  rs.addEventListener("pointercancel", end);
  rs.addEventListener("lostpointercapture", end);
  rs.addEventListener("dblclick", (e) => {
    if (e.target.closest("#toc-toggle")) return;
    apply(212);
    try { localStorage.setItem("idea:toc-w", "212px"); } catch (_) {}
  });

  // 悬浮拖拽条 → 显示中间开关；离开用 140ms 延迟隐藏，
  // 这样鼠标从拖拽条移到箭头（箭头是 body 直属，不在条内）时不会瞬间消失。
  const tg = $("#toc-toggle");
  if (tg) {
    let hideTimer = 0;
    const showBtn = () => { clearTimeout(hideTimer); placeTocToggle(); tg.classList.add("show"); };
    const hideBtn = () => {
      clearTimeout(hideTimer);
      hideTimer = setTimeout(() => {
        if (!document.body.classList.contains("toc-hidden") && !rs.classList.contains("dragging")) {
          tg.classList.remove("show");
        }
      }, 140);
    };
    rs.addEventListener("pointerenter", showBtn);
    rs.addEventListener("pointerleave", hideBtn);
    tg.addEventListener("pointerenter", showBtn);
    tg.addEventListener("pointerleave", hideBtn);

    // 目录宽度在过渡 → 每帧重算 left，箭头始终贴合拖拽条
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(() => placeTocToggle());
      ro.observe(rs);
      const tocEl = $("#toc");
      if (tocEl) ro.observe(tocEl);
    }
    // 过渡结束再校正一次（保险）
    const tocEl2 = $("#toc");
    if (tocEl2) tocEl2.addEventListener("transitionend", placeTocToggle);
  }
}

/* 目录当前是否收起（按钮箭头方向由 CSS 控制） */
function applyTocToggleIcon() {
  // 纯 CSS：body.toc-hidden 时旋转箭头，无需 JS
}

/* 让开关对准拖拽条：水平取拖拽条中线（视口坐标，因为开关是 body 直属 fixed）。
   ⚠️ 不要写内联 display —— 会盖过 .show 的 display，导致悬浮不显示。 */
function placeTocToggle() {
  const rs = $("#toc-resizer"), tg = $("#toc-toggle");
  if (!rs || !tg) return;
  const r = rs.getBoundingClientRect();
  if (r.width === 0) return;
  tg.style.left = (r.left + r.width / 2) + "px";
}

/* 阅读进度条 + 目录高亮 */
function updateProgress() {
  const v = $(".viewer");
  const bar = $("#read-progress");
  if (!v) return;
  const max = v.scrollHeight - v.clientHeight;
  const pct = max > 0 ? Math.min(100, Math.max(0, (v.scrollTop / max) * 100)) : 0;
  if (bar) bar.style.width = pct + "%";
  const tt = $("#to-top");
  if (tt) tt.classList.toggle("show", v.scrollTop > 320);

  // 目录：高亮当前章节
  const links = $$("#toc-list a");
  if (links.length) {
    const vt = v.getBoundingClientRect().top + 84;
    let idx = 0;
    links.forEach((a, i) => {
      const h = document.getElementById(a.dataset.target);
      if (h && h.getBoundingClientRect().top <= vt) idx = i;
    });
    links.forEach((a, i) => a.classList.toggle("active", i === idx));
  }
}

/* 复制 Markdown 源码 */
async function copySource() {
  const text = state.currentMd || "";
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制 Markdown（含 front-matter）");
  } catch (e) {
    // 退化：临时 textarea + execCommand
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.cssText = "position:fixed;top:0;left:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); toast("已复制 Markdown"); }
    catch (_) { toast("复制失败"); }
    ta.remove();
  }
}

/* 轻量提示条 */
function toast(msg) {
  let t = document.getElementById("toast");
  if (!t) {
    t = document.createElement("div");
    t.id = "toast";
    t.className = "toast";
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._tm);
  t._tm = setTimeout(() => t.classList.remove("show"), 1600);
}

/* 把 ## 我 / ## AI 标题加上 role class，做视觉区分 */
function decorateRoles(root) {
  const roleMap = { "我": "role-user", "AI": "role-ai", "User": "role-user", "Assistant": "role-ai" };
  $$("h2", root).forEach(h => {
    const text = h.textContent.trim();
    if (roleMap[text]) {
      h.classList.add("role", roleMap[text]);
    }
  });
}

function splitFrontmatter(mdText) {
  const text = mdText.replace(/^\uFEFF/, "");
  if (!text.startsWith("---")) return { fm: {}, body: mdText };
  const lines = text.split("\n");
  let end = -1;
  for (let i = 1; i < lines.length; i++) {
    if (lines[i].trim() === "---") { end = i; break; }
  }
  if (end === -1) return { fm: {}, body: mdText };
  const fmText = lines.slice(1, end).join("\n");
  const body = lines.slice(end + 1).join("\n").replace(/^\n+/, "");
  return { fm: parseFrontmatter(fmText), body };
}

function parseFrontmatter(text) {
  const fm = {};
  text.split("\n").forEach(line => {
    const m = line.match(/^([a-zA-Z0-9_]+):\s*(.*)$/);
    if (!m) return;
    const k = m[1], raw = m[2].trim();
    if (raw === "") { fm[k] = ""; return; }
    if (raw.startsWith("[") || raw.startsWith('"')) {
      try { fm[k] = JSON.parse(raw); return; } catch (_) {}
    }
    if (raw === "true")  { fm[k] = true; return; }
    if (raw === "false") { fm[k] = false; return; }
    if (/^-?\d+$/.test(raw)) { fm[k] = parseInt(raw, 10); return; }
    fm[k] = raw;
  });
  return fm;
}

/* ---------- 失败条目的重试 / 删除 §7.5 ---------- */
async function retryItem(id, el) {
  if (!confirm("重新抓取这条？\n\n它会被移回队列，等后台线程下一轮处理（几秒内）。\nid 和提交时间都保持不变。")) return;
  el.classList.add("busy");
  try {
    await api(`${API.items}/${encodeURIComponent(id)}/retry`, { method: "POST" });
    // 成功：从当前列表移除（它已经不在 failed/ 了）
    state.items = state.items.filter(x => x.id !== id);
    state.total = Math.max(0, state.total - 1);
    renderList();
    renderPager();
  } catch (e) {
    el.classList.remove("busy");
    alert("重试失败：" + e.message);
  }
}

async function deleteItem(id, el) {
  if (!confirm("移入回收站？\n\n30 天内可以恢复；之后自动清理。\n在回收站里手动删除才是彻底删除正文。")) return;
  el.classList.add("busy");
  try {
    await api(`${API.items}/${encodeURIComponent(id)}`, { method: "DELETE" });
    state.items = state.items.filter(x => x.id !== id);
    state.total = Math.max(0, state.total - 1);
    renderList();
    renderPager();
    toast("已移入回收站");
  } catch (e) {
    el.classList.remove("busy");
    alert("删除失败：" + e.message);
  }
}

/* ---------- 批量删除 ---------- */
function toggleBatchMode(on) {
  const next = (typeof on === "boolean") ? on : !state.batchMode;
  state.batchMode = next;
  state.selected = new Set();
  document.body.classList.toggle("batch-mode", next);
  const bar = $("#batch-bar");
  if (bar) bar.hidden = !next;
  const btn = $("#batch-btn");
  if (btn) btn.classList.toggle("active", next);
  renderList();
  updateBatchBar();
}

function toggleSelect(id) {
  if (state.selected.has(id)) state.selected.delete(id);
  else state.selected.add(id);
  const el = $(`.item[data-id="${CSS.escape(id)}"]`);
  if (el) {
    el.classList.toggle("selected", state.selected.has(id));
    const cb = $(".item-check input", el);
    if (cb) cb.checked = state.selected.has(id);
  }
  updateBatchBar();
}

function updateBatchBar() {
  if (!$("#batch-bar")) return;
  const n = state.selected.size;
  const total = state.items.length;
  $("#batch-count").textContent = `已选 ${n} 项`;
  $("#batch-delete").disabled = n === 0;
  $("#batch-delete").textContent = "移入回收站";
  const all = $("#batch-all");
  if (all) {
    all.checked = total > 0 && n === total;
    all.indeterminate = n > 0 && n < total;
  }
}

function selectAll(on) {
  state.selected = new Set(on ? state.items.map(x => x.id) : []);
  renderList();
  updateBatchBar();
}

async function batchDelete() {
  const ids = [...state.selected];
  if (!ids.length) return;
  if (!confirm(`把选中的 ${ids.length} 条移入回收站？\n\n30 天内可以恢复；之后自动清理。`)) return;
  const btn = $("#batch-delete");
  btn.disabled = true;
  btn.textContent = `处理中 0/${ids.length}`;
  let ok = 0, fail = 0, firstErr = "";
  for (const id of ids) {
    try {
      await api(`${API.items}/${encodeURIComponent(id)}`, { method: "DELETE" });
      ok++;
    } catch (e) {
      fail++;
      if (!firstErr) firstErr = e.message;
    }
    btn.textContent = `处理中 ${ok + fail}/${ids.length}`;
  }
  toggleBatchMode(false);
  await loadList();
  toast(fail ? `已移入 ${ok} 条，失败 ${fail} 条` : `已移入回收站 ${ok} 条`);
  if (fail) alert("部分失败：" + firstErr);
}

/* ---------- 回收站 §7.6 ---------- */
async function openTrash() {
  state.trashSelected = new Set();
  $("#trash-modal").hidden = false;
  await loadTrash();
}

async function loadTrash() {
  const box = $("#trash-list");
  box.innerHTML = '<div class="list-loading" style="padding:24px"><div class="spinner"></div>加载中…</div>';
  $("#trash-empty").hidden = true;
  try {
    const r = await api(`${API.trash}?limit=500&offset=0`);
    state.trashItems = r.items || [];
    // 只保留仍然存在的勾选
    const ids = new Set(state.trashItems.map(x => x.id));
    state.trashSelected = new Set([...state.trashSelected].filter(id => ids.has(id)));
    renderTrash(state.trashItems);
  } catch (e) {
    box.innerHTML = `<div class="trash-empty">加载失败：${esc(e.message)}</div>`;
  }
}

function renderTrash(items) {
  const box = $("#trash-list");
  const empty = $("#trash-empty");
  if (!items.length) {
    box.innerHTML = "";
    empty.hidden = false;
    $("#trash-batch").hidden = true;
    updateTrashBar();
    return;
  }
  empty.hidden = true;
  $("#trash-batch").hidden = false;
  box.innerHTML = items.map(it => {
    const up = isUploadItem(it);
    const txt = isTextItem(it);
    const fmt = fmtLabel(it.format);
    return `
    <div class="trash-item${state.trashSelected.has(it.id) ? " selected" : ""}" data-id="${esc(it.id)}">
      <input type="checkbox" class="trash-check" aria-label="选择这条" ${state.trashSelected.has(it.id) ? "checked" : ""}>
      ${up
        ? `<div class="site-avatar sm file${txt ? " txt" : ""}" style="--h:${hueOf(it.filename || it.title)}">${txt ? "TXT" : esc(fmt)}</div>`
        : `<div class="site-avatar sm" style="--h:${hueOf(it.domain)}">${esc(initialOf(it.domain))}</div>`}
      <div class="trash-body">
        <div class="trash-title" title="${esc(it.title || "")}">${esc(truncate(it.title || "(无标题)", 72))}</div>
        <div class="trash-meta">${txt
          ? `<span class="fmt-badge txt">文本</span> 纯文本`
          : up
          ? `<span class="fmt-badge">${esc(fmt)}</span> ${esc(it.filename || "原文件")}`
          : esc(it.domain || "未知来源")} · 删除于 ${fmtTimeFull(it.trashed_at)} · 剩余 ${it.days_left} 天</div>
      </div>
      <div class="trash-actions">
        <button class="btn btn-sm" type="button" data-act="restore">恢复</button>
        <button class="btn btn-sm danger" type="button" data-act="purge">彻底删除</button>
      </div>
    </div>`;
  }).join("");
  $$(".trash-item", box).forEach(el => {
    const id = el.dataset.id;
    $(".trash-check", el).addEventListener("click", e => {
      e.stopPropagation();
      toggleTrashSelect(id);
    });
    $('[data-act="restore"]', el).addEventListener("click", () => restoreTrashItem(id, el));
    $('[data-act="purge"]', el).addEventListener("click", () => purgeTrashItem(id, el));
  });
  updateTrashBar();
}

function toggleTrashSelect(id) {
  if (state.trashSelected.has(id)) state.trashSelected.delete(id);
  else state.trashSelected.add(id);
  const el = $(`.trash-item[data-id="${CSS.escape(id)}"]`);
  if (el) {
    el.classList.toggle("selected", state.trashSelected.has(id));
    const cb = $(".trash-check", el);
    if (cb) cb.checked = state.trashSelected.has(id);
  }
  updateTrashBar();
}

function trashSelectAll(on) {
  state.trashSelected = new Set(on ? state.trashItems.map(x => x.id) : []);
  renderTrash(state.trashItems);
}

function updateTrashBar() {
  if (!$("#trash-batch")) return;
  const n = state.trashSelected.size;
  const total = state.trashItems.length;
  $("#trash-count").textContent = `已选 ${n} 项`;
  $("#trash-restore-sel").disabled = n === 0;
  $("#trash-purge-sel").disabled = n === 0;
  const all = $("#trash-all");
  if (all) {
    all.checked = total > 0 && n === total;
    all.indeterminate = n > 0 && n < total;
  }
}

async function batchRestoreTrash() {
  const ids = [...state.trashSelected];
  if (!ids.length) return;
  if (!confirm(`恢复选中的 ${ids.length} 条？\n\n它们会回到原来的列表（待拉取 / 已拉取 / 失败）。`)) return;
  const btn = $("#trash-restore-sel");
  btn.disabled = true;
  let ok = 0, fail = 0, firstErr = "";
  for (const id of ids) {
    try {
      await api(`${API.trash}/${encodeURIComponent(id)}/restore`, { method: "POST" });
      ok++;
    } catch (e) {
      fail++;
      if (!firstErr) firstErr = e.message;
    }
    btn.textContent = `恢复中 ${ok + fail}/${ids.length}`;
  }
  btn.textContent = "批量恢复";
  state.trashSelected = new Set();
  await loadTrash();
  await loadList();
  toast(fail ? `已恢复 ${ok} 条，失败 ${fail} 条` : `已恢复 ${ok} 条`);
  if (fail) alert("部分失败：" + firstErr);
}

async function batchPurgeTrash() {
  const ids = [...state.trashSelected];
  if (!ids.length) return;
  if (!confirm(`彻底删除选中的 ${ids.length} 条？\n\n正文会从服务器移除，无法恢复。`)) return;
  const btn = $("#trash-purge-sel");
  btn.disabled = true;
  let ok = 0, fail = 0, firstErr = "";
  for (const id of ids) {
    try {
      await api(`${API.trash}/${encodeURIComponent(id)}`, { method: "DELETE" });
      ok++;
    } catch (e) {
      fail++;
      if (!firstErr) firstErr = e.message;
    }
    btn.textContent = `删除中 ${ok + fail}/${ids.length}`;
  }
  btn.textContent = "彻底删除";
  state.trashSelected = new Set();
  await loadTrash();
  toast(fail ? `已删除 ${ok} 条，失败 ${fail} 条` : `已彻底删除 ${ok} 条`);
  if (fail) alert("部分失败：" + firstErr);
}

async function restoreTrashItem(id, el) {
  el.classList.add("busy");
  try {
    await api(`${API.trash}/${encodeURIComponent(id)}/restore`, { method: "POST" });
    toast("已恢复");
    await loadTrash();
    await loadList();
  } catch (e) {
    el.classList.remove("busy");
    alert("恢复失败：" + e.message);
  }
}

async function purgeTrashItem(id, el) {
  if (!confirm("彻底删除这一条？\n\n正文会从服务器移除，无法恢复。")) return;
  el.classList.add("busy");
  try {
    await api(`${API.trash}/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast("已彻底删除");
    await loadTrash();
  } catch (e) {
    el.classList.remove("busy");
    alert("删除失败：" + e.message);
  }
}

async function emptyTrash() {
  if (!confirm("清空回收站？\n\n里面的所有正文都会被彻底删除，无法恢复。")) return;
  const btn = $("#trash-empty-btn");
  btn.disabled = true;
  try {
    const r = await api(API.trash, { method: "DELETE" });
    toast(`已清空 ${r.removed || 0} 条`);
    await loadTrash();
  } catch (e) {
    alert("清空失败：" + e.message);
  } finally {
    btn.disabled = false;
  }
}

function closeTrash() {
  $("#trash-modal").hidden = true;
}

/* ---------- 标题行内编辑 §9.3.2（决策 19） ----------
 *
 * 第三个参数 restoreVal：重绘后恢复编辑框时传"用户已经输入的内容"，
 * 第一次进入编辑时不用传（用条目的原标题）。
 */
function startTitleEdit(id, rowEl, restoreVal) {
  const it = state.items.find(x => x.id === id);
  if (!it) return;
  const titleEl = $(".item-title", rowEl);
  if (!titleEl || $(".title-input", rowEl)) return;

  const input = document.createElement("input");
  input.className = "title-input";
  input.value = (restoreVal !== undefined && restoreVal !== null) ? restoreVal : (it.title || "");
  input.maxLength = 300;
  input.setAttribute("placeholder", "输入标题（可留空）");
  titleEl.innerHTML = "";
  titleEl.appendChild(input);

  // 记下正在编辑哪一条 + 当前内容 —— renderList 重绘后靠这个把编辑框装回来（BUG-4）
  state.editingId = id;
  state.editingVal = input.value;

  input.focus();
  // 只在「新建编辑框」时全选；恢复编辑框被刷新打断过一次的（刷新重绘会丢光标），
  // 把光标放到用户刚才打字的位置（末尾），别全选 —— 否则下一次击键会替换全部。
  if (restoreVal === undefined || restoreVal === null) {
    input.select();
  } else {
    const n = input.value.length;
    input.setSelectionRange(n, n);
  }

  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    // 先清掉状态再重绘：renderList 会检查 state.editingId，
    // 不清的话它会把编辑框又装回来（等于关不掉编辑）。
    state.editingId = null;
    state.editingVal = "";
    if (!save) { renderList(); return; }
    const val = input.value.trim();
    try {
      await api(`${API.items}/${encodeURIComponent(id)}/title`, {
        method: "PATCH",
        body: JSON.stringify({ title: val }),
      });
      it.title = val;
      toast(val ? "标题已保存" : "标题已清空");
    } catch (e) {
      toast("改标题失败：" + e.message);
    }
    renderList();
  };

  // 每次输入都同步到 state —— 刷新重绘后要还原的就是这个值
  input.addEventListener("input", () => {
    state.editingVal = input.value;
  });

  input.addEventListener("keydown", e => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
  });
  input.addEventListener("click", e => e.stopPropagation());

  // 失焦 = 提交。但**重绘造成的失焦不算**（BUG-4 的关键）：
  // Chromium 在 innerHTML 覆盖掉带焦点的元素时会同步派发 blur，
  // 那一刻用户并没有离开编辑框，只是列表刷新了一下。
  // 若不屏蔽，blur 会在同一拍里跑完 finish()：清空 state.editingId、
  // 发一次 PATCH、再递归 renderList() —— 等外层重绘走到恢复逻辑时，
  // editingId 已经是 null，编辑框就没了（实测就是这样）。
  // 用 state.redrawing 这个显式旗子，比依赖 isConnected 的时序更可靠。
  input.addEventListener("blur", () => {
    if (state.redrawing) return;
    finish(true);
  });
}

/* ---------- 标签编辑 §7.4 / §9.3 ---------- */
let tagEditId = null;

function openTagModal(id) {
  const it = state.items.find(x => x.id === id);
  if (!it) return;
  tagEditId = id;
  const input = $("#tag-input");
  input.value = (it.tags || []).join(", ");
  $("#tag-modal").hidden = false;
  setTimeout(() => { input.focus(); input.select(); }, 10);
}

async function saveTags() {
  if (!tagEditId) return;
  const input = $("#tag-input");
  const raw = input.value.trim();
  const tags = raw ? raw.split(/[,，]/).map(s => s.trim()).filter(Boolean) : [];
  const saveBtn = $("#tag-save");
  saveBtn.disabled = true;
  saveBtn.innerHTML = '<div class="spinner" style="width:14px;height:14px;border-width:2px"></div>保存中…';
  try {
    await api(`${API.items}/${encodeURIComponent(tagEditId)}/tags`, {
      method: "PATCH",
      body: JSON.stringify({ tags }),
    });
    closeTagModal();
    // 保存后立即重拉列表：服务端可能改了 front-matter（清空场景 tags 变空数组，§9.3）
    await loadList();
  } catch (e) {
    alert("保存失败：" + e.message);
  } finally {
    saveBtn.disabled = false;
    saveBtn.innerHTML = '<svg><use href="#i-check"/></svg>保存';
  }
}

function closeTagModal() {
  $("#tag-modal").hidden = true;
  tagEditId = null;
}

/* ---------- 筛选 ---------- */
function setFilter(stateValue) {
  state.filter = stateValue;
  state.offset = 0;
  $$("#filter-tabs .seg").forEach(t => {
    t.classList.toggle("active", t.dataset.state === stateValue);
  });
  if (state.batchMode) toggleBatchMode(false);
  loadList();
}

/* ---------- 事件绑定 ---------- */
function bind() {
  // 提交模式：链接 / 上传 / 文本
  $$("#submit-mode .seg").forEach(btn => {
    btn.addEventListener("click", () => setSubmitMode(btn.dataset.mode));
  });

  $("#submit-btn").addEventListener("click", submitLinks);
  $("#submit-urls").addEventListener("keydown", e => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) submitLinks();
  });

  // 纯文本录入：提交 + 草稿标题推断 + 清掉空正文红框
  const textBtn = $("#text-submit");
  if (textBtn) textBtn.addEventListener("click", submitText);
  const textBody = $("#text-body");
  if (textBody) {
    textBody.addEventListener("input", () => {
      updateTextHit();
      const field = $(".text-body-field");
      if (field && textBody.value.trim()) field.classList.remove("invalid");
    });
    textBody.addEventListener("keydown", e => {
      // Ctrl/⌘+Enter 提交；单独 Enter 正常换行（文本录入要能写多段）
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        submitText();
      }
    });
  }
  const textTitle = $("#text-title");
  if (textTitle) {
    textTitle.addEventListener("input", updateTextHit);
    textTitle.addEventListener("keydown", e => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (textBody) textBody.focus();
      }
    });
  }

  // 上传：点击选择 + 拖拽多文件
  const dz = $("#dropzone");
  const fileInput = $("#file-input");
  if (dz && fileInput) {
    dz.addEventListener("click", e => {
      if (e.target === fileInput) return;
      fileInput.click();
    });
    dz.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener("change", () => {
      uploadFiles(fileInput.files);
      fileInput.value = "";     // 允许再次选同一个文件
    });
    ["dragenter", "dragover"].forEach(ev => {
      dz.addEventListener(ev, e => {
        if (state.submitMode !== "upload") return;
        e.preventDefault();
        dz.classList.add("drag");
      });
    });
    dz.addEventListener("dragleave", e => {
      if (e.relatedTarget && dz.contains(e.relatedTarget)) return;
      dz.classList.remove("drag");
    });
    dz.addEventListener("drop", e => {
      if (state.submitMode !== "upload") return;
      e.preventDefault();
      dz.classList.remove("drag");
      if (e.dataTransfer && e.dataTransfer.files) uploadFiles(e.dataTransfer.files);
    });
    // 拖到页面其他位置时不要让浏览器直接打开文件（会离开当前页面）；
    // 只在「上传文档」模式下拦截，链接模式保持浏览器默认行为。
    document.addEventListener("dragover", e => {
      if (state.submitMode !== "upload") return;
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
        e.preventDefault();
      }
    });
    document.addEventListener("drop", e => {
      if (state.submitMode !== "upload") return;
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
        e.preventDefault();
      }
    });
  }

  $("#refresh-btn").addEventListener("click", loadList);
  bindArchiveDelegation();

  // 批量删除
  $("#batch-btn").addEventListener("click", () => toggleBatchMode());
  $("#batch-cancel").addEventListener("click", () => toggleBatchMode(false));
  $("#batch-all").addEventListener("change", e => selectAll(e.target.checked));
  $("#batch-delete").addEventListener("click", batchDelete);

  // 回收站
  $("#trash-btn").addEventListener("click", openTrash);
  $("#trash-close").addEventListener("click", closeTrash);
  $("#trash-close2").addEventListener("click", closeTrash);
  $("#trash-empty-btn").addEventListener("click", emptyTrash);
  $("#trash-all").addEventListener("change", e => trashSelectAll(e.target.checked));
  $("#trash-restore-sel").addEventListener("click", batchRestoreTrash);
  $("#trash-purge-sel").addEventListener("click", batchPurgeTrash);
  $("#trash-modal").addEventListener("click", e => {
    if (e.target.id === "trash-modal") closeTrash();
  });

  // 阅读 / 源码切换 + 复制源码
  $$("#viewmode .seg").forEach(b => {
    b.addEventListener("click", () => setViewMode(b.dataset.mode));
  });
  const copyBtn = $("#view-copy");
  if (copyBtn) copyBtn.addEventListener("click", copySource);

  // 阅读进度条：监听阅读区滚动
  const viewerPane = $(".viewer");
  if (viewerPane) viewerPane.addEventListener("scroll", updateProgress, { passive: true });

  // 目录开关：用事件委托（固定定位/伪元素可能干扰直接命中）
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#toc-toggle")) return;
    const hidden = document.body.classList.toggle("toc-hidden");
    try { localStorage.setItem("idea:toc-hidden", hidden ? "1" : "0"); } catch (_) {}
    requestAnimationFrame(placeTocToggle);
    setTimeout(placeTocToggle, 320);   // 过渡结束后再校正（宽度动画 0.26s）
  });
  // 目录 / 正文 之间的拖拽条：调目录宽度
  bindTocResizer();
  applyTocHidden();
  setTimeout(placeTocToggle, 0);
  window.addEventListener("resize", placeTocToggle);

  $$("#filter-tabs .seg").forEach(tab => {
    tab.addEventListener("click", () => setFilter(tab.dataset.state));
  });

  $("#prev-btn").addEventListener("click", () => {
    if (state.offset > 0) {
      state.offset = Math.max(0, state.offset - PAGE_SIZE);
      loadList();
    }
  });
  $("#next-btn").addEventListener("click", () => {
    if (state.offset + PAGE_SIZE < state.total) {
      state.offset += PAGE_SIZE;
      loadList();
    }
  });

  $("#tag-save").addEventListener("click", saveTags);
  $("#tag-cancel").addEventListener("click", closeTagModal);
  $("#tag-input").addEventListener("keydown", e => {
    if (e.key === "Enter") saveTags();
    if (e.key === "Escape") closeTagModal();
  });
  $("#tag-modal").addEventListener("click", e => {
    if (e.target.id === "tag-modal") closeTagModal();
  });

  // 回到顶部
  const toTop = $("#to-top");
  if (toTop) toTop.addEventListener("click", () => {
    const v = $(".viewer");
    if (v) v.scrollTo({ top: 0, behavior: "smooth" });
  });
  // 底部操作：复制源码
  const copy2 = $("#view-copy2");
  if (copy2) copy2.addEventListener("click", copySource);

  // 定时刷新：队列里的新条目会陆续完成（后台线程 3 秒轮询）
  setInterval(() => {
    if (document.hidden) return;
    if (!$("#tag-modal").hidden) return;
    if (!$("#trash-modal").hidden) return;
    if (state.filter && state.filter !== "done") return;
    // 正在改标题时**不要刷新**（BUG-4）
    //
    // renderList() 会整体重绘列表，把正在编辑的 <input class="title-input">
    // 从 DOM 里抹掉，用户输入的内容静默丢失。
    // 上一条已经做了"重绘后恢复编辑框"的兜底，但那一层只能保住**内容**，
    // 没法保住**焦点和光标位置** —— 刷新一次，光标就跳回开头，中文输入法的
    // 候选窗也会被关掉。所以这里直接从源头不刷。
    // 代价：改标题的这几秒里看不到新条目 —— 完全无所谓。
    if (state.editingId) return;
    // BUG-5 之后 loadList() 不再自己防重入（否则用户点的筛选会被吞掉），
    // 所以这里自己踩一脚刹车：上一拍还没回来就跳过这一拍，10 秒后再试。
    // 只有定时刷新受此限制；用户主动发起的加载（切筛选 / 翻页 / 点刷新）
    // 一律照发，不会再出现「点了没反应」。
    if (state.loading) return;
    loadList();
  }, 10000);
}

/* ---------- 启动 ---------- */
document.addEventListener("DOMContentLoaded", () => {
  if (window.marked) {
    marked.setOptions({ gfm: true, breaks: false, headerIds: false, mangle: false });
  }
  bind();
  bindResizer();
  loadList();
});

/* ---------- 侧边栏拖拽调宽 ---------- */
/* 布局版本：改了分栏默认宽度就 +1。
 * 老浏览器里存过旧宽度，localStorage 会把新的 CSS 默认值盖掉，
 * 用户永远看不到「默认最大化」。版本号不一致时丢弃旧存档一次——
 * 只丢这一次，之后用户自己拖的宽度照常记住。 */
const LAYOUT_VER = "4";

/* 侧栏宽度上限 = 2/3 视口（需求：「拉伸最大三分之二」）。
 * clamp() 的上限和双击复位的目标必须走同一个函数——
 * 两处各写一份数值，迟早会漂移（历史上就漂移过一次）。
 *
 * 下限/上限以 CSS 自定义属性为唯一真源：
 *   --sidebar-min: 240px          窄窗口下不让阅读区被挤没
 *   --sidebar-max: 66.6667vw     = 2/3 视口
 * 注意：未注册的自定义属性，computed value 是替换完 var() 的**原始 token 串**
 * （"66.6667vw"），parseInt 得 66 —— 所以这里自己换算，不 parseInt。
 */
function sidebarMin() {
  const v = parseFloat(getComputedStyle(document.documentElement)
    .getPropertyValue("--sidebar-min"));
  return Number.isFinite(v) && v > 0 ? v : 240;
}

function maxW() {
  // 上限优先取 CSS 的 --sidebar-max（可能是 vw / calc），否则退回 2/3 视口
  const raw = getComputedStyle(document.documentElement)
    .getPropertyValue("--sidebar-max").trim();
  let cap = NaN;
  if (raw.endsWith("vw")) {
    const n = parseFloat(raw);
    if (Number.isFinite(n)) cap = Math.floor(window.innerWidth * n / 100);
  } else if (raw.endsWith("px")) {
    const n = parseFloat(raw);
    if (Number.isFinite(n)) cap = n;
  }
  if (!Number.isFinite(cap)) cap = Math.floor(window.innerWidth * 2 / 3);
  return Math.max(sidebarMin(), cap);
}

function bindResizer() {
  const resizer = $("#resizer");
  const root = document.documentElement;
  if (!resizer) return;

  // 恢复上次拖拽的宽度（布局版本变了就当作没有）
  try {
    const saved = localStorage.getItem("idea:sidebar-w");
    const ver = localStorage.getItem("idea:layout-ver");
    if (saved && ver === LAYOUT_VER) {
      root.style.setProperty("--sidebar-w", saved);
    } else {
      localStorage.removeItem("idea:sidebar-w");
      localStorage.setItem("idea:layout-ver", LAYOUT_VER);
    }
  } catch (_) {}

  let dragging = false;

  const clamp = (w) => {
    // 上限 = maxW()（CSS --sidebar-max，即 2/3 视口），下限 = CSS --sidebar-min
    return Math.max(sidebarMin(), Math.min(maxW(), w));
  };

  const apply = (w) => {
    const v = clamp(w) + "px";
    root.style.setProperty("--sidebar-w", v);
    try {
      localStorage.setItem("idea:sidebar-w", v);
      localStorage.setItem("idea:layout-ver", LAYOUT_VER);
    } catch (_) {}
    placeTocToggle();
  };

  resizer.addEventListener("mousedown", e => {
    e.preventDefault();
    dragging = true;
    resizer.classList.add("dragging");
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  });

  document.addEventListener("mousemove", e => {
    if (!dragging) return;
    apply(e.clientX);
  });

  document.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    resizer.classList.remove("dragging");
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
  });

  // 双击拉到最宽（默认宽度已改为最大，复位目标同步）
  resizer.addEventListener("dblclick", () => apply(maxW()));

  // 键盘无障碍：聚焦拖拽条后左右方向键微调
  resizer.tabIndex = 0;
  resizer.addEventListener("keydown", e => {
    // ?? 不能 parseInt(getComputedStyle(root).getPropertyValue('--sidebar-w'))：
    // 未注册的自定义属性，computed value 就是替换完 var() 的**原始 token 串**
    // （"min(560px, 60vw)"），parseInt 得 NaN，方向键会一步跳到 560。
    // 直接量实际渲染宽度，窄窗口的退让值也能正确续算。
    const side = $(".sidebar");
    const cur = side ? Math.round(side.getBoundingClientRect().width) : maxW();
    if (e.key === "ArrowLeft") { e.preventDefault(); apply(cur - 16); }
    if (e.key === "ArrowRight") { e.preventDefault(); apply(cur + 16); }
  });
}

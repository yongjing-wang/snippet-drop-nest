# -*- coding: utf-8 -*-
"""自动打标（方案 §5.4）——词典 + 打分 + 相对筛选

三条设计原则（§5.4.1）：
  1. 不能用绝对阈值（长文档里几乎每个词都会出现一次）
  2. 单个泛词永远不足以产生标签 → 证据门槛
  3. 打分用相对筛选（score >= 榜首 × 0.6），不用绝对门槛

打分公式（§5.4.2）：
  分数 = 3.0 × 命中强特征词的个数
       + 0.5 × 命中弱特征词的个数
       + 0.3 × (min(总出现次数, 6) − 命中词总数)
       + 标题里命中该标签的【强】特征词 → +6.0
       + 否则，首段（前 300 字）里命中【强】特征词 → +2.0

零新增依赖：只用标准库 re。

⚠️ 读词表的关键细节（§14.1 实测）：**不要对单个词 .strip()**。
词表里 AI 的强词是 "AI "（尾随空格）和 " AI"（前导空格），这两个变体匹配的是
"AI 后面有空格" 和 "AI 前面有空格"——strip 掉之后 "AI编程" 会突然开始命中，
实测结果会变（§18.8 的指标全部不能套用）。所以只 `line.split("|")` 和
`group.split(",")`，整行 trim 一下去掉首尾空白就行，单个词别动。
"""
import os
import re

# engine → 必打标签（§5.4.4）。适配器本身就是证据：
# 内容是豆包/DeepSeek/元宝/WorkBuddy 的分享页，它必然是一段 AI 对话。
# 关键词猜不出来——实测豆包和 WorkBuddy 的正文一个 AI 强特征词都没命中。
# 这类标签不占 max_tags 名额——它是确定的事实，不是猜测。
ENGINE_TAGS = {
    "fetch:doubao":    ["AI"],
    "fetch:deepseek":  ["AI"],
    "fetch:yuanbao":   ["AI"],
    "fetch:workbuddy": ["AI"],
}

# 域名兜底（§5.4.6）。只在关键词一个都没打出来时才用。
HOST_RULES = [
    (r"developer\.mozilla\.org", ["前端"]),
    (r"docs\.python\.org",        ["编程"]),
    (r"pypi\.org",                ["编程"]),
    (r"developer\.apple\.com",    ["编程", "操作系统"]),
    (r"sspai\.com",               ["效率工具"]),
    (r"github\.com|gitlab\.com",  ["开源", "编程"]),
    (r"csdn\.net|juejin\.cn",    ["职场"]),
    (r"doubao\.com",              ["AI"]),
    (r"deepseek\.com",            ["AI"]),
    (r"yuanbao\.tencent\.com|yb\.tencent\.com", ["AI"]),
    (r"workbuddy\.link",          ["AI"]),
]

# 英文词加词边界，否则 Git 会命中 GitHub（§5.4.2）。
# 中文词直接子串匹配。
_ASCII_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9 .+#/-]*")


def _mk(word):
    """英文/含空格的词加词边界，中文词直接子串匹配。"""
    if _ASCII_WORD_RE.fullmatch(word):
        return re.compile(r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])")
    return None


def parse_tagwords(text):
    """解析词表文本 → {标签: (强词列表, 弱词列表)}。

    格式：一行一个标签，标签|强词1,强词2|弱词1,弱词2
    ⚠️ 单个词不 strip（见模块 docstring）。
    坏行跳过，不抛异常——一行坏不崩全局（§16 风险表）。
    """
    table = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        if len(parts) != 3:
            continue
        label = parts[0].strip()
        if not label or label in table:
            continue
        strong = [w for w in parts[1].split(",") if w != ""]
        weak = [w for w in parts[2].split(",") if w != ""]
        if not strong and not weak:
            continue
        table[label] = (strong, weak)
    return table


def load_tagwords(path):
    """从磁盘读词表（每次打标时读，不缓存——改词表即时生效，§9.6）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return parse_tagwords(f.read())
    except OSError:
        return {}


def _compile(table):
    compiled = {}
    for tag, (strong, weak) in table.items():
        compiled[tag] = ([(w, _mk(w)) for w in strong],
                         [(w, _mk(w)) for w in weak])
    return compiled


def _occ(text, word, rx):
    if rx is not None:
        return len(rx.findall(text))
    return text.count(word)


def _hits(text, strong, weak):
    """返回 (强命中词集合, 弱命中词集合, 总频次)。"""
    s_hit, w_hit, total = set(), set(), 0
    for w, rx in strong:
        n = _occ(text, w, rx)
        if n:
            s_hit.add(w)
            total += n
    for w, rx in weak:
        n = _occ(text, w, rx)
        if n:
            w_hit.add(w)
            total += n
    return s_hit, w_hit, total


def _eligible(s_hit, w_hit):
    """证据门槛：≥1 强词 且 总共 ≥2 词，或 ≥2 强词（§5.4.1 原则 2）。"""
    distinct = len(s_hit) + len(w_hit)
    return (len(s_hit) >= 1 and distinct >= 2) or len(s_hit) >= 2


def _score(s_hit, w_hit, total, title, lead, strong, title_bonus, lead_bonus):
    s = 3.0 * len(s_hit) + 0.5 * len(w_hit)
    distinct = len(s_hit) + len(w_hit)
    s += 0.3 * (min(total, 6) - distinct)
    # 标题加权：标题短、判别力强，权重给足。
    # 标题加分和首段加分**不叠加**：标题命中就不再看首段（标题比首段更可信）。
    bonus = 0.0
    for w, rx in strong:
        hit = bool(rx.search(title)) if rx is not None else (w in title)
        if hit:
            bonus = title_bonus
            break
    if bonus == 0.0:
        for w, rx in strong:
            hit = bool(rx.search(lead)) if rx is not None else (w in lead)
            if hit:
                bonus = lead_bonus
                break
    return s + bonus


def _rel_filter(scored, max_tags, min_ratio, min_score):
    """相对筛选：只保留分数靠前且不显著落后的标签（§5.4.1 原则 3）。

      ① 分数 ≥ min_score（绝对下限兜底）
      ② 分数 ≥ 榜首分数 × min_ratio（相对阈值）
      ③ 最多留 max_tags 个
    """
    if not scored:
        return []
    ranked = sorted(scored.items(), key=lambda kv: -kv[1])
    top = ranked[0][1]
    keep = []
    for tag, score in ranked:
        if len(keep) >= max_tags:
            break
        if score < min_score:
            continue
        if score < top * min_ratio:
            continue
        keep.append(tag)
    return keep


def tag_one(url, title, body, engine=None, tagwords_path=None,
            threshold=3.0, max_tags=2, min_ratio=0.6,
            title_bonus=6.0, lead_bonus=2.0, max_chars=100000,
            table=None, return_detail=False):
    """给一条内容打标签。返回标签列表（可能是空列表——合法状态，§5.4）。

    table: 预先读好的词表（不给就按 tagwords_path 读磁盘）。
    """
    body = body or ""
    title = title or ""
    # 正文只取前 100 KB 做打标（§5.4.7）——再长命中数早饱和了
    if len(body) > max_chars:
        body = body[:max_chars]
    lead = body[:300]

    if table is None:
        table = load_tagwords(tagwords_path) if tagwords_path else {}
    compiled = _compile(table)

    scored = {}
    detail = {}
    for tag, (strong, weak) in compiled.items():
        s_hit, w_hit, total = _hits(body, strong, weak)
        if not s_hit and not w_hit:
            continue
        if not _eligible(s_hit, w_hit):
            continue
        s = _score(s_hit, w_hit, total, title, lead, strong,
                   title_bonus=title_bonus, lead_bonus=lead_bonus)
        scored[tag] = s
        detail[tag] = {"score": round(s, 2), "strong": len(s_hit),
                       "weak": len(w_hit), "total": total}

    picked = _rel_filter(scored, max_tags=max_tags, min_ratio=min_ratio,
                         min_score=threshold)

    # engine 标签：无条件加上，不参与相对筛选（§5.4.4）
    for t in ENGINE_TAGS.get(engine or "", []):
        if t not in picked:
            picked.append(t)
            detail[t] = "engine"

    # 域名兜底：只在关键词一个都没打出来时才用（§5.4.6）
    if not picked:
        for pat, tags in HOST_RULES:
            if re.search(pat, url or ""):
                picked = list(tags)
                detail["__host__"] = pat
                break

    if return_detail:
        return picked, detail
    return picked


def tag_one_safe(url, title, body, engine=None, **kwargs):
    """打标失败不能影响抓取（§5.4.7）：异常时返回空数组。

    空标签是允许的（决策 18），不触发任何告警。
    """
    try:
        return tag_one(url, title, body, engine=engine, **kwargs)
    except Exception:
        return []


def default_tagwords_path(app_dir):
    return os.path.join(app_dir, "tagwords.txt")

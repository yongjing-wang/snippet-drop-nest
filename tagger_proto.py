# -*- coding: utf-8 -*-
"""自动打标器 v2（零依赖原型）

设计原则：标签必须有**证据**才能打上——要么命中 ≥1 个强特征词且总共命中 ≥2 个词，
要么命中 ≥2 个强特征词。这样"单个泛词"永远不足以产生一个标签。

打分：score = 3×强特征命中数 + 0.5×弱特征命中数 + 0.3×(min(频次,6)−不同词数)
     标题命中 +2.0，首段(前300字)命中 +2.0
"""
import re

# 每个标签：(强特征词列表, 弱特征词列表)
DOMAIN = {
    "AI": (
        ["人工智能", "大模型", "大语言模型", "LLM", "GPT", "ChatGPT", "Claude",
         "Gemini", "DeepSeek", "通义千问", "千问", "文心一言", "Kimi", "智谱",
         "GLM", "Copilot", "智能体", "Agent", "提示词", "Prompt", "prompt",
         "机器学习", "深度学习", "神经网络", "多模态", "RAG", "微调", "蒸馏",
         "Anthropic", "OpenAI", "Vibe Coding", "Agent Skills", "AI ", " AI"],
        ["模型", "推理", "训练", "token", "Token", "上下文", "向量", "智能"],
    ),
    "编程": (
        ["编程", "源码", "语法", "面向对象", "回调", "命令行", "正则表达式",
         "PowerShell", "Bash", "Python", "JavaScript", "TypeScript",
         "Rust", "npm", "pip", "SDK", "编程语言", "应用程序接口", "调试",
         "重构", "数据结构", "算法", "Shell", "编译器", "IDE"],
        ["编译", "部署", "服务器", "开发工具"],
    ),
    "前端": (
        ["HTML", "CSS", "JavaScript", "DOM", "Chromium", "Firefox", "WebKit",
         "Safari", "前端", "响应式", "视口", "语义化", "无障碍", "W3C",
         "WHATWG", "超文本标记", "层叠", "选择器", "弹性布局", "网格布局",
         "媒体查询", "浏览器内核", "渲染引擎", "标记语言", "ARIA", "Web 标准",
         "响应式设计"],
        ["网页", "页面", "Web", "渲染", "样式", "标记", "元素", "属性"],
    ),
    "操作系统": (
        ["macOS", "Windows", "Linux", "Ubuntu", "Android", "iOS", "内核",
         "发行版", "系统设置", "快捷键", "文件管理器", "桌面环境", "WSL",
         "文件系统", "进程", "终端"],
        ["系统", "桌面", "软件", "配置", "设置"],
    ),
    "开源": (
        ["开源", "GitHub", "Gitee", "自部署", "私有部署", "许可证", "MIT",
         "AGPL", "Apache License", "仓库", "贡献者", "二次开发", "协议开源"],
        ["社区", "生态", "独立开发", "发布", "版本"],
    ),
    "效率工具": (
        ["效率工具", "生产力", "快捷启动", "启动器", "剪贴板", "截图", "待办",
         "输入法", "语音输入", "搜索框", "下载器", "浏览器扩展", "工作流",
         "效率提升", "肌肉记忆", "Raycast", "Alfred", "LaunchBar", "Paste"],
        ["工具", "软件", "应用", "顺手", "效率"],
    ),
    "硬件": (
        ["显卡", "CPU", "固态硬盘", "主板", "传感器", "硬件信息", "显示器",
         "1080p", "分辨率", "帧率", "硬盘", "硬件", "HWiNFO", "RTSS"],
        ["性能", "占用", "配置"],
    ),
    "设计": (
        ["UI", "UX", "交互设计", "视觉设计", "设计规范", "排版", "配色", "字体",
         "主题", "动效", "暗黑模式", "深色模式", "可读性", "界面设计", "设计风格"],
        ["界面", "设计", "风格", "美观", "好看"],
    ),
    "职场": (
        ["职场", "面试", "简历", "汇报", "绩效", "晋升", "同事", "需求评审",
         "团队协作", "加班", "转正", "试用期", "项目管理", "OKR", "KPI",
         "甲方", "乙方", "合同", "用户协议", "服务条款", "账号管理", "帐号管理",
         "核验", "运营秩序", "运营规范", "业务健康", "未成年人", "账号认证",
         "机构认证", "用户服务"],
        ["工作", "项目", "团队", "规范", "管理", "用户", "运营"],
    ),
    "安全": (
        ["漏洞", "CVE", "加密", "越权", "注入", "跨站", "XSS", "CSRF",
         "认证", "授权", "防火墙", "泄露", "后门", "提权", "密钥", "证书",
         "审计", "攻击", "安全研究"],
        ["安全", "风险", "校验", "密码"],
    ),
    "生活": (
        ["健身", "运动", "睡眠", "饮食", "旅行", "摄影", "宠物", "育儿",
         "读书", "观影", "游戏", "咖啡", "厨房", "理财"],
        ["生活", "日常", "爱好"],
    ),
}

TYPE = {
    "教程":     (["教程", "步骤", "手把手", "详解", "指南", "实操", "怎么用",
                  "如何用", "准备工作", "解锁", "安装"], ["配置", "设置"]),
    "工具推荐": (["推荐", "盘点", "几款", "榜单", "精选", "必装", "替代品",
                  "下载器"], ["好用", "值得"]),
    "经验分享": (["分享", "实践", "心得", "踩坑", "经验", "使用体验", "我的",
                  "我把", "我自己"], ["体会", "经历"]),
    "观点":     (["认为", "看法", "观点", "争议", "讨论", "评价", "为什么",
                  "凭什么", "不同意"], ["觉得", "评论"]),
    "官方文档": (["参考手册", "文档", "规范", "标准", "手册", "语言参考",
                  "速查表"], ["说明", "介绍"]),
    "方案":     (["方案", "架构", "规划", "思路", "选型", "技术栈", "设计目标"],
                 ["设计", "做法"]),
    "问题排查": (["报错", "错误", "异常", "排查", "修复", "解决", "失败",
                  "bug", "Bug", "不生效", "无效", "为什么报错"], ["问题", "原因"]),
    "资料":     (["速查表", "备忘", "清单", "汇总", "大全", "一览"],
                 ["总结", "整理", "列表"]),
}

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


def _mk(word):
    """英文/含空格的词加词边界，中文词直接子串匹配"""
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9 .+#/-]*", word):
        return re.compile(r"(?<![A-Za-z])" + re.escape(word) + r"(?![A-Za-z])")
    return None


def _compile(spec):
    strong = [(w, _mk(w)) for w in spec[0]]
    weak = [(w, _mk(w)) for w in spec[1]]
    return strong, weak


COMP = {}
for _t, _spec in list(DOMAIN.items()) + list(TYPE.items()):
    COMP[_t] = _compile(_spec)


def _occ(text, w, rx):
    if rx is not None:
        return len(rx.findall(text))
    return text.count(w)


def _hits(text, title, lead, strong, weak):
    """返回 (强命中词集合, 弱命中词集合, 总频次)"""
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
    """证据门槛：≥1 强词 且 总共 ≥2 词，或 ≥2 强词"""
    distinct = len(s_hit) + len(w_hit)
    return (len(s_hit) >= 1 and distinct >= 2) or len(s_hit) >= 2


def _rel_filter(scored, max_tags, min_ratio, min_score):
    """相对筛选：只保留分数靠前且不显著落后的标签。

    长文档里几乎每个关键词都会出现，绝对阈值必然过打。
    所以先按分数排序，再要求：
      ① 分数 ≥ min_score
      ② 分数 ≥ 榜首分数 × min_ratio（相对阈值）
      ③ 最多留 max_tags 个
    """
    if not scored:
        return []
    ranked = sorted(scored.items(), key=lambda kv: -kv[1][0])
    top = ranked[0][1][0]
    keep = []
    for tag, v in ranked:
        if len(keep) >= max_tags:
            break
        if v[0] < min_score:
            continue
        if v[0] < top * min_ratio:
            continue
        keep.append(tag)
    return keep


def _score(s_hit, w_hit, total, title, lead, strong, weak,
           title_bonus=4.0, lead_bonus=2.0):
    s = 3.0 * len(s_hit) + 0.5 * len(w_hit)
    distinct = len(s_hit) + len(w_hit)
    s += 0.3 * (min(total, 6) - distinct)
    # 标题加权：标题短、判别力强，权重给足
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


# engine → 必打标签。适配器本身就是证据：
# 内容是豆包/DeepSeek/元宝/WorkBuddy 的分享页，它必然是一段 AI 对话。
# 关键词猜不出来的——实测豆包和 WorkBuddy 的正文一个 AI 强特征词都没命中。
# 这类标签不占 max_tags 名额——它是确定的事实，不是猜测。
ENGINE_TAGS = {
    "fetch:doubao":    ["AI"],
    "fetch:deepseek":  ["AI"],
    "fetch:yuanbao":   ["AI"],
    "fetch:workbuddy": ["AI"],
}


def word_in(text, w):
    return w in text


def tag_one(url, title, body, use_type=True, threshold=3.0, use_host=True,
            return_detail=False, max_tags=3, min_ratio=0.55,
            title_bonus=4.0, lead_bonus=2.0, engine=None):
    body = body or ""
    title = title or ""
    lead = body[:300]
    detail = {}
    for tag, (strong, weak) in COMP.items():
        if not use_type and tag in TYPE:
            continue
        s_hit, w_hit, total = _hits(body, title, lead, strong, weak)
        if not s_hit and not w_hit:
            continue
        if not _eligible(s_hit, w_hit):
            continue
        s = _score(s_hit, w_hit, total, title, lead, strong, weak,
                   title_bonus=title_bonus, lead_bonus=lead_bonus)
        detail[tag] = (round(s, 2), len(s_hit), len(w_hit), total)
    picked = _rel_filter(detail, max_tags=max_tags, min_ratio=min_ratio,
                         min_score=threshold)
    # engine 标签：无条件加上，不参与相对筛选
    for t in ENGINE_TAGS.get(engine or "", []):
        if t not in picked:
            picked.append(t)
            detail[t] = "engine"
    if use_host and not picked:
        for pat, tags in HOST_RULES:
            if re.search(pat, url or ""):
                picked = list(tags)
                detail["__host__"] = pat
                break
    if return_detail:
        return picked, detail
    return picked

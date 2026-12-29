"""融合版投递口径与用词经验。严重度为历史建议，供写作者复核。"""
import re
from typing import Any, Iterable

DELIVERY_SENT_CODES = (0, 7, 10)
DELIVERY_OTHER_CODES = (3, 4, 8)
NIGHT_WATCH_MODES = {1: "人机协同", 2: "智能转接", 3: "夜间值守"}
DELIVERY_LABELS = {"sent": "正常回复", "unsent": "未发送", "fallback": "兜底回复"}
BLIND_SPOT_STATES = ("unsent", "fallback")


def _tri_bool(value: Any) -> bool | None:
    """三态布尔：True / False / None（字段缺失，不能当作 False）。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    return None


def _mode_label(value: Any) -> str:
    """接待模式归一为中文标签。接口可能给数字（1/2/3）也可能直接给中文。"""
    if value is None or value == "":
        return ""
    text = str(value).strip()
    if text in NIGHT_WATCH_MODES.values():
        return text
    try:
        return NIGHT_WATCH_MODES.get(int(float(text)), "")
    except (TypeError, ValueError):
        return ""


def derive_delivery_state(
    send_status: Any,
    night_watch_mode: Any = None,
    actually_sent: Any = None,
) -> str | None:
    """按福客前端逻辑推导投递状态：sent / unsent / fallback / None（无法判定）。"""
    try:
        code = int(float(str(send_status).strip()))
    except (TypeError, ValueError):
        return None
    mode = _mode_label(night_watch_mode)
    sent_flag = _tri_bool(actually_sent)
    if code == 1:
        # Compact reception lists use code 1 with explicit delivery evidence.
        return None if sent_flag is None else ("sent" if sent_flag else "unsent")
    if code in DELIVERY_SENT_CODES:
        if (mode == "智能转接" and code == 7) or sent_flag is False:
            return "unsent"
        return "sent"
    if code in DELIVERY_OTHER_CODES:
        if mode in {"人机协同", "智能转接"}:
            return "sent" if sent_flag is True else "unsent"
        return "fallback"
    return None

SPEC_SUFFIX = (
    "功率|转速|容量|风量|吸力|音量|亮度|档位|温度|水压|时长|续航|尺寸|重量|深度|高度|宽度|距离"
)
COMPLIANCE_RULES: tuple[dict[str, Any], ...] = (
    {
        "category": "站外支付",
        "severity": "WARN",
        "platform_severity": {"jd": "ERROR", "pdd": "ERROR"},
        "terms": ("私下补款", "银行卡转账", "微信转账", "支付宝", "私下补差价"),
        "patterns": (r"(?i)\bZFB\b",),
        "note": "核对平台内付款和补差方式，区分顾客的提问与主动引导。",
    },
    {
        "category": "功效或资质依据",
        "severity": "WARN",
        "terms": ("燃脂", "生发", "激活毛囊", "长高", "降三高", "提高免疫力", "丰胸", "壮阳",
                  "权威专家", "祖传秘方", "专利技术", "纯天然", "零防腐剂", "无添加"),
        "patterns": (),
        "note": "核对商品类别、包装、资质和可用的说明，避免用商品描述推断个体效果。",
    },
    {
        "category": "亲昵称呼",
        "severity": "ERROR",
        "platform_severity": {"jd": "ERROR", "*": "WARN"},
        "terms": (
            "亲亲", "亲爱的", "宝贝", "小主", "么么哒", "哈喽", "哈啰",
            "小可爱", "亲们", "您好呀",
        ),
        "patterns": (
            r"(?:^|[\s，,。！!？?、；;])亲(?:[\s，,。！!？?、；;]|$)",
            r"亲(?:，|,|。|！|!)",
        ),
        "note": (
            "京东要求专业称呼，不使用淘宝式亲昵用语；其他平台的客服称呼规范请按该平台运营口径确认。"
        ),
    },
    {
        "category": "绝对化用语",
        "severity": "ERROR",
        "terms": (
            "最好", "最佳", "最优", "最强", "最便宜", "最低价", "最先进", "最新款",
            "最耐用", "最专业", "最省", "国家级", "世界级", "全球领先", "行业第一",
            "销量第一", "第一品牌", "100%", "百分百", "彻底", "永久", "终身",
            "万能", "唯一", "独家", "顶级", "极致", "史无前例", "绝无仅有", "无敌",
            "仅此一家", "吊打", "碾压", "秒杀一切",
        ),
        "patterns": (
            r"最(?:好|佳|优|强|低|便宜|先|新|耐|专|快|省|高|长)",
            rf"最(?:大|小)(?!{SPEC_SUFFIX})",
            r"绝对(?!化)",
            r"(?:全网|全国|全球|行业|类目|销量|排名|人气|品质|服务|性价比)(?:都|均|是|排名)?第一",
            r"\d+%\s*(?:有效|保证|满意)",
        ),
        "note": "核对是否存在无法证实的排他性比较。",
    },
    {
        "category": "承诺类",
        "severity": "ERROR",
        "terms": (
            "买贵退差价", "买贵赔", "包退包换", "一定可以", "肯定能",
            "额外赠送", "额外加赠", "再送一个", "多送",
        ),
        "patterns": (
            r"保证.{0,8}(?:到货|发货|送到|满意|有效|正品)",
            r"承诺.{0,8}(?:到货|发货|送达|退|赔|赠)",
            r"(?:保证|承诺|一定|可以帮您).{0,4}(?:保价|价保)",
            r"(?:保价|价保)\s*\d+\s*(?:天|个月)",
            r"\d+\s*(?:小时|天)内(?:送达|发货|到货)",
            r"(?:今天|明天|后天)(?:发货|送达|到货)",
        ),
        "note": "物流、价保、额外赠品均不可承诺，只能引用平台既有规则。",
    },
    {
        "category": "医疗功效宣称",
        "severity": "ERROR",
        "terms": ("治疗", "治愈", "根治", "消炎", "杀菌", "灭菌", "无副作用", "疗效", "药效", "医疗级", "医用级"),
        "patterns": (r"去除牙(?:结)石", r"替代洗牙", r"美白牙齿", r"治愈率"),
        "note": "个护小家电不得宣称医疗功效，需资质。改为引用官方说明书/参数口径。",
    },
    {
        "category": "站外引流",
        "severity": "ERROR",
        "terms": ("微信", "微信号", "二维码", "扫码", "加我", "私聊", "站外", "手机号", "联系电话"),
        "patterns": (r"\bQQ\b", r"(?<!\d)1[3-9]\d{9}(?!\d)"),
        "note": "各平台均禁止站外引流与联系方式；此项属全平台通用红线，不随平台变化。",
    },
    {
        "category": "链接（需人工确认）",
        "severity": "WARN",
        "terms": (),
        "patterns": (r"https?://",),
        "note": "提示词中不应出现链接；若确需引用说明书，用文字表述而非 URL。",
    },
    {
        "category": "变量需核对",
        "severity": "ERROR",
        "terms": (),
        "patterns": (r"\{(?!业务属性@)[^{}\n]{1,24}\}",),
        "note": "核对当前环境可用的业务属性和标签。",
    },
    {
        "category": "买家隐私信息",
        "severity": "ERROR",
        "terms": (),
        "patterns": (
            r"(?<!\d)1[3-9]\d{9}(?!\d)",
            r"(?:收件人|收货人|姓名)\s*[:：]\s*[\u4e00-\u9fa5]{2,4}",
            r"(?:地址|收货地址)\s*[:：]",
        ),
        "note": "提示词不得包含任何具体买家隐私信息。",
    },
    {
        "category": "保价表述（需人工确认）",
        "severity": "WARN",
        "terms": ("保价", "价保"),
        "patterns": (),
        "note": (
            "「保价」是京东平台功能名，提示词里提及它（如「保价规则」）本身不违规；"
            "需要确认的是没有把它写成承诺 —— 承诺形式已由「承诺类」规则判为 ERROR。"
        ),
    },
    {
        "category": "名次表述（需人工确认）",
        "severity": "WARN",
        "terms": (),
        "patterns": (r"第一(?![步时次批阶天行排列页条个组位])",),
        "note": "「第一名」「第一选择」属于排他性名次表述，需确认；「第一步」「第一行」等序数用法可放行。",
    },
    {
        "category": "极限数量表述（需人工确认）",
        "severity": "WARN",
        "terms": (),
        "patterns": (r"最(?:多|少)(?:人|买家|用户|顾客|选择)",),
        "note": "「最多人选择」等属于排他性最优表述，需确认；「最多 3 句」这类数量描述可放行。",
    },
    {
        "category": "竞品比较",
        "severity": "WARN",
        "terms": ("其他品牌", "别的品牌", "同行", "比某某", "优于", "比别家"),
        "patterns": (r"比[\u4e00-\u9fa5A-Za-z]{2,6}(?:更|好|强|耐用|便宜)",),
        "note": "不得主动提及或贬低竞品。",
    },
    {
        "category": "绝对化用语（需人工确认）",
        "severity": "WARN",
        "terms": (),
        "patterns": (rf"最(?!后|近|(?:大|小)(?:{SPEC_SUFFIX}))",),
        "note": "出现「最」字，需人工确认语境（「最后」「最近」「最大功率」等非绝对化用法可放行）。",
    },
)

def _rule_severity(rule: dict[str, Any], platform: str) -> str:
    """按平台解析规则的严重级别：精确平台 → "*" 兜底 → 规则默认。"""
    mapping = rule.get("platform_severity")
    if isinstance(mapping, dict):
        key = str(platform or "").strip().lower()
        if key in mapping:
            return str(mapping[key])
        if "*" in mapping:
            return str(mapping["*"])
    return str(rule["severity"])


def check_compliance(text: str, platform: str = "") -> list[dict[str, Any]]:
    """扫描文本，返回命中的合规问题列表（每项含 category / severity / hits / note）。

    `platform` 影响「平台风格类」规则的严重级别（见 COMPLIANCE_RULES 的分层说明），
    法律与全平台通用的红线不受其影响。
    """
    findings: list[dict[str, Any]] = []
    if not text:
        return findings
    text = re.sub(r"\{\{.*?\}\}|\{(?:推理|待办(?:@[^}]+)?|分隔符|自定义Agent|(?:openapi|mcp)@[^}]+)\}", " ", text)
    for rule in COMPLIANCE_RULES:
        severity = _rule_severity(rule, platform)
        hits: list[str] = []
        for term in rule["terms"]:
            for match in re.finditer(re.escape(term), text):
                if _is_negated(text, match.start()):
                    continue
                hits.append(_snippet(text, match.start(), match.end()))
        for pattern in rule["patterns"]:
            for match in re.finditer(pattern, text):
                if _is_negated(text, match.start()):
                    continue
                hits.append(_snippet(text, match.start(), match.end()))
        if hits:
            findings.append(
                {
                    "category": rule["category"],
                    "severity": severity,
                    "hit_count": len(hits),
                    "hits": _unique(hits),
                    "note": rule["note"],
                }
            )
    order = {"ERROR": 0, "WARN": 1}
    findings.sort(key=lambda item: (order.get(item["severity"], 9), item["category"]))
    return findings


NEGATION_TAIL = re.compile(
    r"(?:不得|禁止|严禁|请勿|杜绝|绝不|不予|不能|不可|无需|不须|避免|勿|不)"
    r"(?!是|过|仅|但|只|无|失|妨|错|得已)"
    r"[^，。；！？\n]{0,14}$"
)
NEGATION_BREAK_WORDS = ("所以", "因此", "但是", "然而", "不过", "可是", "而是", "故", "而")


def _is_negated(text: str, start: int, window: int = 20) -> bool:
    """判断命中点是否处于否定语境（否定词在前，中间只隔少量非句读字符）。"""
    if start <= 0:
        return False
    segment = text[max(0, start - window) : start]
    cut = max((segment.rfind(word) + len(word) for word in NEGATION_BREAK_WORDS if word in segment), default=0)
    if cut:
        segment = segment[cut:]
    return bool(NEGATION_TAIL.search(segment))


def _snippet(text: str, start: int, end: int, width: int = 10) -> str:
    left = max(0, start - width)
    right = min(len(text), end + width)
    prefix = "…" if left > 0 else ""
    suffix = "…" if right < len(text) else ""
    return f"{prefix}{text[left:right]}{suffix}"


def _unique(values: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return list(seen)

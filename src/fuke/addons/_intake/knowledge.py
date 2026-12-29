"""Validate model-authored knowledge and render current Fuke rich-text tags."""

from __future__ import annotations

import html
import re
from .reasoning_structure import ReasoningStructureError, validate_reasoning_structure
from .handoff_quality import HandoffQualityError, validate_handoff_wording


class PlanError(ValueError):
    pass


TODO = re.compile(r"\{待办(?:@默认)?\}")
REASONING = '<span contenteditable="false" data-reasoning="true" data-tag-type="reasoning" style="color:#722ed1">推理</span>'
TODO_HTML = '<span contenteditable="false" data-tag="true" data-tag-type="todo" plan_id="default_todo" style="color:#165dff">{待办@默认}</span>'
QA_WRITING_LIMIT = 120  # Skill writing guard, not the platform's syntax limit.


def validate_authored_quality(body):
    """Keep authoring capability checks out of deployed instructions/replies."""
    capability_ban = re.compile(
        r'(?:不(?:能|要|得|应|允许)?|禁止|避免|无需)'
        r'(?:让模型|让AI|要求模型|模型|AI|自行|直接|擅自|主动|去|再)*'
        r'(?:读取|查询|获取|访问|核对|核实|查看|检查|确认|确定|判断|检索|调取|计算|认定|核定|猜测|推断|填写|修改|操作|办理|执行|联系|通知)'
        r'[^\n。；，,]{0,24}?'
        r'(?:订单(?:明细|详情|信息|金额|状态|备注)?|库存|物流|仓库|打包记录|签收凭证|退款记录|付款记录|支付记录|金额|后台|收货地址)')
    for line_number, line in enumerate(body.splitlines(), 1):
        match = capability_ban.search(line)
        if match:
            raise PlanError(f'第{line_number}行含无意义的能力禁令“{match.group()}”；能力边界用于编写和校验，正文只写必要业务流程，请删除该防御性描述。')


def _quoted_ranges(text):
    pairs = {'“': '”', '‘': '’', '"': '"', "'": "'"}
    ranges, opening, start = [], None, None
    for i, char in enumerate(text):
        if opening is None and char in pairs:
            opening, start = char, i
        elif opening is not None and char == pairs[opening]:
            ranges.append((start, i + 1))
            opening = start = None
    return ranges


def validate_dialogue_boundary(body, kind):
    # Catch the demonstrated mistakes. The caller still performs semantic review.
    if re.search(r'交由客服|交(?:给|由)?人工|转交客服|由客服(?:核实|办理|处理)|有权限人员办理', body):
        raise PlanError('客服话术必须用第一人称；不要写交由客服或交人工处理。')
    logic = body
    for start, end in reversed(_quoted_ranges(body)):
        logic = logic[:start] + ' ' * (end - start) + logic[end:]
    forbidden_lookups = re.finditer(
            r'(?:读取|查询|获取|核对|核实|查看|检查|确认|确定|判断|核查|核验|调取|检索)'
            r'[^\n。；，,]{0,32}?'
            r'(?:订单(?:状态|详情|信息|明细|实际购买|金额|实付金额)|物流(?:轨迹|进度|信息|状态)|快递状态|'
            r'仓库|库存|打包记录|调仓记录|退款(?:记录|进度|状态|金额)|付款(?:记录|状态|金额)|实付金额|'
            r'签收(?:状态|凭证)|发票(?:状态|记录)|(?:是否|有没有|有无)(?:有货|货|库存|下单|付款|发货|签收)|'
            r'(?:颜色|规格|商品)(?:是否)?(?:有货|缺货))', logic)
    # Negative phrases are not positive lookup instructions. The separate
    # authoring-quality check rejects these capability bans in live knowledge.
    def prohibited(match):
        prefix = re.split(r'[\n。；，,]', logic[max(0, match.start()-40):match.start()])[-1]
        direct = re.search(r'(?:不|不要|不能|禁止|不得|不应)(?:自行|代|让模型|由模型|替顾客|擅自|直接|去|再|主动)*$', prefix)
        # A prohibition may govern a list: “不读取库存或在订单中备注”.
        # Sequencing or contrast starts a new instruction and cannot inherit it.
        shared = re.search(r'(?:不|不要|不能|禁止|不得|不应)(?:(?!但|然后|之后|随后|再|接着|应|需要|则).){0,28}(?:或|和|及|以及|、)(?:自行|直接|擅自)?$', prefix)
        return bool(direct or shared)

    def visible_source(match):
        # Reading an explicitly provided chat document is different from
        # retrieving an authoritative background record. Check each lookup,
        # so a mention of chat elsewhere cannot authorize a later lookup.
        phrase = match.group()
        return bool(re.search(r'聊天(?:记录|中|里|内)|顾客(?:已提供|提供的|发来的|发送的)|客户(?:已提供|提供的|发来的)', phrase)) and not re.search(r'后台|实时|系统中|最新记录', phrase)

    positive_lookup = any(not prohibited(m) and not visible_source(m) for m in forbidden_lookups)
    if kind == 'reasoning' and positive_lookup:
        raise PlanError('模型不能获取或核对对话框外资料；需要实际核实时用等待话术与待办。')
    external_actions = re.finditer(
        r'(?:在)?订单(?:中|里|上)(?:填写|添加|写入|备注|修改)|'
        r'(?:填写|添加|登记|修改|更改|调整|备注|写入)[^\n。；，,]{0,18}?(?:订单|收货地址|发货安排|加急发货|指定颜色|指定快递)|'
        r'(?:联系|通知|催促|同步)[^\n。；，,]{0,12}?(?:仓库|快递|财务)|'
        r'(?:办理|执行|操作|提交|安排|发起)[^\n。；，,]{0,18}?(?:退款|退差价|补发|开票|转人工|改址|加急|拦截|催件)', logic)
    for action in external_actions:
        prefix = re.split(r'[\n。；，,]', logic[max(0,action.start()-40):action.start()])[-1]
        customer_self_service = bool(re.search(r'引导(?:顾客|客户)|请(?:顾客|客户)|让(?:顾客|客户)|(?:顾客|客户)(?:自行|自己)', prefix))
        if kind == 'reasoning' and not prohibited(action) and not customer_self_service:
            raise PlanError('模型不能执行订单备注、改址、联系仓库快递或退款补发等后台动作；改为该分支的等待话术与待办。')
    if kind == 'reasoning' and re.search(
            r'(?:如果|若|判断|根据|当)[^\n。；]{0,22}(?:未发货|已发货|未付款|已付款|已签收|待发货|未下单|退款成功)', logic):
        raise PlanError('订单状态应放在后台条件并拆分知识，不能交给模型判断。')
    # Removing the lookup verb does not make unknown warehouse results visible.
    unknown_results = re.finditer(
        r'(?:如果|若|判断|根据|当|按)[^\n。；，,]{0,24}?'
        r'(?:库存(?:充足|不足|有无|是否)|(?:颜色|规格|商品)?(?:有货|缺货)|已打包|未打包|改址成功)', logic)
    if kind == 'reasoning' and any(not prohibited(m) and not visible_source(m) for m in unknown_results):
        raise PlanError('模型不能按未知库存、打包或办理结果分支；需要真实结果时使用等待话术与待办。')


def canonical_content(content: str) -> str:
    return TODO.sub("{待办@默认}", content.replace("\r\n", "\n").strip())


def review_todos(knowledge, kind, handling, content, heading):
    markers = list(TODO.finditer(content))
    if kind == "qa":
        if "{推理}" in content or handling == "conditional":
            raise PlanError("QA 不包含推理块；需要分支判断时使用推理知识。")
        if handling == "required" and (len(markers) != 1 or markers[0].start() != heading.end()):
            raise PlanError("需要人工执行的 QA 必须在【问法】后紧接待办标签。")
        if handling == "none" and markers:
            raise PlanError("业务明确不做实际人工动作的 QA 不能添加待办。")
        answer = TODO.sub('', content[heading.end():]).strip()
        if '[sep]' in answer:
            raise PlanError('QA 适合一句短话术；连续多条消息请使用推理并以[sep]分隔。')
        if '\n' in answer or len(answer.encode('utf-16-le')) // 2 > QA_WRITING_LIMIT:
            raise PlanError('QA的A会完整发送，建议使用简短话术；复杂规则请用推理。')
        if re.search(r'^(?:\d+[.、]|[-*])|(?:回复|话术)[：:]|查看聊天记录|判断是否|(?:如果|否则|若)', answer):
            raise PlanError('QA正文不能写规则、分支或模型指令；A须是可直接发送的客服话术。')
    else:
        if not content[heading.end():].startswith("{推理}\n") or content.count("{推理}") != 1:
            raise PlanError("推理知识必须以【问法】{推理}为首行，下一行开始有序步骤。")
        if handling == "none" and markers:
            raise PlanError("没有真实人工动作的推理知识不能添加待办。")
        anchors = knowledge.get("todo_branches") or [line for line in content.splitlines() if TODO.search(line)]
        if handling != "none" and not markers:
            raise PlanError("此分支需要人工处理，请核对待办标签。")
        positions = set()
        for anchor in anchors:
            if not isinstance(anchor, str):
                raise PlanError("待办分支必须是知识中完整的对应分支文本。")
            anchor = TODO.sub('{待办@默认}', anchor.replace('\r\n', '\n'))
            if anchor not in content.splitlines() or content.count(anchor) != 1 or not TODO.search(anchor):
                raise PlanError("待办分支必须是正文中完整且唯一的一行，保留列表前缀与缩进，并包含待办。")
            offset = content.index(anchor)
            positions.update(offset + m.start() for m in TODO.finditer(anchor))
        if {m.start() for m in markers} != positions:
            raise PlanError("推理待办没有完整绑定到人工处理分支。")
        for marker in markers:
            line_start = content.rfind("\n", 0, marker.start()) + 1
            if line_start == 0:
                raise PlanError("推理待办不能放在整个推理知识的头部。")
            line_end = content.find("\n", marker.end())
            rest = content[marker.end():line_end if line_end >= 0 else len(content)]
            if rest.strip(' \t”"’\'。？！!?；;，,、）)'):
                raise PlanError("推理待办应放在对应话术或逻辑分支结尾。")
            line = content[line_start:line_end if line_end >= 0 else len(content)]
            reply = re.search(r'(?:回复|回答|话术|告知)[：:]?\s*[“"‘]', line)
            relative = marker.start() - line_start
            if reply and not any(start < relative and relative + len(marker.group()) < end
                                 for start, end in _quoted_ranges(line) if start >= reply.start()):
                raise PlanError('固定回复中的待办必须在引号内末尾，例如：回复：“亲亲，稍等一下{待办}”。')

def render(knowledge):
    """Keep writing advice separate from format the server actually parses."""
    if isinstance(knowledge, str):
        knowledge = {"content": knowledge}
    content = knowledge.get("content")
    if not content and knowledge.get("question") and knowledge.get("answer"):
        content = f"【{knowledge['question']}】{knowledge['answer']}"
    if not isinstance(content, str) or not content.strip():
        raise PlanError("缺少知识正文，可用 knowledge.content 或 question 和 answer")
    content = canonical_content(content)
    heading = re.match(r"^【([^【】\n]+)】", content)
    if not heading:
        raise PlanError("请在知识开头写上【顾客问法】")
    body = content[heading.end():]
    if re.search(r"【[^【】]*】", body):
        raise PlanError("后台会把正文里的第二组【…】拆成另一条知识，按钮等名称请改用引号")
    if not TODO.sub("", body.replace("{推理}", "")).strip():
        raise PlanError("缺少回复或处理逻辑")
    reasoning = "{推理}" in body
    kind = knowledge.get("kind") or ("reasoning" if reasoning or str(knowledge.get("knowledge_type")) == "2" else "qa")
    if kind not in ("qa", "reasoning"):
        raise PlanError("请提供问答 qa 或推理 reasoning")
    if kind == "reasoning" and not reasoning:
        body = "{推理}\n" + body.lstrip()
        content = heading[0] + body
    elif kind == "qa" and reasoning:
        raise PlanError("问答类型与推理标签不一致")
    todo = bool(TODO.search(body))
    handling = knowledge.get("human_handling") or ("required" if todo else "none")
    warnings = []
    checks = [(validate_authored_quality, (body,)), (validate_dialogue_boundary, (body, kind)),
              (review_todos, (knowledge, kind, handling, content, heading)),
              (validate_handoff_wording, (body, kind, handling))]
    if kind == "reasoning":
        checks.append((validate_reasoning_structure, (body.removeprefix("{推理}").strip("\n"),)))
    for check, values in checks:
        try:
            check(*values)
        except (PlanError, ReasoningStructureError, HandoffQualityError) as exc:
            warnings.append(str(exc))
    unknown = set(re.findall(r"\{[^{}\n]+\}", content)) - {"{推理}", "{待办@默认}"}
    if unknown:
        warnings.append("请核对其他标签的富文本和元数据 " + "、".join(sorted(unknown)))
    if any(p in content for p in ("$参数值$", "待填写", "TODO")):
        warnings.append("正文中可能还有未填写的占位内容")
    meta = []
    if kind == "reasoning":
        meta.append({"type": "reasoning", "name": "推理"})
    if todo:
        meta.append({"type": "todo", "name": "默认"})
    web = "<br>".join("&nbsp;" * (len(line) - len(line.lstrip(" "))) + html.escape(line.lstrip(" "), quote=False)
                     for line in content.split("\n"))
    web = web.replace("{推理}", REASONING).replace("{待办@默认}", TODO_HTML)
    payload = {"biz_qa_template": [], "web_content": web, "tag_meta": meta, "fallback_types": [],
               "images": [], "fallback_content": "", "content_mode": 1, "auto_send_types": [1, 2, 3],
               "todo_plan_id": "default_todo" if todo else "", "todo_tag_type": 2 if todo else 0,
               "todo_plan_name": "默认" if todo else ""}
    payload.update({k: knowledge[k] for k in payload if k in knowledge})
    payload.update(knowledge.get("fields") or {})
    # IDs belong to the selected existing row, not to an authored payload.
    payload.pop("id", None)
    payload.update(content=content, knowledge_type=2 if kind == "reasoning" else 1)
    return payload, warnings

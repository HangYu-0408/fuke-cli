"""Catch explicit promises in pending-human customer replies, not policy Q&A.

These diagnostics are writing suggestions. Only the author can assess intent.
"""
import re


TODO = re.compile(r'\{待办(?:@默认)?\}')
FIXED_REPLY = re.compile(r'(?:回复|回答|话术|告知)(?:话术)?\s*[：:]\s*([“‘"\'])')
DYNAMIC_REPLY = re.compile(r'回复|回答|告知|说明|解释|组织|安抚|等待|话术')
REMEDY = re.compile(
    r'退换(?:货)?|退货|换货|退款|补发|补寄|重发|赔偿|补偿|赔付|退差价|'
    r'退运费|退费|返款|返现|报销|退回(?:款项|费用|货款|资金)')
# Naming an existing request/progress as the object of inquiry is not granting it.
INQUIRY_SUFFIX = re.compile(r'^(?:的)?(?:进度|进展|情况|申请|诉求|需求|问题|记录|原因|结果|资料|凭证)')
REMEDY_ACTION = re.compile(
    r'(?:处理|办理|安排|提交|发起|申请|批准|同意|承诺|提供|支持|给)'
    r'(?:您|你|您的|你的|相关|售后|这笔|该笔|本次|一个|好|了|的)*$')
OUTCOME = re.compile(
    r'(?:申请|诉求|需求|问题|结果)[^。；;\n\[\]]{0,12}(?:已(?:经)?|会|将|可以|保证|一定|肯定)'
    r'[^。；;\n\[\]]{0,8}(?:通过|批准|同意|成功|解决|完成|到账)|'
    r'(?:已(?:经)?|保证|一定|肯定)[^。；;\n\[\]]{0,12}'
    r'(?:批准|审核通过|处理成功|办理成功|改址成功|修改成功|到账|发出|送到)|'
    r'(?:核实|确认)(?:后|完成后)[^。；;\n\[\]]{0,16}(?:到账|发出|送到|成功)|'
    r'(?:\d+(?:\.\d+)?\s*(?:元|块钱|%|％)|[一二三四五六七八九十百]+元)')
FREIGHT = re.compile(
    r'(?:运费|邮费|费用|差价)[^。；;\n\[\]]{0,18}(?:承担|负责|报销|'
    r'(?:我们|咱们|商家|店铺)[^。；;\n\[\]]{0,6}(?:出|付|支付))|'
    r'(?:我们|咱们|我这边|本店|店铺|商家)[^。；;\n\[\]]{0,12}(?:承担|负责|支付|出|付)'
    r'[^。；;\n\[\]]{0,12}(?:运费|邮费|费用|差价)|'
    r'免费|免邮|包邮|(?:不用|无需|不需要)(?:您|你|顾客)?(?:支付|付|出|承担)(?:运费|邮费|费用)')


class HandoffQualityError(ValueError):
    pass


def customer_wording(line):
    """Exclude customer-request conditions, retain every [sep] message."""
    fixed = FIXED_REPLY.search(line)
    if fixed:
        return line[fixed.end():]
    dynamic = DYNAMIC_REPLY.search(line)
    return line[dynamic.end():] if dynamic else line


def validate_handoff_wording(body, kind, handling):
    if handling == 'none':
        return
    lines = [(1, TODO.sub('', body))] if kind == 'qa' else [
        (number, customer_wording(line))
        for number, line in enumerate(body.splitlines(), 1) if TODO.search(line)]
    for number, wording in lines:
        risk = FREIGHT.search(wording) or OUTCOME.search(wording)
        if not risk:
            for remedy in REMEDY.finditer(wording):
                if (not INQUIRY_SUFFIX.match(wording[remedy.end():])
                        or REMEDY_ACTION.search(wording[:remedy.start()])):
                    risk = remedy
                    break
        if risk:
            raise HandoffQualityError(
                f'第{number}行待办话术含核实前的提前方案、费用或结果承诺“{risk.group()}”；'
                '只确认收到资料或诉求、请稍等、我帮您核实。'
                '核实后政策放在source_evidence/human_reason，不进入等待话术。')

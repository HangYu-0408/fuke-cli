"""4.4.5 通用问法、行业答复与复核经验。未包含店铺语料或客户数据。"""
from collections import Counter
import re

EMOJI_CODE = re.compile(r"#E(?:-[A-Za-z0-9_-]+|[A-Za-z0-9_-]+)", re.I)
PET_NAMES = re.compile(r"(?:亲亲|亲爱的|宝宝|宝子|宝贝|亲)[，,：:\s~～]*")
INTERNAL_LABEL = re.compile(r"(?:话术|回复)\s*\d+\s*[：:]")
ACTION_WORDS = re.compile(r"查看|核对|提交|申请|提供|上传|联系|等待|确认|修改|撤销|拒收|签收|补充|说明|反馈|处理|查询")
GENERIC_ONLY_REPLIES = {
    "该场景请转接新店已配置的对应服务流程或人工客服处理。",
    "您好，已收到您的问题；具体请以当前商品、订单页面及平台规则为准，如需帮助请联系店铺客服。",
}

PLATFORM_ALIASES = {
    "jd": "京东", "京东": "京东",
    "pdd": "拼多多", "拼多多": "拼多多",
    "dd": "抖音/抖店", "douyin": "抖音/抖店", "抖音": "抖音/抖店",
    "抖店": "抖音/抖店", "抖音/抖店": "抖音/抖店",
    "taobao": "淘宝/天猫", "tmall": "淘宝/天猫", "淘宝": "淘宝/天猫",
    "天猫": "淘宝/天猫", "淘宝/天猫": "淘宝/天猫",
    "ks": "快手", "快手": "快手",
    "wx": "微信/视频号", "微信": "微信/视频号", "视频号": "微信/视频号",
    "微信/视频号": "微信/视频号",
}

DETAIL_FIELDS = [
    "本次排名", "场景排名", "原类目平台排名", "知识库类型", "行业类目", "二级类目", "平台", "场景", "问题", "回复内容", "配置类型",
    "最高单店近7日咨询量", "汇总近7日咨询量", "出现次数", "来源客户数", "来源店铺数",
    "细分类目", "来源类型", "咨询意图", "聚合参考数", "聚合场景数", "生成方式", "质量评分", "风险等级", "风险类型",
    "待补充店铺资料", "独立复核状态", "独立复核问题", "建议处理", "新店使用前需确认",
]

AUDIT_HEADERS = [
    "序号", "知识库类型", "行业类目", "二级类目", "平台", "场景排名", "场景", "问题", "建议参考回复",
    "风险等级", "风险类型", "建议处理", "审核状态", "审核后答案", "细分类目", "来源类型",
    "待补充店铺资料", "独立复核状态", "独立复核问题",
]

TEMPLATE_HEADERS = [
    "序号", "分类", "场景", "常见问法", None, "问题场景", "问题",
    "答案（如有话术写话术/没有话术写流程）",
]

TEMPLATE_SHEET_NAMES = ["店铺", "商品", "活动"]
SECONDARY_TEMPLATE_HEADERS = [
    "分类", "场景", "常见问法", None, "问题场景",
    "答案（如有话术写话术/没有话术写流程）", "说明",
]

RISK_RULES = [
    ("联系方式", "高", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)(?:0\d{2,3}[- ]?\d{7,8}|(?:400|800)[- ]?\d{3}[- ]?\d{4})(?!\d)|https?://|www\.|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|微信|V信|vx|手机号|联系电话|QQ", re.I)),
    ("店铺或品牌专属名称", "高", re.compile(r"[\u4e00-\u9fffA-Za-z0-9]{2,24}(?:旗舰店|专卖店|专营店)")),
    ("客服称呼", "高", re.compile(r"客服小[\u4e00-\u9fff]{1,3}")),
    ("自定义Agent", "高", re.compile(r"\{自定义Agent\}|@[\w\u4e00-\u9fff-]{2,30}", re.I)),
    ("功效或绝对承诺", "高", re.compile(r"疗效|治疗|治愈|百分百|100%有效|绝对有效|保证有效|无条件赔付")),
    ("退货地址", "高", re.compile(r"退货地址|寄回地址|退回地址|(?:省|自治区).{0,12}(?:市|区|县)|[\u4e00-\u9fff]{2,10}(?:路|街|大道).{0,12}号")),
    ("运费险政策", "中", re.compile(r"运费险")),
    ("物流发货", "中", re.compile(r"发货|快递|包邮|运费|仓库|顺丰|圆通|中通|申通|韵达|极兔|邮政|德邦|京东物流")),
    ("退款售后", "中", re.compile(r"退货|退款|换货|仅退款|运费险|售后|赔付")),
    ("优惠赠品", "中", re.compile(r"赠品|优惠|满减|折扣|活动价|优惠券|红包")),
    ("商品事实", "中", re.compile(r"保质期|有效期|适用年龄|适合.*岁|库存|现货|材质|尺寸|成分|产地|功效")),
]

COURIERS = re.compile(r"顺丰|圆通|中通|申通|韵达|极兔|邮政|德邦|京东物流")
SHOP_NAMES = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]{2,24}(?:旗舰店|专卖店|专营店)")
PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
LANDLINE = re.compile(r"(?<!\d)(?:0\d{2,3}[- ]?\d{7,8}|(?:400|800)[- ]?\d{3}[- ]?\d{4})(?!\d)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL = re.compile(r"https?://[^\s，。；;】]+|www\.[^\s，。；;】]+", re.I)
CUSTOM_AGENT = re.compile(r"\{自定义Agent\}(?:@[^\s，。；;]+)?", re.I)
CUSTOMER_SERVICE_NAME = re.compile(r"客服小[\u4e00-\u9fff]{1,3}")
ADDRESS_LIKE = re.compile(r"(?:省|自治区).{0,12}(?:市|区|县)|[\u4e00-\u9fff]{2,10}(?:路|街|大道).{0,12}号")
PRODUCT_VALUE = re.compile(r"\d+(?:\.\d+)?\s*(?:mm|cm|m|kg|g|mg|ml|l|v|w|a|mah|gb|tb|hz|℃|度)", re.I)
UNRESOLVED_MARKERS = (
    "需由新店补充并确认", "待新店确认", "待确认", "新店Agent名称", "商品参数值",
    "店铺名称", "客服称呼", "地址待新店确认", "链接需由新店补充", "联系方式待确认", "请根据新店实际情况编写回复",
)

SOURCE_REPLY_EXCLUSION = re.compile(
    r"咱们家|我们家|本店|小店|我家|这款是|都是含|不含乳糖|支持试喝|支持试吃|不支持单卖|"
    r"不支持定制|不定时直播|售罄下架|符合.{0,8}(?:国家|安全)标准|有毒|毒死人|"
    r"(?:含有|采用|属于|具备|拥有).{0,18}(?:成分|配料|乳糖|蛋白|营养|功效|材质)",
    re.I,
)

INTENT_RULES = [
    ("转人工", re.compile(r"转人工|人工客服|真人客服|找人工")),
    ("发票", re.compile(r"发票|开票")),
    ("详情图片", re.compile(r"详情页.*(?:图片|图)|图片.*详情页|买家秀")),
    ("地区配送限制", re.compile(r"地区.*(?:不发货|不配送|不能发|无法配送)|(?:不发货|不配送|无法配送).{0,8}地区")),
    ("商品链接消息", re.compile(r"商品链接|商品详情页")),
    ("订单卡片消息", re.compile(r"订单卡片|收到订单")),
    ("图片消息", re.compile(r"收到.*图片|发送.*图片")),
    ("售后消息", re.compile(r"售后消息|收到工单|收到.*工单")),
    ("售后咨询", re.compile(r"售后服务|售后支持|怎么售后|咨询售后|售后.*(?:凭证|照片|信息|提供)")),
    ("说明请求", re.compile(r"看不懂|不理解|搞不明白|完全不懂|没明白")),
    ("明确时间请求", re.compile(r"确切的时间|具体时间|明确时间")),
    ("未送货上门", re.compile(r"没送货上门|未送货上门|不送货上门")),
    ("处理进度", re.compile(r"处理进度|处理到哪|怎么处理了|进度咨询")),
    ("查找帮助", re.compile(r"找不到|在哪里找|在哪找")),
    ("催客服回复", re.compile(r"已读不回|快回复|不理人|电脑回复|机器人回复|总是拿这一套")),
    ("要求人工核查", re.compile(r"你都不看|查一下|看一下订单|帮我查")),
    ("随货清单", re.compile(r"发货带清单|随货清单|装箱清单")),
    ("多包裹或多单号", re.compile(r"两个单号|多个单号|几个单号|多包裹|分成.*包裹")),
    ("物流通知异常", re.compile(r"到货.*通知|没有通知|没通知|超时.*通知|只收到.*通知")),
    ("物流停滞或催件", re.compile(r"物流.*(?:不动|没动|未更新|没更新|没有更新|一直没到)|快递.*(?:没到|未到|催|超时)|催(?:促)?快递|催件|(?:物流|快递|发货|派送).{0,6}加急|加急(?:快递|发货|派送)|派送.*没")),
    ("预计送达时间", re.compile(r"多久能到|多久可以到|多久收到|什么时候到|几天到货|预计送达")),
    ("发货前检查", re.compile(r"发货前.*(?:检查|检验|验货)|会检查吗")),
    ("拼团成团", re.compile(r"成团|拼团|有没有团")),
    ("发货时效", re.compile(r"多久发货|什么时候发货|何时发货|发货时间|催发货|还没发货")),
    ("拆分或合并发货", re.compile(r"分开(?:发货|邮寄)|拆分发货|一起发货|合并发货|分.{0,8}(?:包裹|快递)|两个包裹")),
    ("退货寄件方式", re.compile(r"退货.{0,10}(?:什么快递|快递不收|退不回|怎么寄)|寄回.{0,8}快递")),
    ("指定快递", re.compile(r"指定快递|发(?:什么|哪个|哪家|指定的?)快递|哪家快递|什么快递")),
    ("修改收货地址", re.compile(r"修改地址|换地址|地址(?:写错|错了)|收货地址")),
    ("拒收或物流拦截", re.compile(r"拒收|拦截快递|物流拦截")),
    ("少件漏发或空包", re.compile(r"少发|漏发|少件|空包|数量不对|只到|没收到.*件")),
    ("发货内容确认", re.compile(r"不要发错|别发错|注意.*发错|千万别发错")),
    ("使用安全异常", re.compile(r"异常发热|过热|冒烟|焦味|异味.{0,8}(?:怎么办|处理)|使用安全异常")),
    ("人为损坏与保修", re.compile(r"人为.{0,8}(?:损坏|摔坏|保修|维修)|摔坏.{0,8}(?:维修|处理|售后|保修|换新)|摔损.{0,8}(?:保修|换新|维修)")),
    ("功能故障排查", re.compile(r"(?:无法|不能|没法).{0,6}(?:充电|开机|连接|使用)|充不进|充不上|充电没反应|磁吸没反应|功能异常|故障排查")),
    ("破损漏液或错发", re.compile(r"破损|挤压|撕裂|摔坏|磕碰|漏液|胀包|胀罐|变形|发错|错发|货不对板|实物不符|与订单不符")),
    ("退货地址", re.compile(r"退货地址|退换货地址|换货地址|寄回地址|退回地址")),
    ("退款进度", re.compile(r"退款.*(?:多久|时间|到账|没到)|什么时候退款|多久退款")),
    ("差价争议", re.compile(r"差价.{0,10}(?:退|补|赔|保价|怎么|处理)|不退差价|退差价|补差价")),
    ("运费险", re.compile(r"运费险|退货包运费")),
    ("退换货申请", re.compile(r"退货|换货|退换|申请售后|仅退款")),
    ("优惠活动", re.compile(r"优惠券|优惠|便宜|差价|保价|满减|活动价|红包")),
    ("赠品", re.compile(r"赠品|赠送|礼品")),
    ("付款方式", re.compile(r"支付方式|怎么付款|如何付款|怎样付款|货到付款|微信支付|支付宝|信用卡支付|支付失败")),
    ("订单备注", re.compile(r"备注")),
    ("包装服务", re.compile(r"包装|礼袋|礼盒")),
    ("评价质疑", re.compile(r"评价.*差|评论.*差|你家评价|差评.*多")),
    ("评价或质量质疑", re.compile(r"质疑|品控|质量保障|质量相关|质量不好|商品质量")),
    ("投诉与不满", re.compile(r"投诉|生气|无语|差评|不满意|态度|呵呵")),
    ("感谢", re.compile(r"谢谢|感谢|辛苦了")),
    ("结束咨询", re.compile(r"再见|拜拜|算了|不用了|不需要了|下次再聊")),
    ("确认回应", re.compile(r"确认|好的|好哒|知道了|明白了|已申请|已下单|已付款|已经付款|收货了")),
    ("问候", re.compile(r"打招呼|你好|您好|在吗|有人吗")),
]

PLAYBOOKS = {
    "转人工": "可以的，麻烦您说一下需要处理的问题，并准备好相关订单信息，我帮您转给人工客服继续核实。",
    "发票": "发票申请和开票进度可以在订单页的开票入口查看。如果已经提交但长时间没有更新，麻烦您提供订单信息，我们帮您核实。",
    "详情图片": "您可以先查看商品详情页中的图片和说明。如果页面信息显示不完整，麻烦您把相关页面截图发来，我们帮您核实。",
    "地区配送限制": "部分地区可能会受仓库、承运范围或平台配送规则影响。您可以先在商品页选择收货地址，以页面显示的配送结果为准；如果仍无法下单，麻烦您提供收货地区，我们帮您核实。",
    "商品链接消息": "已收到您发送的商品链接。请直接说明想了解的问题，我会根据当前页面和订单情况为您核查。",
    "订单卡片消息": "订单信息已收到。请说明需要查询发货、物流还是售后问题，我会按对应流程协助处理。",
    "图片消息": "图片已收到。请再说明图片中需要处理的问题，并提供对应订单信息，客服会结合图片进一步核查。",
    "售后消息": "售后信息已收到。请通过订单售后页面补充问题说明和所需凭证，客服会按照当前进度继续处理。",
    "售后咨询": "如需售后服务，请从对应订单进入售后入口，选择实际问题并按页面提示提交信息；客服会根据订单状态协助处理。",
    "说明请求": "没关系，请告诉我具体是哪一步或哪项内容不清楚，我会按您的问题逐项说明。",
    "明确时间请求": "请说明需要确认的是发货、送达、退款还是售后时间，并提供对应订单信息，客服会根据当前进度核查。",
    "未送货上门": "抱歉给您带来不便。请先查看物流详情中的派送方式和联系信息；如配送状态与实际不符，请通过订单客服协助核查。",
    "处理进度": "请在订单售后详情中查看当前处理节点；如果页面长时间没有更新，请提供订单信息，客服会协助核查进度。",
    "查找帮助": "请说明您正在查找的是订单、物流、优惠还是售后入口，我会告诉您对应的查看路径。",
    "催客服回复": "抱歉让您久等了。请直接说明订单和具体问题，客服会根据当前信息尽快核查并回复。",
    "要求人工核查": "可以，请提供对应订单信息并说明需要核查的内容，客服会结合订单状态为您确认。",
    "随货清单": "是否随包裹提供清单，请以商品页面和订单说明为准；如有报销或核对需求，建议下单前联系店铺客服确认。",
    "多包裹或多单号": "同一订单可能因仓库或商品安排拆分为多个包裹。请在订单物流详情中分别查看各包裹单号和配送进度。",
    "物流通知异常": "抱歉给您带来困扰。请先在订单页查看最新物流记录；如果包裹已到站但没有收到通知，可以通过订单客服协助核查派送情况。",
    "物流停滞或催件": "抱歉让您久等了。请先查看订单页的最新物流记录；如果状态长时间没有更新，请通过订单客服提供订单信息，我们会协助核查。",
    "预计送达时间": "到货时间会受发货时间、收货地区和运输进度影响。发货后可以在订单页查看预计送达时间和最新物流记录。",
    "发货前检查": "发货前的检查方式以仓库实际流程为准。如果需要特别确认，建议在发货前联系订单客服；收到后如发现数量、包装或商品状态异常，请保留包装并通过订单售后入口提交凭证。",
    "拼团成团": "是否需要成团以及成团后的发货安排，请以当前活动页和订单状态为准；订单状态异常时可以联系平台或订单客服核查。",
    "发货时效": "订单会按照下单页面承诺的时效安排发出。您可以在订单详情中查看预计发货时间；超过承诺时效仍未发出时，请联系订单客服核查。",
    "拆分或合并发货": "是否拆分发货需要结合订单中的商品和仓库安排确认。请以订单中的包裹信息为准，客服也可以根据订单协助核查。",
    "指定快递": "承运方式会根据订单地址和仓库安排确定，请以发货后的物流信息为准；如有特殊配送需求，请在发货前联系订单客服确认。",
    "退货寄件方式": "请先从订单售后入口提交退货申请。审核通过后，按售后页面显示的寄回方式和物流要求操作；如果页面信息不清楚，可以联系订单客服帮您核实。",
    "修改收货地址": "请先在订单页查看是否仍可修改收货信息。订单进入发货流程后可能无法直接变更，建议尽快联系订单客服核查。",
    "拒收或物流拦截": "如需取消配送，请先在订单页申请售后或联系订单客服核查拦截状态；已经派送的包裹请按照平台提示处理，避免自行操作影响退款。",
    "少件漏发或空包": "抱歉给您带来不便。请核对包裹内商品和订单明细，并通过订单售后入口提交问题及包裹照片，客服会进一步核查处理。",
    "发货内容确认": "您可以先核对订单中的商品和数量。如果发现订单信息有误，建议在发货前尽快联系订单客服确认。",
    "使用安全异常": "如果电子产品出现异常发热、冒烟、焦味或其他安全异常，请立即停止使用并断开电源，不要继续充电或自行拆卸。保留商品和订单信息，再联系订单售后处理。",
    "人为损坏与保修": "人为损坏是否属于保修或维修范围，需要以商品保修说明和店铺售后规则为准。麻烦您提供订单信息、损坏情况和清晰照片，我们会帮您确认可处理的方式。",
    "功能故障排查": "如果商品出现无法充电、无法开机或其他功能异常，先暂停使用并核对连接方式和商品说明。仍无法恢复时，请保留故障视频和订单信息，再从订单售后入口提交，我们会帮您核实。",
    "破损漏液或错发": "抱歉影响您的使用。请暂时保留商品和包装，通过订单售后入口提交清晰照片及问题说明，客服会根据凭证核查处理。",
    "退货地址": "请先在订单中提交退货申请。审核通过后，请按照售后页面提供的寄回信息操作，不要自行寄往其他地址，以免影响后续处理。",
    "退款进度": "退款进度可以在订单售后详情中查看。平台审核或原支付渠道入账需要一定时间；超过页面显示的处理进度时，请联系订单客服核查。",
    "差价争议": "理解您对价格变化的关注。活动优惠和价保范围需要以付款时的页面及平台规则为准；如果订单页有价保或差价申请入口，您可以按提示提交，页面没有入口时可以联系订单客服帮您核实。",
    "退换货申请": "如需退款、退货或换货，请从对应订单进入售后入口提交申请，并按照页面提示补充原因和凭证，处理结果以平台审核为准。",
    "运费险": "是否享有退货运费保障以及具体额度，请以提交订单和售后申请时页面展示的规则为准。",
    "优惠活动": "当前可用优惠以商品页和结算页实际展示为准。建议下单前核对优惠券、活动条件和最终支付金额。",
    "赠品": "赠品需要以活动页面、订单明细和下单时的有效规则为准；如订单中已显示赠品但未收到，请通过订单客服核查。",
    "付款方式": "可用支付方式以提交订单时页面展示为准。遇到支付失败时，可以先检查订单状态后重新尝试或联系平台客服。",
    "订单备注": "请先在订单页查看是否可以填写或修改备注。订单进入处理流程后备注可能无法变更，建议及时联系订单客服确认。",
    "包装服务": "包装形式以商品页面和实际订单服务为准；如有礼袋、礼盒或特殊包装需求，请在下单前联系店铺客服确认。",
    "评价质疑": "能理解您会关注商品评价。麻烦您告诉我主要担心的是包装、质量、物流还是售后，我可以按具体问题说明；下单前也可以结合商品详情和近期评价判断。",
    "评价或质量质疑": "感谢您的反馈。您可以结合商品页面、近期评价和自身需求判断；如已收到商品并发现异常，请通过订单售后入口提交具体问题和凭证。",
    "投诉与不满": "很抱歉给您带来不好的体验。请说明具体订单和问题，我们会先核查情况，再按对应服务流程协助处理。",
    "感谢": "不客气，很高兴能帮到您。如还有其他问题，可以继续告诉我。",
    "结束咨询": "好的，感谢您的咨询。如后续还有问题，可以随时通过店铺客服联系我们。",
    "确认回应": "好的，信息已收到。后续如有进度变化，可以在订单页查看或继续联系客服。",
    "问候": "您好，很高兴为您服务。请问需要了解商品、订单、物流还是售后问题？",
}

CATEGORY_PLAYBOOK_OVERRIDES = {
    "食品饮品": {
        "破损漏液或错发": "如果收到的食品包装破损、漏液、胀包或与订单不符，先不要食用，并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
        "评价或质量质疑": "如果收到食品后发现包装破损、胀包、异味或其他异常，先不要食用，并保留商品和包装，再从订单售后入口提交照片和问题说明，我们会帮您核实。",
        "发货前检查": "食品发货前的核对方式以仓库实际流程为准。如果需要特别确认，可以在发货前联系订单客服；收到后如发现包装或商品状态异常，先不要食用并保留相关凭证。",
        "退换货申请": "食品是否支持退款、退货或换货，需要结合商品性质、订单状态和平台规则判断。您可以从相关订单进入售后入口，按页面提示提交原因和凭证，具体结果以平台审核为准。",
    },
    "生鲜食品": {
        "破损漏液或错发": "如果收到的生鲜商品出现破损、漏液、变质迹象或与订单不符，先不要食用，并尽快保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
        "评价或质量质疑": "如果生鲜商品到货后出现异味、变质迹象或包装异常，先不要食用，并尽快保留商品、包装和照片，再从订单售后入口提交问题，我们会帮您核实。",
    },
    "美妆个护": {
        "破损漏液或错发": "如果收到的商品破损、漏液或与订单不符，先暂停使用并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
        "评价或质量质疑": "如果使用前发现包装异常，或者使用后出现不适，先暂停使用并保留商品和包装，再从订单售后入口提交具体情况和照片，我们会帮您核实。",
    },
    "母婴用品": {
        "破损漏液或错发": "如果收到的母婴商品破损、漏液或与订单不符，先暂停使用并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
    "3C数码": {
        "破损漏液或错发": "如果收到的商品破损、无法正常开机或与订单不符，先停止使用并保留商品、配件、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
    "家用电器": {
        "破损漏液或错发": "如果收到的电器破损、无法正常使用或与订单不符，先停止使用并断开电源，保留商品、配件、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
    "服装服饰": {
        "破损漏液或错发": "如果收到的商品有破损、污渍、尺码款式不符或与订单不一致，先保留吊牌、包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
}

FOOD_FINE_CATEGORY_RULES = [
    ("生鲜冷链", re.compile(r"生鲜|冷链|冷冻|冷藏|鲜肉|海鲜|水果|蔬菜|冰鲜")),
    ("乳制品", re.compile(r"乳制品|牛奶|奶粉|酸奶|奶酪|奶片")),
    ("饮料冲调", re.compile(r"饮料|饮品|咖啡|茶饮|果汁|冲调|固体饮料|矿泉水")),
    ("粮油调味", re.compile(r"粮油|大米|面粉|食用油|调味|酱油|醋|酱料|调料")),
    ("休闲零食", re.compile(r"零食|饼干|糕点|坚果|糖果|巧克力|蜜饯|肉干|膨化")),
    ("保健食品", re.compile(r"保健食品|营养补充|维生素|益生菌|膳食补充")),
]

FOOD_FINE_PLAYBOOK_OVERRIDES = {
    "生鲜冷链": {
        "破损漏液或错发": "如果生鲜商品到货后出现破损、漏液、解冻或变质迹象，先不要食用，并尽快保留商品、温度状态、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
        "评价或质量质疑": "如果生鲜商品到货后出现异味、解冻、变质迹象或包装异常，先不要食用，并尽快保留商品、外包装和照片，再从订单售后入口提交问题，我们会帮您核实。",
    },
    "乳制品": {
        "破损漏液或错发": "如果乳制品包装出现破损、漏液、胀包或与订单不符，先不要食用，并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
    "饮料冲调": {
        "破损漏液或错发": "如果饮品包装出现破损、漏液、胀罐或与订单不符，先不要饮用，并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
    "粮油调味": {
        "破损漏液或错发": "如果粮油调味商品出现包装破损、渗漏或与订单不符，先不要食用，并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
    "休闲零食": {
        "破损漏液或错发": "如果零食包装出现破损、开封、受潮迹象或与订单不符，先不要食用，并保留商品、外包装和清晰照片，再从订单售后入口提交问题，我们会根据凭证帮您核实处理。",
    },
}

FACT_QUESTIONS = {
    "shipping_time": "店铺承诺的发货时效是多少？",
    "shipping_origin": "主要从哪里发货，是否存在多仓发货？",
    "courier_policy": "默认物流和指定快递规则是什么？",
    "shipping_insurance": "店铺是否提供运费险，适用规则是什么？",
    "return_process": "退货、换货和寄回流程是什么？",
    "refund_eta": "退款审核及原路到账预计需要多久？",
    "promotion_policy": "优惠、价保和差价处理规则是什么？",
    "gift_policy": "赠品发放及漏发处理规则是什么？",
    "invoice_policy": "店铺的发票申请入口和开票时效是什么？",
    "payment_policy": "店铺支持哪些付款方式？",
    "packaging_policy": "店铺是否提供礼盒、礼袋或特殊包装？",
    "warranty_policy": "人为损坏、故障维修和保修范围是什么？",
    "after_sales_route": "新店指定的售后或人工客服入口是什么？",
}

INTENT_FACT_KEYS = {
    "发货时效": ("shipping_time",),
    "明确时间请求": ("shipping_time",),
    "指定快递": ("courier_policy",),
    "退货寄件方式": ("return_process", "courier_policy"),
    "地区配送限制": ("shipping_origin", "courier_policy"),
    "拆分或合并发货": ("shipping_origin", "courier_policy"),
    "运费险": ("shipping_insurance",),
    "退货地址": ("return_process",),
    "退换货申请": ("return_process",),
    "拒收或物流拦截": ("return_process",),
    "退款进度": ("refund_eta",),
    "优惠活动": ("promotion_policy",),
    "差价争议": ("promotion_policy",),
    "赠品": ("gift_policy",),
    "发票": ("invoice_policy",),
    "付款方式": ("payment_policy",),
    "包装服务": ("packaging_policy",),
    "人为损坏与保修": ("warranty_policy",),
    "使用安全异常": ("after_sales_route",),
    "售后消息": ("after_sales_route",),
    "售后咨询": ("after_sales_route",),
    "少件漏发或空包": ("after_sales_route",),
    "破损漏液或错发": ("after_sales_route",),
}

FOOD_CUSTOM_SUPPLEMENTS = [
    ("食品包装异常", "【食品包装破损、漏液或胀包怎么办】"),
    ("食品质量异常", "【收到食品后发现质量不好或有异味怎么办】"),
    ("食品少件", "【收到食品后发现少件怎么办】"),
    ("食品错发", "【收到的食品与订单不符怎么办】"),
    ("食品退换货", "【食品申请退货或换货要怎么操作】"),
    ("食品售后凭证", "【食品售后需要提供哪些照片和信息】"),
    ("地区配送限制", "【食品订单显示当前地区无法配送怎么办】"),
    ("食品物流超时", "【食品物流长时间没有更新怎么办】"),
    ("食品发票", "【食品订单怎么申请发票】"),
    ("食品差价", "【食品下单后出现差价怎么处理】"),
    ("食品赠品", "【食品活动赠品没有收到怎么办】"),
    ("食品退货地址", "【食品退货的寄回信息在哪里查看】"),
]

THREE_C_CUSTOM_SUPPLEMENTS = [
    ("电子配件充电故障", "【电子配件无法充电或充电没反应怎么办】"),
    ("电子配件连接异常", "【电子配件无法连接或识别不了怎么办】"),
    ("电子配件功能异常", "【电子配件使用时出现功能异常怎么办】"),
    ("电子配件异常发热", "【电子配件使用时异常发热或有异味怎么办】"),
    ("电子配件外观破损", "【收到电子配件时外壳破损怎么办】"),
    ("电子配件少件", "【收到电子配件后发现少件怎么办】"),
    ("电子配件错发", "【收到的电子配件与订单不符怎么办】"),
    ("电子配件售后凭证", "【电子配件故障售后需要提供哪些视频和信息】"),
    ("电子配件人为损坏", "【电子配件人为摔坏后怎么申请维修】"),
    ("电子配件拆分包裹", "【电子配件订单为什么拆成多个包裹】"),
    ("电子配件物流异常", "【电子配件物流长时间没有更新怎么办】"),
    ("电子配件发票", "【电子配件订单怎么申请发票】"),
]

def number(value: str | int | None) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0

def sanitize_text(value: str) -> str:
    text = value or ""
    text = URL.sub("【链接需由新店补充】", text)
    text = PHONE.sub("【联系方式待确认】", text)
    text = LANDLINE.sub("【联系方式待确认】", text)
    text = EMAIL.sub("【联系方式待确认】", text)
    text = SHOP_NAMES.sub("【店铺名称】", text)
    text = CUSTOMER_SERVICE_NAME.sub("【客服称呼】", text)
    text = CUSTOM_AGENT.sub("人工服务", text)
    text = COURIERS.sub("【快递名称】", text)
    text = ADDRESS_LIKE.sub("【地址待新店确认】", text)
    text = PRODUCT_VALUE.sub("商品参数值", text)
    text = re.sub(r"从([^，。；;\n]{2,12})(?:仓库)?发货", "从【发货地】发货", text)
    return text

def clean_question(value: str) -> str:
    """Keep the bracket grammar while removing source noise and awkward placeholders."""
    text = sanitize_text(value or "")
    text = EMOJI_CODE.sub("", text)
    text = INTERNAL_LABEL.sub("", text)
    text = text.replace("【快递名称】", "指定快递")
    text = text.replace("【店铺名称】", "本店").replace("【客服称呼】", "客服")
    text = text.replace("【联系方式待确认】", "联系方式").replace("【地址待新店确认】", "退货地址")
    text = text.replace("【链接需由新店补充】", "相关链接").replace("【发货地】", "发货地")
    text = text.replace("发指定快递快递", "可以指定快递吗")
    text = text.replace("加钱发指定快递", "指定快递需要加钱吗")
    text = text.replace("发指定快递要加多少钱", "指定快递需要加多少钱")
    text = text.replace("不满息", "不满意").replace("堰疵", "瑕疵").replace("塅疵", "瑕疵")
    text = re.sub(r"(?i)xx时间", "什么时候", text)
    text = text.replace("什么时候可以退款吗", "什么时候可以退款")
    text = re.sub(r"(?i)xx个", "对应数量", text)
    text = re.sub(r"(?i)yy个", "实际数量", text)
    text = re.sub(r"\s+", "", text).strip("【】")
    variants = []
    for part in re.split(r"[/／]", text):
        part = part.strip(" ，,。；;：:")
        if part and part not in variants:
            variants.append(part)
    return "【" + "/".join(variants) + "】" if variants else "【其他咨询】"


def clean_reply_text(value: str, tone: str = "自然口语") -> str:
    """Normalize wording without inventing business facts."""
    text = value or ""
    text = EMOJI_CODE.sub("", text)
    text = text.replace("~", "").replace("～", "")
    text = INTERNAL_LABEL.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    text = PET_NAMES.sub("", text, count=1) if PET_NAMES.match(text) else text
    text = re.sub(r"([，。！？；])\1+", r"\1", text)
    text = re.sub(r"(?:哦|呢|哈|呀){2,}", lambda match: match.group(0)[0], text)
    pieces = [piece.strip() for piece in re.split(r"(?<=[。！？；])", text) if piece.strip()]
    deduped = []
    for piece in pieces:
        if piece not in deduped:
            deduped.append(piece)
    text = "".join(deduped)
    if tone == "自然口语":
        replacements = (
            ("已收到您发送的商品链接。", "您发来的商品链接收到了。"),
            ("订单信息已收到。", "订单信息收到啦。"),
            ("图片已收到。", "图片收到啦。"),
            ("好的，信息已收到。", "好的，收到啦。"),
            ("请再说明", "麻烦您再说一下"),
            ("请直接说明", "直接告诉我"),
            ("请保留", "先保留好"),
            ("并通过", "再通过"),
            ("请以发货后的物流信息为准", "发货后在订单里就能看到实际物流信息"),
            ("请以订单中的包裹信息为准", "可以在订单里查看具体包裹信息"),
            ("请以当前活动页和订单状态为准", "可以先看当前活动页和订单状态"),
            ("请以商品页面和订单说明为准", "可以先看商品页面和订单说明"),
            ("如需", "如果需要"),
            ("如有", "如果有"),
            ("请先", "您可以先"),
            ("请在", "可以在"),
            ("请说明", "麻烦您说一下"),
            ("请提供", "麻烦您提供"),
            ("请通过", "您可以通过"),
            ("您可以通过订单客服帮您核实", "可以联系订单客服，我们帮您核实"),
            ("按照页面提示", "按页面提示"),
            ("按照当前", "按当前"),
            ("对应订单", "相关订单"),
            ("客服会协助核查", "我们会帮您核实"),
            ("客服会进一步核查", "我们会继续帮您核实"),
            ("客服会根据", "我们会根据"),
            ("客服会结合", "我们会结合"),
            ("协助核查", "帮您核实"),
            ("进一步核查", "继续帮您核实"),
            ("核查处理", "核实并处理"),
            ("暂时保留", "先保留好"),
            ("我会按对应流程协助处理", "我来帮您处理"),
            ("处理结果以平台审核为准", "具体结果以平台审核为准"),
            ("需要继续处理时", "后续如果还需要处理"),
        )
        for source, target in replacements:
            text = text.replace(source, target)
        text = text.replace("您可以通过订单客服帮您核实", "可以联系订单客服，我们帮您核实")
    elif tone == "简洁专业":
        text = re.sub(r"^(?:您好|你好)[，,！!]*", "", text)
    elif tone == "亲和电商" and text and not text.startswith(("亲，", "您好", "你好")):
        text = "亲，" + text
    if text and text[-1] not in "。！？":
        text += "。"
    return text


def classify_intent(scene: str, question: str) -> str:
    content = f"{scene}\n{question}"
    for name, pattern in INTENT_RULES:
        if pattern.search(content):
            return name
    return "其他咨询"


def classify_row_intent(scene: str, question: str) -> str:
    """Prefer the customer's actual question over a noisy source scene label."""
    question_intent = classify_intent("", question)
    if question_intent != "其他咨询":
        return question_intent
    return classify_intent(scene, "")


def normalize_output_scene(scene: str, question: str, intent: str) -> str:
    """Replace vague or conflicting source labels with the resolved customer intent."""
    original = re.sub(r"\s+", "", sanitize_text(scene or "")).strip()
    scene_intent = classify_intent(original, "")
    question_intent = classify_intent("", question)
    if not original or scene_intent == "其他咨询" or (
        question_intent != "其他咨询" and scene_intent != question_intent
    ):
        return intent
    return original


def profile_fact(profile: dict[str, object], key: str) -> str:
    facts = profile.get("facts", {}) if isinstance(profile, dict) else {}
    value = facts.get(key, "") if isinstance(facts, dict) else ""
    text = str(value or "").strip()
    if not text:
        return ""
    return text


def resolve_fine_category(profile: dict[str, object], category: str) -> str:
    explicit = str(profile.get("fine_category") or "").strip()
    product_type = str(profile.get("product_type") or "").strip()
    if category not in {"食品饮品", "生鲜食品", "保健食品/用品"}:
        return explicit or product_type
    candidate = f"{explicit}\n{product_type}"
    for name, pattern in FOOD_FINE_CATEGORY_RULES:
        if explicit == name or pattern.search(candidate):
            return name
    if category == "生鲜食品":
        return "生鲜冷链"
    if category == "保健食品/用品":
        return "保健食品"
    return explicit or "食品通用"


def build_intent_reply(intent: str, profile: dict[str, object]) -> str:
    reply = PLAYBOOKS.get(intent, "")
    matched_category = str(profile.get("_matched_category") or profile.get("category") or "").strip()
    category_reply = CATEGORY_PLAYBOOK_OVERRIDES.get(matched_category, {}).get(intent, "")
    if category_reply:
        reply = category_reply
    fine_category = str(profile.get("_fine_category") or "").strip()
    fine_reply = FOOD_FINE_PLAYBOOK_OVERRIDES.get(fine_category, {}).get(intent, "")
    if fine_reply:
        reply = fine_reply
    if intent == "发货时效" and profile_fact(profile, "shipping_time"):
        timing = profile_fact(profile, "shipping_time").rstrip("。")
        if re.fullmatch(r"[\d一二三四五六七八九十两半.至到~～\-]+个?(?:工作日|小时|天|日|周)内?", timing):
            timing = f"订单通常会在{timing.removesuffix('内')}内安排发出"
        reply = f"{timing}。您可以在订单详情中查看进度。若已超过承诺时效仍未发出，请联系订单客服核查。"
    elif intent == "指定快递" and profile_fact(profile, "courier_policy"):
        reply = profile_fact(profile, "courier_policy")
    elif intent == "运费险" and profile_fact(profile, "shipping_insurance"):
        reply = profile_fact(profile, "shipping_insurance")
    elif intent in {"退货地址", "退换货申请"} and profile_fact(profile, "return_process"):
        reply = profile_fact(profile, "return_process")
    elif intent == "退款进度" and profile_fact(profile, "refund_eta"):
        reply = profile_fact(profile, "refund_eta")
    elif intent == "优惠活动" and profile_fact(profile, "promotion_policy"):
        reply = profile_fact(profile, "promotion_policy")
    elif intent == "赠品" and profile_fact(profile, "gift_policy"):
        reply = profile_fact(profile, "gift_policy")
    elif intent == "发票" and profile_fact(profile, "invoice_policy"):
        reply = profile_fact(profile, "invoice_policy")
    elif intent == "付款方式" and profile_fact(profile, "payment_policy"):
        reply = profile_fact(profile, "payment_policy")
    elif intent == "包装服务" and profile_fact(profile, "packaging_policy"):
        reply = profile_fact(profile, "packaging_policy")
    elif intent == "人为损坏与保修" and profile_fact(profile, "warranty_policy"):
        reply = profile_fact(profile, "warranty_policy")
    route = profile_fact(profile, "after_sales_route")
    if route and intent in {"售后消息", "少件漏发或空包", "破损漏液或错发", "投诉与不满"}:
        if "订单售后入口" in reply or "订单售后页面" in reply:
            reply = reply.replace("订单售后入口", route).replace("订单售后页面", route)
        else:
            reply = reply.rstrip("。") + f"；需要继续处理时，请通过{route}提交信息。"
    return reply


def is_generic_only(answer: str) -> bool:
    text = (answer or "").strip()
    return (
        text in GENERIC_ONLY_REPLIES
        or "具体请以当前商品、订单页面及平台规则为准" in text
        or "该场景请转接新店已配置的对应服务流程" in text
    )

def reply_quality_score(answer: str, intent: str) -> int:
    score = 100
    if not answer:
        return 0
    if any(marker in answer for marker in UNRESOLVED_MARKERS):
        score -= 50
    if is_generic_only(answer):
        score -= 35
    if len(answer) < 12:
        score -= 20
    if len(answer) > 240:
        score -= 10
    if intent not in {"感谢", "结束咨询", "确认回应", "问候", "商品链接消息"} and not ACTION_WORDS.search(answer):
        score -= 15
    if len(PET_NAMES.findall(answer)) > 1:
        score -= 10
    if intent == "其他咨询":
        score -= 15
    return max(score, 0)


def quality_summary(rows: list[dict[str, str]]) -> dict[str, object]:
    answers = [str(row.get("回复内容") or "").strip() for row in rows]
    counts = Counter(answers)
    total = len(answers)
    return {
        "rows": total,
        "unique_questions": len({row.get("问题", "") for row in rows}),
        "unique_answers": len(set(answers)),
        "blank_answers": sum(not answer for answer in answers),
        "unresolved_answers": sum(any(marker in answer for marker in UNRESOLVED_MARKERS) for answer in answers),
        "generic_only_answers": sum(is_generic_only(answer) for answer in answers),
        "largest_exact_duplicate_group": max(counts.values(), default=0),
        "largest_exact_duplicate_ratio": round(max(counts.values(), default=0) / total, 4) if total else 0,
        "average_quality_score": round(sum(number(row.get("质量评分")) for row in rows) / total, 1) if total else 0,
        "rows_below_quality_threshold": sum(number(row.get("质量评分")) < 80 for row in rows),
    }


def analyze_risk(question: str, reply: str) -> tuple[str, str, str]:
    content = f"{question}\n{reply}"
    found: list[str] = []
    level = "低"
    for risk_type, rule_level, pattern in RISK_RULES:
        if pattern.search(content):
            found.append(risk_type)
            if rule_level == "高":
                level = "高"
            elif level == "低":
                level = "中"
    if level == "高":
        advice = "核对专属信息和适用范围"
    elif level == "中":
        advice = "核对新店实际政策或商品事实后再通过"
    else:
        advice = "检查语气和适用范围后再通过"
    return level, "、".join(found) or "通用话术", advice


def row_score(row: dict[str, str]) -> tuple[int, int, int, int, int]:
    return (
        number(row.get("汇总近7日咨询量")),
        number(row.get("最高单店近7日咨询量")),
        number(row.get("来源客户数")),
        number(row.get("出现次数")),
        -number(row.get("类目平台排名")),
    )

def missing_fact_questions(intent: str, profile: dict[str, object]) -> list[str]:
    return [FACT_QUESTIONS[key] for key in INTENT_FACT_KEYS.get(intent, ()) if not profile_fact(profile, key)]


def independent_review(rows: list[dict[str, str]]) -> dict[str, object]:
    question_counts = Counter((row.get("知识库类型", ""), row.get("问题", "")) for row in rows)
    failed_rows = 0
    issue_counts: Counter[str] = Counter()
    for row in rows:
        issues: list[str] = []
        question = str(row.get("问题") or "")
        answer = str(row.get("回复内容") or "")
        scene = str(row.get("场景") or "")
        expected_intent = classify_row_intent(scene, question)
        if expected_intent != row.get("咨询意图"):
            issues.append("问题与答案意图不一致")
        question_intent = classify_intent("", question)
        scene_intent = classify_intent(scene, "")
        if question_intent != "其他咨询" and scene != question_intent and scene_intent != question_intent:
            issues.append("场景与问题意图不一致")
        if not answer or any(marker in answer for marker in UNRESOLVED_MARKERS):
            issues.append("答案为空或仍有占位符")
        if is_generic_only(answer):
            issues.append("答案为纯兜底话术")
        if number(row.get("质量评分")) < 80:
            issues.append("质量评分低于80")
        if PHONE.search(answer) or LANDLINE.search(answer) or EMAIL.search(answer) or URL.search(answer):
            issues.append("答案含联系方式或链接")
        if SOURCE_REPLY_EXCLUSION.search(answer):
            issues.append("答案疑似含源店或商品断言")
        if question_counts[(row.get("知识库类型", ""), question)] > 1:
            issues.append("问题完全重复")
        row["独立复核状态"] = "通过" if not issues else "不通过"
        row["独立复核问题"] = "、".join(issues)
        if issues:
            failed_rows += 1
            issue_counts.update(issues)
    return {
        "reviewed_rows": len(rows),
        "passed_rows": len(rows) - failed_rows,
        "failed_rows": failed_rows,
        "issue_counts": dict(issue_counts),
    }

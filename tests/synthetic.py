import zipfile
import posixpath
import xml.etree.ElementTree as ET

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

def fixture(goods=102):
    condition = {
        'id': 11, 'shop_id': 91, 'merchant_relation_type': 1,
        'relation_ids': list(range(1, goods + 1)), 'relation_sku_ids': [],
        'exclude_relation_ids': [], 'exclude_relation_sku_ids': [],
        'order_relation_type_list': [1, 2], 'sub_order_type_list': [15, 2, 1, 4],
        'timeliness_type': 0, 'timeliness_id': 0, 'step_order_status': 1,
        'csr_relation_type': 1, 'csr_type': 0, 'csr_ids': [],
        'auto_send_type': [1],
        'biz_kb_qa_content_v2s': [{'id': 100, 'shop_id': 91,
            'content': '【什么时候发货】{推理}\r\n1.第一步\r\n2.下一步{待办@默认}\n保留内部换行',
            'knowledge_type': 2, 'enabled': True}],
        'biz_kb_qa_contents': [],
    }
    return {
        'schema_version': 1,
        'config': {'shop_id': 91, 'shop_name': '示例旗舰店', 'platform': 'pdd',
                   'customer_id': 77, 'token': 'DO_NOT_STORE_SECRET'},
        'credentials': {'password': 'DO_NOT_STORE_SECRET'},
        'fetch_summary': {'calls': 2, 'password': 'DO_NOT_STORE_SECRET'},
        'catalog_meta': {'total': 1, 'pages': 1, 'is_v2': True},
        'scenes': [{'id': 9, 'title': '物流问题', 'biz_kb_qa_conditions': [condition]}],
        'products': [{'id': i, 'shop_id': 91, 'c_id': str(900000000000000000 + i)}
                     for i in range(1, goods + 1)],
        'categories': [], 'csr_types': [], 'csr_users': [],
        'verification': {'standard_contents': 1, 'snapshot_unchanged': True},
    }

def cells(path, sheet_name=None):
    with zipfile.ZipFile(path) as z:
        part = 'xl/worksheets/sheet1.xml'
        if sheet_name:
            workbook = ET.fromstring(z.read('xl/workbook.xml'))
            relation_id = next(s for s in workbook.find('m:sheets', NS)
                               if s.get('name') == sheet_name).get(
                                   '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
            target = next(r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
                          if r.get('Id') == relation_id)
            part = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
        doc = ET.fromstring(z.read(part))
        result = {}
        for c in doc.findall('.//m:sheetData/m:row/m:c', NS):
            if c.get('t') == 'inlineStr':
                result[c.get('r')] = ''.join(c.find('m:is', NS).itertext())
        return result

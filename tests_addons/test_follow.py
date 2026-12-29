import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fuke.addons import follow
from fuke.cli import main
from fuke.knowledge.common import ExportError


class API:
    shop = type("Shop", (), {"id": 8})

    def __init__(self, *args):
        self.rows = {}
        self.calls = []

    def call(self, method, path, *, query=None, body=None):
        self.calls.append((method, path, query, body))
        if path.endswith("/shopConfigTypes"):
            return [] if "v2followOrder" in path else [{"config_type_id":7, "config_type_name":"场景"}]
        if path.endswith("/list"):
            return {"list":list(self.rows.values()),"total":len(self.rows)}
        if method == "GET":
            return self.rows[int(path.split("/")[-1])]
        if method == "DELETE":
            self.rows.pop(query["id"])
            return {}
        key = body.get("id",len(self.rows)+1)
        self.rows[key] = {**body,"id":key}
        return {}


class Workflows(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.api = API()
        p = patch.object(follow, "Service", return_value=self.api)
        p.start()
        self.addCleanup(p.stop)

    def cli(self, *args, rc=0):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([*map(str,args),"--json"])
        self.assertEqual(code, rc, out.getvalue())
        return json.loads(out.getvalue())

    def create(self):
        f = self.dir/"上传.json"
        f.write_text(json.dumps([{"name":"首条", "config_type":7,"goods_ids":[808],
                   "contents":[{"round":1, "content":"您好"}, {"round":2,"content":"第二句"}]}]),encoding="utf8")
        result = self.cli("follow","upload","-f",f)
        self.assertEqual(result["follow_version"], "v1")
        self.assertEqual(result["items"][0]["status"], "verified")
        return f

    def test_round_trip(self):
        self.create()
        book = self.dir/"跟单.xlsx"
        self.cli("follow","export","-o",book)
        base = ("follow","edit","--task","1","--scene","7","--round","2","--text","新的第二句")
        self.cli(*base,"--preview")
        self.assertEqual(self.api.rows[1]["contents"][1]["content"],"第二句")
        self.cli(*base)
        self.assertEqual(self.api.rows[1]["contents"][1]["content"],"新的第二句")
        self.assertEqual(self.api.rows[1]["contents"][0]["content"],"您好")
        self.cli("follow","upload","-f",book)
        self.assertEqual(self.api.rows[1]["contents"][1]["content"],"第二句")
        self.assertEqual(self.api.rows[1]["goods_ids"],[808])
        self.cli("follow","delete","--task","1","--scene","7")
        self.assertFalse(self.api.rows)

    def test_foreign_task_and_partial(self):
        f=self.create()
        rows=json.loads(f.read_text(encoding="utf8"))
        f.write_text(json.dumps([{"id":23,"config_type":7},*rows]),encoding="utf8")
        result=self.cli("follow","upload","-f",f,rc=1)
        self.assertEqual(result["count"],1)
        self.assertEqual(len(result["errors"]),1)
        self.assertEqual(len(self.api.rows),1)

    def test_fallback(self):
        old=self.api.call
        def selected(method, path, **options):
            if "v2followOrder" in path:
                raise ExportError("旧环境")
            return old(method,path,**options)
        self.api.call=selected
        self.assertEqual(self.cli("follow","scenes")["follow_version"],"v1")

    def test_highlight(self):
        path=self.dir/"资料.json"
        path.write_text(json.dumps([{"标题":"AbC ABC", "别名":"abc"}]),encoding="utf8")
        result=self.cli("kb","find","abc",path,"--field","标题")
        self.assertEqual(result["occurrences"],2)
        self.assertEqual(result["items"][0]["高亮"],"【AbC】 【ABC】")

    def test_convert_offline(self):
        path=self.dir/"话术.csv"
        path.write_text("场景编号,任务名,轮次,话术\n1,一,1,欢迎光临",encoding="utf8")
        self.assertEqual(self.cli("follow","convert","-f",path)["items"][0]["name"],"一")
        self.assertFalse(self.api.calls)

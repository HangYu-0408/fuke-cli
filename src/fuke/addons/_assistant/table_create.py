"""Create, reuse, or check a shop table. Never replace existing rows."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
from time import sleep
from typing import Any

from .client import ERRORS, identifier
from .table_knowledge import snapshot_to_csv


class _Mismatch(Exception):
    """Only safe, value-free diagnostics may cross the boundary to the caller."""


def _require(ok: object, message: str) -> None:
    if not ok:
        raise _Mismatch(message)


_FIELDS = {"description": "列说明", "data_type": "数据类型", "unit": "单位"}


def _input(shop_id, data):
    _require(str(shop_id).isascii() and str(shop_id).isdigit() and int(shop_id) > 0,
             "请提供已核对的有效店铺编号。")
    _require(isinstance(data, Mapping), "请提供表名、表头和数据行。")
    _require(str(data.get("shop_id", shop_id)) == str(shop_id), "资料所属店铺与目标店铺不符。")
    name = data.get("name")
    _require(isinstance(name, str) and name.strip(), "请填写表名。")
    desc = data.get("description")
    _require(desc is None or isinstance(desc, str), "表格说明应为文本。")
    raw_headers = data.get("headers")
    _require(isinstance(raw_headers, list) and raw_headers, "请至少提供一列。")
    headers = []
    seen = set()
    for index, raw in enumerate(raw_headers, 1):
        item = {"header_name": raw} if isinstance(raw, str) else raw
        _require(isinstance(item, Mapping), f"第{index}列表头格式不正确。")
        label = item.get("header_name", item.get("name"))
        _require(isinstance(label, str) and label.strip(), f"请填写第{index}列名称。")
        label = label.strip()
        _require(label not in seen, f"第{index}列与前面的列重名，请改用唯一列名。")
        seen.add(label)
        header = {"header_name": label}
        for key, title in _FIELDS.items():
            if item.get(key) is not None:
                _require(isinstance(item[key], str), f"第{index}列的{title}应为文本。")
                header[key] = item[key]
        headers.append(header)
    rows = data.get("rows")
    _require(isinstance(rows, list), "请按行提供表格数据。")
    # snapshot_to_csv normalizes short/long rows. Reject them before that can lose data.
    for i, row in enumerate(rows, 1):
        _require(isinstance(row, list) and len(row) == len(headers),
                 f"第{i}行的列数应与表头一致，共{len(headers)}列。")
        for j, cell in enumerate(row, 1):
            _require(isinstance(cell, str), f"第{i}行第{j}列请使用文本，空值用空字符串。")
    return {"shop_id": int(shop_id), "name": name.strip(), "description": desc,
            "headers": headers, "rows": deepcopy(rows)}


def _id(item):
    key = identifier(item, "table_id")
    _require(key and key not in (".", "..") and not any(c in key for c in "/\\?#"),
             "表格编号缺失或无效，请重新读取列表。")
    return key


def _catalog(client, spec):
    tables = client.list_table_knowledge(spec["shop_id"])
    _require(isinstance(tables, list), "无法核实店铺表格目录。")
    found = []
    ids = set()
    for item in tables:
        if not isinstance(item, Mapping):
            continue
        key = identifier(item, "table_id")
        if key:
            ids.add(str(key))
        name = item.get("name") or item.get("table_name")
        if isinstance(name, str) and name.strip().casefold() == spec["name"].casefold():
            found.append(item)
    _require(len(found) <= 1, "有多张同名表，请先核对目标编号。")
    if not found:
        return ids, None
    item = found[0]
    _require(str(item.get("shop_id", spec["shop_id"])) == str(spec["shop_id"]), "同名表所属店铺不符或缺失。")
    _require((item.get("name") or item.get("table_name")) == spec["name"],
             "已有表名仅大小写或首尾空格不同，请先核对表名。")
    return ids, deepcopy(item)


def _rows(client, key, spec):
    # Read the raw values so automatic padding cannot hide a missing cell.
    expected = spec["rows"]
    page, position, size = 1, 0, 200
    while True:
        data = client.get_table_rows(key, page=page, page_size=size)
        batch = data.get("cell_data")
        _require(isinstance(batch, list) and int(data.get("page", page)) == page,
                 "返回的数据分页不完整，请重新读取。")
        count = data.get("count")
        if count is not None:
            count = int(count)
            _require(count == len(expected), f"数据行数不同，线上{count}行，目标{len(expected)}行。")
        for item in batch:
            _require(position < len(expected), "线上数据行数多于目标表。")
            cells = item.get("cell_value") if isinstance(item, dict) else item
            row = expected[position]
            _require(isinstance(cells, list) and len(cells) == len(row),
                     f"第{position + 1}行列数与目标表不一致。")
            for j, (value, wanted) in enumerate(zip(cells, row), 1):
                _require(("" if value is None else str(value)) == wanted,
                         f"第{position + 1}行第{j}列内容不一致。")
            position += 1
        if count == position or not batch or (count is None and len(batch) < int(data.get("page_size") or size)):
            break
        page += 1
    _require(position == len(expected), f"只核对到{position}行，目标{len(expected)}行。")


def _check_data(client, item, spec):
    actual = item.get("headers")
    _require(isinstance(actual, list) and len(actual) == len(spec["headers"]),
             f"表头列数不同，目标为{len(spec['headers'])}列。")
    for j, (base, desired) in enumerate(zip(actual, spec["headers"]), 1):
        label = base if isinstance(base, str) else base.get("header_name", base.get("name"))
        _require(label == desired["header_name"], f"第{j}列名称或顺序不同。")
    _rows(client, _id(item), spec)


def _metadata(item, spec):
    """Ignore unspecified metadata, compare explicit values without editing a pre-existing table."""
    merged, differences = [], []
    if spec["description"] is not None and (item.get("description") or "") != spec["description"]:
        differences.append("表格说明")
    for j, (base, desired) in enumerate(zip(item["headers"], spec["headers"]), 1):
        if isinstance(base, str):
            base = {"header_name": base}
        result = dict(base)
        for field, title in _FIELDS.items():
            if field in desired and (base.get(field) or "") != desired[field]:
                differences.append(f"第{j}列的{title}")
                result[field] = desired[field]
        merged.append(result)
    return merged, differences


def _read_after_write(client, spec, key=None, *, check_metadata=False):
    # Only reads may be retried, including when a previous write lost its response.
    reason = "列表中还未找到新表。"
    for delay in (0, .2, .5, 1):
        if delay:
            sleep(delay)
        try:
            _, item = _catalog(client, spec)
            if item is None:
                continue
            _require(not key or _id(item) == key, "回读到的同名表编号不一致。")
            _check_data(client, item, spec)
            if check_metadata:
                _, differences = _metadata(item, spec)
                _require(not differences, "尚未保存指定设置 " + "、".join(differences))
            return item
        except _Mismatch as exc:
            reason = str(exc)
        except ERRORS as exc:
            reason = f"暂时无法完整读取表格，{exc}。"
    raise _Mismatch(reason)


def create_table_verified(client, shop_id, snapshot, *, verify_only=False) -> dict[str, Any]:
    """With verify_only, only read the directory and paginated rows. Never issue a write."""
    result = {"status": "invalid_input", "verified": False, "id": "", "name": "",
              "row_count": 0, "column_count": 0}
    stage = "input"
    try:
        spec = _input(shop_id, snapshot)
        result.update(name=spec["name"], row_count=len(spec["rows"]), column_count=len(spec["headers"]))
        stage = "lookup"
        prior, item = _catalog(client, spec)
        if item:
            result["id"] = _id(item)
            _check_data(client, item, spec)
            _, differences = _metadata(item, spec)
            if differences:
                summary = "、".join(differences)
                result["metadata_differences"] = differences
                result["metadata_verified"] = False
                result["message"] = f"表名、表头与数据相同，{summary}与指定值不同，保留线上设置。"
            return {**result, "status": "verified" if verify_only else "reused", "verified": True}
        if verify_only:
            return {**result, "status": "missing", "message": "当前店铺未找到同名表，本次仅核对。"}

        stage = "input"
        content = snapshot_to_csv(spec)
        stage = "create"
        headers = [
            {"description": "", "data_type": "text", "unit": "", **h, "sort": i}
            for i, h in enumerate(spec["headers"], 1)
        ]
        fields = {"shop_id": spec["shop_id"], "table_name": spec["name"],
                  "description": spec["description"] or "", "headers": json.dumps(headers, ensure_ascii=False)}
        failure = ""
        try:
            response = client._multipart_request(
                "POST", "/tableKnowledge/create", fields=fields, file_field="table_file",
                filename="knowledge.csv", content=content, content_type="text/csv")
        except ERRORS as exc:
            result["write_error"] = str(exc)
            failure = str(exc) + "。"
            response = None
        key = _id(response) if isinstance(response, dict) and identifier(response, "table_id") else None
        if key:
            result["id"] = key
        try:
            saved = _read_after_write(client, spec, key)
        except _Mismatch as exc:
            raise _Mismatch(failure + str(exc)) from None
        _require(_id(saved) not in prior, "同名表编号已存在于创建前的目录。")
        result["id"] = _id(saved)
        if isinstance(response, dict):
            _require(str(response.get("shop_id", shop_id)) == str(shop_id)
                     and response.get("name", spec["name"]) == spec["name"], "创建回执与目标不一致。")
        desired, differences = _metadata(saved, spec)
        if differences:
            stage = "metadata"
            key = _id(saved)
            description = spec["description"] if spec["description"] is not None else saved.get("description", "")
            try:
                client.call("PUT", "/tableKnowledge/updateTableKnowledge/" + key,
                            body={"table_name": spec["name"], "description": description,
                                  "headers": desired})
            except ERRORS as exc:
                result["metadata_write_error"] = str(exc)
            final = _read_after_write(client, spec, key, check_metadata=True)
            _require((final.get("description") or "") == (description or ""), "表格说明未按预期保存。")
        return {**result, "status": "created", "verified": True}
    except (_Mismatch, *ERRORS) as exc:
        # Backend messages can contain shop data or full cell values. Do not pass them through.
        reason = str(exc) if isinstance(exc, (_Mismatch, RuntimeError)) else ""
        if stage == "input":
            message = reason or "请核对表名、表头和等宽的文本行。"
        elif stage == "lookup":
            if isinstance(exc, _Mismatch):
                result["status"] = "conflict"
                message = reason + "未写入，请核对现有表或改用其他表名。"
            else:
                result["status"] = "read_failed"
                message = reason or "无法核对现有表格，未写入。请检查权限和网络。"
        else:
            result["status"] = "unverified"
            message = reason + "请先回读目标店铺的表格和列设置，勿重复创建或覆盖。"
        return {**result, "message": message}

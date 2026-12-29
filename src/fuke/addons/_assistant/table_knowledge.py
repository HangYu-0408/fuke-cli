from __future__ import annotations

import csv
import hashlib
import io
import json
from copy import deepcopy
from typing import Any


Json = dict[str, Any]
def normalize_headers(value: Any) -> list[Json]:
    if not isinstance(value, list):
        return []
    result: list[Json] = []
    for item in value:
        if isinstance(item, dict):
            name = str(item.get("header_name") or item.get("name") or "").strip()
            description = str(item.get("description") or "")
        else:
            name = str(item).strip()
            description = ""
        result.append({**(item if isinstance(item, dict) else {}), "header_name": name, "description": description})
    return result


def normalize_rows(value: Any, width: int) -> list[list[str]]:
    if not isinstance(value, list):
        return []
    rows: list[list[str]] = []
    for item in value:
        source = item.get("cell_value") if isinstance(item, dict) else item
        if not isinstance(source, list):
            continue
        row = [str(cell if cell is not None else "") for cell in source]
        row.extend([""] * (width - len(row)))
        rows.append(row)
    return rows


def normalize_snapshot(value: Json) -> Json:
    headers = normalize_headers(value.get("headers"))
    return {
        "id": str(value.get("id") or value.get("table_id") or ""),
        "shop_id": int(value.get("shop_id") or 0),
        "name": str(value.get("name") or value.get("table_name") or "").strip(),
        "description": str(value.get("description") or ""),
        "headers": headers,
        "rows": normalize_rows(value.get("rows"), len(headers)),
        "updated_at": str(value.get("updated_at") or ""),
    }


def snapshot_sha(snapshot: Json) -> str:
    normalized = normalize_snapshot(snapshot)
    stable = {
        "id": normalized["id"],
        "shop_id": normalized["shop_id"],
        "name": normalized["name"],
        "description": normalized["description"],
        "headers": normalized["headers"],
        "rows": normalized["rows"],
    }
    encoded = json.dumps(stable, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def row_sha(row: list[str]) -> str:
    encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_snapshot(snapshot: Json) -> list[str]:
    value = normalize_snapshot(snapshot)
    headers = value["headers"]
    rows = value["rows"]
    errors: list[str] = []
    names = [item["header_name"] for item in headers]
    if not value["id"]:
        errors.append("缺少表格ID")
    if not value["shop_id"]:
        errors.append("缺少店铺ID")
    if not value["name"]:
        errors.append("表格名称不能为空")
    if not headers:
        errors.append("表格至少需要一列")
    if any(not name for name in names):
        errors.append("表头名称不能为空")
    if len(set(names)) != len(names):
        errors.append("表头名称不能重复")
    for row_index, row in enumerate(rows, 1):
        if len(row) != len(headers):
            errors.append(f"第{row_index}行列数与表头不一致")
            break

    return errors


def snapshot_to_csv(snapshot: Json) -> bytes:
    value = normalize_snapshot(snapshot)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow([item["header_name"] for item in value["headers"]])
    writer.writerows(value["rows"])
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def _where_matches(row: list[str], index: dict[str, int], where: Any) -> bool:
    if not isinstance(where, dict) or not where:
        raise ValueError("批量更新或删除必须提供非空 where 精确条件")
    for key, expected in where.items():
        if str(key) not in index:
            raise ValueError(f"where引用了不存在的列：{key}")
        if row[index[str(key)]] != str(expected if expected is not None else ""):
            return False
    return True


def _matched_positions(rows: list[list[str]], index: dict[str, int], raw: Json) -> list[int]:
    row_numbers = raw.get("row_numbers")
    if row_numbers is not None:
        if not isinstance(row_numbers, list) or not row_numbers:
            raise ValueError("row_numbers必须是非空数组")
        positions: list[int] = []
        for value in row_numbers:
            number = int(value)
            if number < 1 or number > len(rows):
                raise ValueError(f"行号超出当前表格范围：{number}")
            position = number - 1
            if position not in positions:
                positions.append(position)
        return positions
    return [position for position, row in enumerate(rows) if _where_matches(row, index, raw.get("where"))]


def apply_table_patch(snapshot: Json, patch: Json) -> tuple[Json, Json]:
    candidate = normalize_snapshot(deepcopy(snapshot))
    expected_id = str(patch.get("table_id") or "")
    if expected_id and expected_id != candidate["id"]:
        raise ValueError("修改方案与当前表格ID不一致")
    operations = patch.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("没有提供有效的表格修改操作")

    summary = {"operations": len(operations), "rows_added": 0, "rows_updated": 0, "rows_deleted": 0, "cells_replaced": 0, "columns_added": 0, "columns_deleted": 0, "columns_renamed": 0, "metadata_changed": 0}
    for operation_number, raw in enumerate(operations, 1):
        if not isinstance(raw, dict):
            raise ValueError("表格修改操作必须是JSON对象")
        op = str(raw.get("op") or "")
        headers = candidate["headers"]
        names = [item["header_name"] for item in headers]
        index = {name: position for position, name in enumerate(names)}

        if op == "set_table_name":
            candidate["name"] = str(raw.get("value") or "").strip()
            summary["metadata_changed"] += 1
        elif op == "set_table_description":
            candidate["description"] = str(raw.get("value") or "")
            summary["metadata_changed"] += 1
        elif op == "set_header_description":
            column = str(raw.get("column") or "")
            if column not in index:
                raise ValueError(f"找不到要修改描述的列：{column}")
            headers[index[column]]["description"] = str(raw.get("description") or "")
            summary["metadata_changed"] += 1
        elif op == "add_column":
            name = str(raw.get("name") or "").strip()
            if not name or name in index:
                raise ValueError(f"新增列名称无效或已存在：{name}")
            headers.append({"header_name": name, "description": str(raw.get("description") or "")})
            default = str(raw.get("default") if raw.get("default") is not None else "")
            for row in candidate["rows"]:
                row.append(default)
            summary["columns_added"] += 1
        elif op == "rename_column":
            old = str(raw.get("from") or "")
            new = str(raw.get("to") or "").strip()
            if old not in index or not new or (new in index and new != old):
                raise ValueError(f"列重命名无效：{old} → {new}")
            headers[index[old]]["header_name"] = new
            summary["columns_renamed"] += 1
        elif op == "delete_column":
            column = str(raw.get("name") or "")
            if column not in index:
                raise ValueError(f"找不到要删除的列：{column}")
            position = index[column]
            headers.pop(position)
            for row in candidate["rows"]:
                row.pop(position)
            summary["columns_deleted"] += 1
        elif op == "add_row":
            values = raw.get("values")
            if not isinstance(values, dict):
                raise ValueError("新增行必须提供 values 对象")
            unknown = [str(key) for key in values if str(key) not in index]
            if unknown:
                raise ValueError("新增行包含未知列：" + "、".join(unknown))
            candidate["rows"].append([str(values.get(name) if values.get(name) is not None else "") for name in names])
            summary["rows_added"] += 1
        elif op == "bulk_update_rows":
            updates = raw.get("updates")
            if not isinstance(updates, list) or not updates:
                raise ValueError(f"第{operation_number}个操作 bulk_update_rows.updates必须是非空数组")
            raw_constraints = raw.get("constraints") or []
            if not isinstance(raw_constraints, list):
                raise ValueError(f"第{operation_number}个操作 bulk_update_rows.constraints必须是数组")
            constraints: list[tuple[str, int]] = []
            for constraint in raw_constraints:
                if not isinstance(constraint, dict):
                    raise ValueError(f"第{operation_number}个操作 bulk_update_rows包含无效约束")
                column = str(constraint.get("column") or "")
                if column not in index:
                    raise ValueError(f"第{operation_number}个操作长度约束包含未知列：{column}")
                max_chars = int(constraint.get("max_chars") or 0)
                if max_chars < 1:
                    raise ValueError(f"第{operation_number}个操作{column}的max_chars必须大于0")
                constraints.append((column, max_chars))
            planned: list[tuple[int, Json]] = []
            seen_positions: set[int] = set()
            for update in updates:
                if not isinstance(update, dict):
                    raise ValueError(f"第{operation_number}个操作 bulk_update_rows包含无效更新项")
                number = int(update.get("row_number") or 0)
                if number < 1 or number > len(candidate["rows"]):
                    raise ValueError(f"第{operation_number}个操作行号超出当前表格范围：{number}")
                position = number - 1
                if position in seen_positions:
                    raise ValueError(f"第{operation_number}个操作重复更新第{number}行")
                expected_row_sha = str(update.get("expected_row_sha") or "")
                if expected_row_sha and expected_row_sha != row_sha(candidate["rows"][position]):
                    raise ValueError(f"第{operation_number}个操作第{number}行已变化，请重新读取后再修改")
                values = update.get("set")
                if not isinstance(values, dict) or not values:
                    raise ValueError(f"第{operation_number}个操作第{number}行必须提供非空 set 对象")
                unknown = [str(key) for key in values if str(key) not in index]
                if unknown:
                    raise ValueError(f"第{operation_number}个操作第{number}行包含未知列：" + "、".join(unknown))
                seen_positions.add(position)
                planned.append((position, values))
            projected_rows: list[tuple[int, list[str]]] = []
            constraint_errors: list[str] = []
            for position, values in planned:
                projected = list(candidate["rows"][position])
                for key, value in values.items():
                    projected[index[str(key)]] = str(value if value is not None else "")
                for column, max_chars in constraints:
                    proposed_value = projected[index[column]]
                    actual_chars = len(proposed_value)
                    if actual_chars > max_chars:
                        constraint_errors.append(
                            f"第{position + 1}行“{column}”超过{max_chars}个字符："
                            f"当前{actual_chars}个字符，还需减少{actual_chars - max_chars}个"
                        )
                projected_rows.append((position, projected))
            if len(constraint_errors) == 1:
                raise ValueError(f"第{operation_number}个操作{constraint_errors[0]}")
            if constraint_errors:
                raise ValueError(
                    f"第{operation_number}个操作有{len(constraint_errors)}处长度约束未通过："
                    + "；".join(constraint_errors)
                )
            for position, projected in projected_rows:
                candidate["rows"][position] = projected
            summary["rows_updated"] += len(planned)
        elif op in {"update_rows", "delete_rows"}:
            matches = _matched_positions(candidate["rows"], index, raw)
            if not matches:
                raise ValueError(f"{op}未命中任何行，请核对精确条件或行号")
            max_matches = int(raw.get("max_matches") or 0)
            if max_matches and len(matches) > max_matches:
                raise ValueError(f"操作命中{len(matches)}行，超过允许的{max_matches}行")
            if op == "update_rows":
                values = raw.get("set")
                if not isinstance(values, dict) or not values:
                    raise ValueError("更新行必须提供非空 set 对象")
                unknown = [str(key) for key in values if str(key) not in index]
                if unknown:
                    raise ValueError("更新行包含未知列：" + "、".join(unknown))
                for position in matches:
                    for key, value in values.items():
                        candidate["rows"][position][index[str(key)]] = str(value if value is not None else "")
                summary["rows_updated"] += len(matches)
            else:
                for position in sorted(matches, reverse=True):
                    candidate["rows"].pop(position)
                summary["rows_deleted"] += len(matches)
        elif op == "replace_text":
            find = str(raw.get("find") or "")
            if not find:
                raise ValueError("全文替换必须提供非空 find")
            replace = str(raw.get("replace") if raw.get("replace") is not None else "")
            requested_columns = raw.get("columns")
            if requested_columns is None:
                column_positions = list(range(len(names)))
            else:
                if not isinstance(requested_columns, list) or not requested_columns:
                    raise ValueError("replace_text.columns必须是非空列名数组")
                unknown = [str(column) for column in requested_columns if str(column) not in index]
                if unknown:
                    raise ValueError("全文替换包含未知列：" + "、".join(unknown))
                column_positions = list(dict.fromkeys(index[str(column)] for column in requested_columns))

            matches = [
                (row_position, column_position, candidate["rows"][row_position][column_position].count(find))
                for row_position in range(len(candidate["rows"]))
                for column_position in column_positions
                if find in candidate["rows"][row_position][column_position]
            ]
            occurrence_count = sum(count for _, _, count in matches)
            if not occurrence_count:
                raise ValueError(f"第{operation_number}个操作 replace_text未找到文本：{find}")
            max_matches = int(raw.get("max_matches") or 0)
            if max_matches and occurrence_count > max_matches:
                raise ValueError(f"全文替换命中{occurrence_count}处，超过允许的{max_matches}处")
            changed_rows = {row_position for row_position, _, _ in matches}
            for row_position, column_position, _ in matches:
                candidate["rows"][row_position][column_position] = candidate["rows"][row_position][column_position].replace(find, replace)
            summary["rows_updated"] += len(changed_rows)
            summary["cells_replaced"] += occurrence_count
        else:
            raise ValueError(f"不支持的表格修改操作：{op}")

    errors = validate_snapshot(candidate)
    if errors:
        raise ValueError("；".join(errors))
    return candidate, summary


def diff_snapshots(before: Json, after: Json) -> Json:
    left = normalize_snapshot(before)
    right = normalize_snapshot(after)
    left_headers = [item["header_name"] for item in left["headers"]]
    right_headers = [item["header_name"] for item in right["headers"]]
    changed_rows = sum(1 for a, b in zip(left["rows"], right["rows"]) if a != b)
    changed_rows += abs(len(left["rows"]) - len(right["rows"]))
    return {
        "changed": snapshot_sha(left) != snapshot_sha(right),
        "name_changed": left["name"] != right["name"],
        "description_changed": left["description"] != right["description"],
        "headers_changed": left["headers"] != right["headers"],
        "columns_before": len(left_headers),
        "columns_after": len(right_headers),
        "rows_before": len(left["rows"]),
        "rows_after": len(right["rows"]),
        "changed_row_positions": changed_rows,
        "added_columns": [name for name in right_headers if name not in left_headers],
        "removed_columns": [name for name in left_headers if name not in right_headers],
    }

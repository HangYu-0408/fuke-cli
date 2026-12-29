"""Field structure and detail conversion from the standalone Open Platform tool."""


def draft(sample_in, sample_out, attrs=None):
    """Include fields from every object in an array, leaving ambiguous types open."""
    if attrs is None:
        attrs = {}
    if not isinstance(sample_in, dict) or not isinstance(attrs, dict):
        raise ValueError("请求样例和属性映射请分别使用 JSON 对象。")
    responses = sample_out if isinstance(sample_out, list) else [sample_out]
    responses = [obj for obj in responses if obj is not None]
    if not responses or not all(isinstance(v, dict) for v in responses):
        raise ValueError("请提供带字段名的响应对象，或一组响应对象。")
    types = {str: "string", int: "integer", float: "number", bool: "boolean",
             dict: "object", list: "array"}

    def fields(objects, prefix, output):
        samples = {}
        for obj in objects:
            for key, value in obj.items():
                samples.setdefault(key, []).append(value)
        return [node(values, prefix + key, output, key) for key, values in samples.items()]

    def node(values, path, output, name=None):
        values = [v for v in values if v is not None]
        kinds = {types[type(v)] for v in values}
        kind = next(iter(kinds)) if len(kinds) == 1 else "待核实"
        if kinds == {"number", "integer"}:
            kind = "number"
        f = {"type": kind}
        if name is not None:
            f["name"] = name
        if output:
            f.update(description="", is_status_code=False)
        if kind == "object":
            f["children"] = fields(values, path + ".", output)
        elif kind == "array":
            f["items"] = node([v for group in values for v in group], path + "[]", output)
        elif not output:
            if path in attrs:
                f.update(source="attr", attr=attrs[path])
            else:
                f["source"] = "待填写"
        return f

    return dict(input_binding=fields([sample_in], "", False), test_values=sample_in,
                output_config=fields(responses, "", True), status_fields=[])


def is_openapi(item):
    """The current service returns mode 2. Older OpenAPI exports can omit mode."""
    if not isinstance(item, dict):
        return False
    mode = item.get("mode")
    if mode not in (None, ""):
        return str(mode).strip().casefold() in ("2", "openapi", "api")
    return "tools" not in item and not (item.get("fingerprint") and not item.get("http_method"))


def require_openapi(item):
    if not is_openapi(item):
        raise ValueError("仅支持 OpenAPI 连接，请核对连接类型和编号。")


def from_detail(detail, connection_id, for_test=False, *, reuse_values=False):
    """把福客连接详情还原为表单请求体。已存密钥按网页的 keep_existing 约定复用。"""
    require_openapi(detail)
    headers = []
    for h in detail.get("headers") or []:
        secret = h.get("sensitive", False)
        item = {"key": h["key"], "sensitive": secret}
        if secret and h.get("value_set", True):
            item["keep_existing"] = True
        elif reuse_values and not secret and h.get("value"):
            item["value"] = h["value"]
        elif not secret and h["key"].lower() in ("accept", "content-type"):
            item["value"] = h.get("value", "")
        else:
            item["value_env"] = "MERCHANT_HEADER_" + str(len(headers) + 1)
        headers.append(item)
    common = dict(url=detail["url"], headers=headers)
    methods = detail.get("methods") or []
    cfg = (methods[0].get("config") if methods else None) or {}
    common["http_method"] = detail.get("http_method") or "POST"
    for k, default in (("input_binding", []), ("test_values", {}),
                       ("output_config", []), ("status_fields", [])):
        value = detail.get(k)
        common[k] = value if value is not None else cfg.get(k, default)
    if for_test:
        connection_id = connection_id or detail.get("connection_id") or detail.get("id")
        if connection_id is not None:
            common["id"] = str(connection_id)
    else:
        common.update(name=detail["name"], scene_desc=detail.get("scene_desc", ""),
                      product=detail.get("product", 1))
    return common

"""商品正文、图文和视频链接。沿用会销版的双正文格式，不传输文件。"""
from copy import deepcopy
import hashlib
import html
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from ._goods_catalog import canonical_ids

IMAGE_HOST = "csr-pictures.oss-cn-hangzhou.aliyuncs.com"
VIDEO_HOST = "video5.pddpic.com"
INLINE_VIDEO = re.compile(r'<video src="([^"<>]+)" width="240" controls(?:\s*/>|\s*></video>)')
INLINE_IMAGE = re.compile(r'<img src="([^"<>]+)" width="120"\s*/>')

MARKER = re.compile(r"\{\{(?:image|video):[^{}]+\}\}")


def render_information(text):
    """Escape ordinary text while retaining formatted inline media."""
    pieces, position = [], 0
    matches = sorted([*INLINE_IMAGE.finditer(text), *INLINE_VIDEO.finditer(text)], key=lambda m: m.start())
    for match in matches:
        tag = match[0]
        if tag.startswith('<video') and tag.endswith('/>'):
            tag = tag[:-2] + '></video>'
        pieces.extend((html.escape(text[position:match.start()]), tag))
        position = match.end()
    pieces.append(html.escape(text[position:]))
    return "".join(pieces).replace("\n", "<br>")


def _preview_body(text):
    """Leave remote media as clickable links, without loading it when opening the file."""
    parts, offset = [], 0
    for match in sorted([*INLINE_IMAGE.finditer(text), *INLINE_VIDEO.finditer(text)], key=lambda m: m.start()):
        parts.append(html.escape(text[offset:match.start()]))
        url = html.unescape(match[1])
        try:
            _url(url)
        except ValueError:
            parts.append(html.escape(match[0]))
        else:
            label = "查看图片" if match[0].startswith("<img") else "查看视频"
            parts.append(f'<a href="{html.escape(url)}">{label}</a>')
        offset = match.end()
    parts.append(html.escape(text[offset:]))
    return "".join(parts)


def image_type(content):
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", "gif"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp", "webp"
    return "application/octet-stream", ""


def information_text(value, content_format="kv"):
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n")
    if not isinstance(value, dict):
        raise ValueError("information 需要正文或商品字段对象")
    if content_format == "product":
        blocks = []
        for title, fields in value.items():
            if not isinstance(fields, dict):
                raise ValueError(f"分类“{title}”下需要字段与取值")
            blocks.append(str(title).strip() + "\n" + information_text(fields))
        return "\n\n".join(blocks)
    lines = []
    for key, text in value.items():
        if isinstance(text, (dict, list)):
            text = json.dumps(text, ensure_ascii=False)
        elif text is None:
            text = ""
        parts = str(text).strip().replace("\r\n", "\n").replace("\r", "\n").split("\n")
        lines.append(f"{str(key).strip()}：{parts[0]}")
        lines.extend("  " + line for line in parts[1:])
    return "\n".join(lines)


def _url(url):
    if not isinstance(url, str):
        raise ValueError("缺少素材链接")
    parts = urlsplit(url)
    if parts.username is not None or parts.scheme not in ("https", "http") or not parts.hostname or any(c in url for c in '<>"\r\n'):
        raise ValueError("请提供完整的 HTTP(S) 素材地址")
    return parts


def _image(spec, folder, assets, manifest):
    source = spec.get("url")
    file_url = spec.get("file_url")
    if spec.get("path"):
        path = Path(spec["path"]).expanduser()
        if not path.is_absolute():
            path = folder / path
        path = path.resolve()
        spec["path"] = str(path)
        raw = path.read_bytes()
        mime, _ = image_type(raw)
        digest = hashlib.sha256(raw).hexdigest()
        asset = assets.setdefault(digest, {"sha256": digest, "size": len(raw), "content_type": mime,
                                           "path": str(path), "uses": 0})
        asset["uses"] += 1
        previous = manifest.get(digest) or {}
        if previous.get("status") == "verified" and previous.get("sha256", digest) == digest:
            file_url = file_url or previous.get("file_url")
        if file_url:
            asset["file_url"] = file_url
    elif source:
        parts = _url(source)
        if parts.hostname == IMAGE_HOST and parts.path.startswith("/knowledge/"):
            file_url = file_url or source
    elif not file_url:
        raise ValueError("缺少图片 path、url 或 file_url")
    if file_url:
        _url(file_url)
        return f'<img src="{html.escape(file_url, quote=True)}" width="120"/>'
    return None


def _expand(op, folder, assets, manifest, problems):
    replacements, pending, seen = {}, [], set()
    fields = ("information", "web_information")
    used = {m for field in fields for m in MARKER.findall(op.get(field, ""))}
    for kind in ("image", "video"):
        specs = op.pop(kind + "s", []) or []
        if not isinstance(specs, list):
            raise ValueError(f"{kind}s 应为数组")
        for spec in specs:
            if not isinstance(spec, dict):
                raise ValueError(f"{kind} 需要 marker 和素材来源")
            marker = spec.get("marker")
            if not isinstance(marker, str) or not marker.startswith("{{" + kind + ":") or not MARKER.fullmatch(marker):
                raise ValueError(f"请为 {kind} 提供对应的 marker")
            if marker in seen:
                raise ValueError(f"{marker} 对应多份素材")
            seen.add(marker)
            if marker not in used:
                problems.append(f"{marker} 在正文中没有对应位置")
                pending.append((kind, spec))
                continue
            try:
                if kind == "image":
                    tag = _image(spec, folder, assets, manifest)
                else:
                    url = spec.get("url")
                    _url(url)
                    tag = f'<video src="{html.escape(url, quote=True)}" width="240" controls/>'
            except (ValueError, OSError, TypeError) as exc:
                problems.append(f"{marker} {exc}")
                tag = None
            if tag:
                replacements[marker] = tag
            else:
                pending.append((kind, spec))
    for marker in sorted(used - seen):
        problems.append(f"{marker} 没有对应素材")
    for kind, spec in pending:
        op.setdefault(kind + "s", []).append(spec)
    for field in fields:
        if field not in op:
            continue
        for marker, tag in replacements.items():
            if field == "web_information" and tag.startswith("<video "):
                tag = tag[:-2] + "></video>"
            op[field] = op[field].replace(marker, tag)


def prepare(document, folder, manifest=None, platform=None, shop_id=None):
    operations = document.get("operations", [document]) if isinstance(document, dict) else document
    if not isinstance(operations, list):
        raise ValueError("请提供单个商品对象或 operations 数组")
    assets, prepared, errors, warnings, indexes = {}, [], [], [], []
    known = (manifest or {}).get("assets", {})
    if not isinstance(known, dict):
        raise ValueError("图片清单需按内容摘要提供 assets 对象")
    for index, original in enumerate(operations):
        problems, notices = [], []
        try:
            if not isinstance(original, dict):
                raise ValueError("商品应为对象")
            op = canonical_ids(deepcopy(original))
            for source, name in (("info", "information"), ("web_info", "web_information")):
                if source in op and name not in op:
                    op[name] = op.pop(source)
            if "information" in op:
                op["information"] = information_text(op["information"], op.get("format", "kv"))
                if "web_information" not in op:
                    op["web_information"] = render_information(op["information"])
            if not isinstance(op.get("web_information", ""), str):
                raise ValueError("web_information 需要文本")
            _expand(op, folder, assets, known, problems)
            text, web = op.get("information", ""), op.get("web_information", "")
            for pattern in (INLINE_IMAGE, INLINE_VIDEO):
                if pattern.findall(text) != pattern.findall(web):
                    notices.append("正文与展示正文的素材顺序或数量不同")
            for url in set(INLINE_VIDEO.findall(text) + INLINE_VIDEO.findall(web)):
                parts = _url(html.unescape(url))
                if (platform and platform not in ("pdd", "拼多多")) or parts.netloc != VIDEO_HOST or (
                        parts.scheme != "https" or not parts.path.lower().endswith(".mp4") or parts.query or parts.fragment):
                    notices.append("此视频平台或链接格式尚未在福客验证，已保留原链接")
            for url in set(INLINE_IMAGE.findall(text) + INLINE_IMAGE.findall(web)):
                parts = _url(html.unescape(url))
                match = re.match(r"/knowledge/s_(\d+)/", parts.path)
                if parts.hostname != IMAGE_HOST or not match:
                    notices.append("图片地址未识别为福客知识图片")
                elif shop_id is not None and match[1] != str(shop_id):
                    problems.append("知识图片地址中的店铺与商品目录不同")
            prepared.append(op)
            indexes.append(index)
        except (ValueError, TypeError, OSError) as exc:
            problems.append(str(exc))
        if problems:
            errors.append({"index": index, "error": "，".join(problems)})
        if notices:
            warnings.append({"index": index, "message": "，".join(dict.fromkeys(notices))})
    summary = {"operations": len(prepared), "unique_local_images": len(assets),
               "pending_images": sum(len(op.get("images", [])) for op in prepared),
               "images": sum(len(INLINE_IMAGE.findall(op.get("information", ""))) for op in prepared),
               "videos": sum(len(INLINE_VIDEO.findall(op.get("information", ""))) for op in prepared),
               "warnings": len(warnings), "errors": len(errors)}
    return {"operations": prepared, "assets": assets, "errors": errors, "warnings": warnings,
            "summary": summary}, indexes


def preview(operations):
    """Local view of the knowledge text. Render only our own markup."""
    parts = ['<!doctype html><meta charset="utf-8"><title>商品图文预览</title>',
             '<style>body{max-width:56rem;margin:2rem auto;font:16px/1.7 sans-serif}'
             'article{white-space:pre-wrap;overflow-wrap:anywhere}img{max-width:100%}</style>']
    for op in operations:
        name = str(op.get("name") or op.get("c_id") or op.get("id") or "商品资料")
        text = _preview_body(op.get("information", ""))
        for spec in op.get("images", []):
            if spec.get("path"):
                path = Path(spec["path"])
                if path.is_absolute() and path.is_file():
                    src = html.escape(path.as_uri())
                    text = text.replace(html.escape(spec["marker"]), f'<img src="{src}" width="240">')
            elif spec.get("url"):
                try:
                    _url(spec["url"])
                except ValueError:
                    continue
                link = f'<a href="{html.escape(spec["url"])}">查看原图</a>'
                text = text.replace(html.escape(spec["marker"]), link)
        parts.append(f"<h2>{html.escape(name)}</h2><article>{text}</article>")
    return "\n".join(parts)

"""知识图片上传。源图、存储上传和回读使用独立的无登录会话。"""
from concurrent.futures import Future
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import quote, urlunsplit
from urllib.request import Request, urlopen
from uuid import uuid4
import time
import re

from .._goods_init_cli import load, save
from .._goods_media import prepare, image_type, _url
from .shop import FAILURES, checked, context_matches, parallel


def checkpoint(path, document):
    if path:
        dest = Path(path).expanduser()
        tmp = dest.with_name("." + dest.name + "." + uuid4().hex + ".tmp")
        try:
            save(tmp, document)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)


def transfer(method, url, timeout, data=None, headers=None, limit=None):
    parts = _url(url)
    address = urlunsplit(parts._replace(path=quote(parts.path, safe="/%:@!$&'()*+,;=-._~")))
    try:
        request = Request(address, data=data, method=method, headers=headers or {})
        with urlopen(request, timeout=timeout) as response:
            content = response.read(limit + 1) if limit else response.read()
    except HTTPError as exc:
        raise ValueError(f"图片 {method} 返回 HTTP {exc.code}") from None
    except (HTTPException, OSError, ValueError) as exc:
        raise ValueError(f"图片 {method} 未完成（{type(exc).__name__}）") from None
    if limit and len(content) > limit:
        raise ValueError(f"图片超过本次指定的 {limit} 字节")
    return content


def file_address(url, shop_id):
    parts = _url(url)
    shop = re.search(r"/knowledge/s_(\d+)/", parts.path)
    if parts.query or parts.fragment or (shop and shop[1] != str(shop_id)):
        raise ValueError("回读地址含临时参数或店铺编号不同")
    return parts


def ticket_for(shop, mime, ext):
    key = f"knowledge/{time.time_ns()}_{uuid4().hex[:8]}.{ext}"
    response = shop.client._request("POST", "/oss/upload-token", body={
        "object_key": key, "content_type": mime, "shop_id": shop.shop.id})
    ticket = checked(response)
    if not isinstance(ticket, dict):
        raise ValueError("未返回上传地址")
    public = file_address(ticket.get("file_url"), shop.shop.id)
    signed = _url(ticket.get("upload_url"))
    if ((public.netloc, public.path) != (signed.netloc, signed.path)
            or ticket.get("object_key", public.path.lstrip("/")) != public.path.lstrip("/")):
        raise ValueError("上传和回读地址指向不同对象")
    headers = ticket.get("headers") or {"Content-Type": mime}
    media_type = next((v for k, v in headers.items() if k.lower() == "content-type"), mime)
    if media_type != mime or ticket.get("content_type", mime) != mime:
        raise ValueError("上传地址的图片类型与源文件不同")
    return ticket["file_url"], ticket["upload_url"], headers


def upload(shop, document, folder, args):
    path = args.image_manifest or (str(Path(args.out).with_suffix(".images.json")) if args.out else None)
    manifest = load(path) if path and Path(path).expanduser().is_file() else {}
    context_matches(shop.context, manifest.get("context") or {})
    manifest = {"context": shop.context, "assets": manifest.get("assets") or {}, "failed_images": []}
    media, indexes = prepare(document, folder, platform=shop.shop.platform, shop_id=shop.shop.id)
    invalid = {r["index"] for r in media["errors"]}
    tasks = [(i, spec) for i, op in zip(indexes, media["operations"]) if i not in invalid
             for spec in op.get("images", [])]
    lock, futures = Lock(), {}
    limit = args.max_image_bytes

    def store_one(content, digest, source):
        mime, ext = image_type(content)
        if not ext:
            raise ValueError("未识别为 PNG、JPEG、GIF 或 WebP 图片")
        asset = manifest["assets"].get(digest)
        reused = bool(asset)
        if not asset:
            public, signed, headers = ticket_for(shop, mime, ext)
            asset = dict(file_url=public, content_type=mime, sha256=digest, size=len(content),
                         status="pending", source_location=source)
            with lock:
                manifest["assets"][digest] = asset
                checkpoint(path, manifest)
            try:
                transfer("PUT", signed, shop.timeout, content, headers)
            except FAILURES as exc:
                with lock:
                    asset["write_response_error"] = type(exc).__name__
        try:
            file_address(asset["file_url"], shop.shop.id)
            readback = transfer("GET", asset["file_url"], shop.timeout, limit=limit)
            if sha256(readback).hexdigest() != digest:
                raise ValueError("图片回读内容和源文件不同")
        except FAILURES:
            with lock:
                asset["status"] = "unverified"
                checkpoint(path, manifest)
            raise
        with lock:
            asset["status"] = "verified"
            checkpoint(path, manifest)
        return asset["file_url"], reused

    def process(task):
        i, spec = task
        source = {"operation_index": i, "marker": spec["marker"]}
        try:
            if spec.get("path"):
                content = Path(spec["path"]).read_bytes()
                if limit and len(content) > limit:
                    raise ValueError(f"图片超过本次指定的 {limit} 字节")
            else:
                content = transfer("GET", spec["url"], shop.timeout, limit=limit)
            digest = sha256(content).hexdigest()
            with lock:
                owner = digest not in futures
                result = futures.setdefault(digest, Future())
            if owner:
                try:
                    result.set_result(store_one(content, digest, source))
                except Exception as exc:
                    result.set_exception(exc)
            url, reused = result.result()
            spec.clear()
            spec.update(marker=source["marker"], file_url=url)
            return None
        except FAILURES as exc:
            return {"index": i, "marker": source["marker"], "error": f"{source['marker']} {exc}"}

    failures = [issue for issue in parallel(process, tasks, args.image_workers) if issue]
    manifest["failed_images"] = failures
    media["errors"].extend(failures)
    invalid.update(r["index"] for r in failures)
    usable = [(i, op) for i, op in zip(indexes, media["operations"]) if i not in invalid]
    prepared, ok_indexes = prepare([op for _, op in usable], folder, platform=shop.shop.platform,
                                   shop_id=shop.shop.id)
    for item in prepared["errors"] + prepared["warnings"]:
        item["index"] = usable[item["index"]][0]
    prepared["errors"] += media["errors"]
    for item in media["warnings"]:
        if item not in prepared["warnings"]:
            prepared["warnings"].append(item)
    prepared.update(context=shop.context, assets=manifest["assets"])
    completed = [future.result() for future in futures.values() if not future.exception()]
    prepared["summary"].update(uploaded=sum(not reused for _, reused in completed),
                               reused=sum(reused for _, reused in completed),
                               errors=len(prepared["errors"]), warnings=len(prepared["warnings"]),
                               image_manifest=path)
    manifest["summary"] = prepared["summary"]
    if tasks or args.image_manifest:
        checkpoint(path, manifest)
    else:
        prepared["summary"].pop("image_manifest", None)
    return prepared, [usable[i][0] for i in ok_indexes]

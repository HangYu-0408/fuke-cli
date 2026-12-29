"""Local session secrets. Apple Keychain, Windows DPAPI or portable files."""
from __future__ import annotations

import base64
import ctypes as ct
import json
import os
import sys

from .knowledge.common import ExportError


def storage():
    default = {"darwin": "keychain", "win32": "dpapi"}.get(sys.platform, "file")
    return "file" if os.getenv("FUKE_STORE") == "file" else default


def _keychain(account, action, data=b""):
    security = ct.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    service, key = b"fuke.cli", account.encode()
    args = (None, len(service), service, len(key), key)
    item, buf, size = ct.c_void_p(), ct.c_void_p(), ct.c_uint32()
    find = security.SecKeychainFindGenericPassword
    refs = (ct.byref(size), ct.byref(buf)) if action == "get" else (None, None)
    code = find(*args, *refs, ct.byref(item))
    try:
        if code == -25300:  # errSecItemNotFound
            if action == "delete":
                return
            if action == "put":
                code = security.SecKeychainAddGenericPassword(*args, len(data), data, None)
        elif code == 0:
            if action == "get":
                return ct.string_at(buf, size.value)
            if action == "delete":
                code = security.SecKeychainItemDelete(item)
            else:
                code = security.SecKeychainItemModifyAttributesAndData(item, None, len(data), data)
        if code:
            raise ExportError(f"Mac 钥匙串无法访问福客登录记录（{code}）。请检查钥匙串状态。")
    finally:
        if buf:
            security.SecKeychainItemFreeContent(None, buf)
        if item:
            core.CFRelease(item)


def _windows(data, protect):
    class Blob(ct.Structure):
        _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]
    buf = ct.create_string_buffer(data)
    source = Blob(len(data), ct.cast(buf, ct.c_void_p))
    result = Blob()
    dll = ct.windll.crypt32
    transform = dll.CryptProtectData if protect else dll.CryptUnprotectData
    if not transform(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
        raise ExportError("Windows 无法访问福客登录资料，请核对当前系统账号。")
    try:
        return ct.string_at(result.data, result.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(result.data))


def pack(key, values):
    mode = storage()
    data = json.dumps(values, ensure_ascii=False).encode()
    if mode == "keychain":
        _keychain(key, "put", data)
        return {"storage": mode, "reference": key}
    if mode == "dpapi":
        return {"storage": mode, "encrypted": base64.b64encode(_windows(data, True)).decode()}
    return {"storage": mode, "local": values}


def unpack(key, record):
    if record.get("storage") == "keychain":
        return json.loads(_keychain(key, "get"))
    if record.get("storage") == "dpapi":
        return json.loads(_windows(base64.b64decode(record["encrypted"]), False))
    return record.get("local", {})


def discard(key, record):
    if record.get("storage") == "keychain":
        _keychain(key, "delete")

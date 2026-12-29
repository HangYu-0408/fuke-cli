"""Customer and staff authentication, including resumable verification."""
from __future__ import annotations

import base64
import getpass
from http.cookies import SimpleCookie
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, Request

from .knowledge.common import ExportError
from .knowledge.fuke_client import (AuthenticationError, FukeClient, NetworkError,
                                    _NoRedirect, _network_failure)

ADMIN_LOGIN = "/backend-auth/login"
CENTER_LOGIN = "/base/login"
CAPTCHA = "/aliyun-sms/captcha"
ADMIN_SMS = "/aliyun-sms/new_sendsms_v2"
CENTER_SMS = "/aliyun-sms/send"


def post(ctx, path, body, *, token=None, cookies=None):
    """Send a single request. The calling operation interprets verification codes."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["x-token"] = token
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    request = Request(ctx.url + path, data=json.dumps(body).encode(), headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=ctx.timeout) as response:
            result = json.load(response)
            if cookies is not None and hasattr(response, "headers"):
                for header in response.headers.get_all("Set-Cookie", ()):
                    cookies.update({k: v.value for k, v in SimpleCookie(header).items()})
    except HTTPError as error:
        if error.code in (401, 403):
            raise AuthenticationError(f"登录无效或没有访问权限（HTTP {error.code}）。") from None
        try:
            result = json.load(error)
            if not isinstance(result, dict) or not isinstance(result.get("data"), dict) or not result["data"].get("reason"):
                raise ValueError
            result["status_code"] = error.code
        except (ValueError, OSError):
            raise ExportError(f"福客请求未完成（HTTP {error.code}）。") from None
        finally:
            error.close()
    except (URLError, TimeoutError, OSError) as error:
        raise _network_failure(error, request) from None
    except ValueError:
        raise ExportError("福客响应无法读取，请核对服务地址和接口版本。") from None
    if not isinstance(result, dict) or not {"code", "status_code"}.intersection(result):
        raise ExportError("福客响应缺少业务状态。")
    return result


def error_code(response):
    return next((str(response[k]) for k in ("code", "status_code")
                 if k in response and str(response[k]) not in ("0", "200")), None)


def data_of(response):
    return response["data"] if isinstance(response.get("data"), dict) else {}


def checked(response, operation):
    code = error_code(response)
    if code in ("401", "403"):
        raise AuthenticationError("登录已失效或没有访问权限。")
    if code:
        number = f"（代码 {code}）" if code.isdecimal() else ""
        raise ExportError(f"{operation}未成功{number}，请核对输入与权限。")
    return data_of(response)


def read_inputs(ctx, args):
    fields = ("username", "password", "token", "captcha_id", "captcha", "sms_code")
    values = {}
    if args.credentials_stdin:
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        try:
            values = json.loads(stream.read())
            if not isinstance(values, dict):
                raise ValueError
        except ValueError:
            raise ExportError("标准输入需要提供登录信息 JSON 对象。") from None
        if "x-token" in values:
            values["token"] = values["x-token"]
        if "captchaId" in values:
            values["captcha_id"] = values["captchaId"]
    for key in fields:
        arg = getattr(args, key, None)
        if arg is not None:
            values[key] = arg
    # An explicit token identifies the session. Only an explicitly supplied
    # username may be used to cross-check it.
    if args.action != "login" or values.get("token"):
        return values
    username = str(values.get("username") or "").strip()
    inherited = os.getenv("FUKE_USERNAME", "").strip()
    if username and inherited and username != inherited:
        return values
    if not ctx.matches_login_environment():
        return values
    for key in fields:
        if key in values or (key == "token" and values.get("password")):
            continue
        env = os.getenv("FUKE_" + key.upper())
        if env:
            values[key] = env
    return values


def public(record):
    fields = ("profile", "role", "base_url", "username", "user_id", "parent_id",
              "shop_owner_id", "kind", "storage", "image_path", "verified")
    return {k: record[k] for k in fields if k in record}


def remember(ctx, username, token, user=None, *, imported=False):
    if not isinstance(token, str) or not token.strip():
        raise AuthenticationError("登录结果缺少有效会话。")
    user = user or {}
    uid = user.get("ID", user.get("id"))
    name = user.get("userName") or user.get("username")
    if name and username and name != username and ctx.role == "center":
        raise AuthenticationError("登录返回的账号与本次输入不一致。")
    details = {"username": name or username, "user_id": uid, "verified": not imported}
    if ctx.role == "center":
        client = FukeClient(ctx.url, timeout=ctx.timeout)
        login_user = {**user, "ID": uid} if uid else None
        identity = client.authenticate({"token": token, "username": username}, login_user=login_user)
        details.update(user_id=client.user_id, username=client.username or name or username,
                       parent_id=identity["parent_id"], shop_owner_id=identity["shop_owner_id"], verified=True)
    elif not uid and not imported:
        raise AuthenticationError("管理后台未返回员工身份。")
    ctx.save(token=token.strip(), **details)
    ctx.select()
    return {"status": "authenticated" if details["verified"] else "saved",
            **public(ctx.load(metadata=True))}


def challenge(ctx, state, kind, message, **extra):
    record = {"kind": kind, "username": state["username"]}
    if extra.get("image_path"):
        record["image_path"] = extra["image_path"]
    ctx.save(pending=state, **record)
    ctx.select()
    return {"status": "needs_input", **ctx.describe(), **record, **extra, "message": message}


def image_challenge(ctx, state, data=None, message=None):
    if data is None:
        response = post(ctx, CAPTCHA, {"phone": state["phone"], "scene": "admin_login"},
                        cookies=state["cookies"])
        data = checked(response, "获取验证码图片")
    identifier = data.get("captcha_id") or data.get("captchaId")
    image = data.get("image") or data.get("picPath") or data.get("captcha_image")
    if ctx.role == "admin" and (not identifier or not image):
        raise ExportError("管理后台没有返回有效的图片或验证码编号。")
    state["captcha_id"] = identifier
    extra = {}
    if image:
        try:
            content = base64.b64decode(image.split(",")[-1])
        except (ValueError, AttributeError):
            raise ExportError("无法读取验证码图片。") from None
        path = ctx.path.with_suffix(".png")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(content)
        extra["image_path"] = str(path)
    if "expires_in" in data:
        extra["expires_in"] = data["expires_in"]
    return challenge(ctx, state, "image_captcha", message or (
        "请用 auth continue --captcha 提交图片中的字符。" if image else
        "服务要求验证码，请用 auth continue 提供 --captcha 和对应的 --captcha-id。"), **extra)


def sms_challenge(ctx, state, *, sent=False, message=None, retry=None):
    phone = state.get("phone", "")
    masked = phone[:3] + "****" + phone[-4:] if len(phone) > 7 else "绑定手机"
    return challenge(ctx, state, "sms_code", message or "请用 auth continue --sms-code 提交短信验证码。",
                     sms_sent=sent, masked_phone=masked, retry_after_seconds=retry)


def send_sms(ctx, state, captcha=None):
    phone = state.get("phone")
    if not phone:
        return sms_challenge(ctx, state, message="没有收到绑定手机信息。如已有短信，可直接提交验证码。")
    if ctx.role == "admin":
        body = {"mobile": phone, "send_type": "admin_login",
                "captcha_id": state.get("captcha_id"), "captcha_code": captcha}
        path = ADMIN_SMS
    else:
        path, body = CENTER_SMS, {"phone": phone}
    try:
        response = post(ctx, path, body, cookies=state["cookies"])
    except NetworkError:
        return sms_challenge(ctx, state, message="短信发送结果待核实，请查看手机。可用 --resend 重发。")
    data = data_of(response)
    reason = str(data.get("reason") or "")
    if ctx.role == "admin" and reason in ("CAPTCHA_INVALID", "CAPTCHA_EXPIRED", "CAPTCHA_REQUIRED"):
        return image_challenge(ctx, state, message="图片验证码无效或已过期，请查看新图片。")
    if reason.startswith("SMS_"):
        return sms_challenge(ctx, state, message="服务端暂不允许重发，请检查已收到的短信。",
                             retry=data.get("retry_after"))
    checked(response, "发送短信")
    return sms_challenge(ctx, state, sent=True, retry=data.get("retry_after"))


def login(ctx, args):
    values = read_inputs(ctx, args)
    continuing = args.action == "continue"
    if continuing:
        record = ctx.load()
        state = record.get("pending")
        if not state:
            raise ExportError("此身份在所选环境没有待继续的验证。")
        if values.get("username") and values["username"] != state["username"]:
            raise ExportError("账号与待验证身份不同，请使用 auth login 登录该账号。")
        if values.get("password"):
            state["password"] = values["password"]
    else:
        username = str(values.get("username") or "").strip()
        if values.get("token"):
            return remember(ctx, username, values["token"], imported=True)
        if not values.get("password"):
            saved = ctx.remembered()
            if saved and (not username or saved.get("username") == username):
                username = saved["username"]
                values["password"] = saved["password"]
        if not username and sys.stdin.isatty():
            print("账号 ", file=sys.stderr, end="", flush=True)
            username = input().strip()
        password = values.get("password")
        if username and not password and sys.stdin.isatty():
            password = getpass.getpass("密码 ")
        if not username or not password:
            raise ExportError("请提供账号与密码，或已有的登录令牌。")
        state = {"username": username, "password": password, "cookies": {}, "remember": getattr(args, "remember", False),
                 "fingerprint": ctx.device(username)}
    captcha = values.get("captcha")
    sms = values.get("sms_code")
    if values.get("captcha_id"):
        state["captcha_id"] = values["captcha_id"]
    admin = ctx.role == "admin"
    if continuing:
        if admin and (args.refresh or args.resend):
            return image_challenge(ctx, state)
        if args.resend:
            return send_sms(ctx, state)
        if admin and captcha and not sms:
            return send_sms(ctx, state, captcha)
        if not sms and not captcha:
            return {"status": "needs_input", **public(record)}
    body = {k: state[k] for k in ("username", "password", "fingerprint")}
    body["type"] = 1
    if sms:
        body["code"] = str(sms)
    if not admin:
        body.update(captcha=captcha or sms or "captcha", captchaId=state.get("captcha_id") or "captchaId")
        if sms:
            body.update(state.get("fields", {}))
            body.update(smsCode=str(sms), verifyCode=str(sms))
    response = post(ctx, ADMIN_LOGIN if admin else CENTER_LOGIN, body, cookies=state["cookies"])
    data = data_of(response)
    code = error_code(response)
    msg = str(response.get("msg") or response.get("message") or "")
    if ("10005" in (str(response.get("code")), str(response.get("status_code"))) or
            any(data.get(k) for k in ("need_sms_verify", "sms_required", "need_sms", "needSms"))
            or (code and "短信验证码" in msg)):
        if sms:
            return sms_challenge(ctx, state, message="短信验证未通过，请核对验证码。")
        state["phone"] = str(data.get("phone") or "")
        if admin:
            if not state["phone"]:
                raise ExportError("管理后台未返回绑定手机，未发送短信。")
            return image_challenge(ctx, state)
        state["fields"] = {k: data[k] for k in ("challenge_id", "challengeId", "device_id",
                             "verifyId", "verify_id", "phone", "requestId", "request_id") if data.get(k)}
        state["captcha_id"] = next((data.get(k) for k in ("captcha_id", "captchaId", "challengeId",
            "challenge_id", "verifyId", "verify_id", "device_id") if data.get(k)), None)
        if data.get("sms_sent") or "已发送" in msg:
            return sms_challenge(ctx, state, sent=True)
        return send_sms(ctx, state)
    if code and not admin and not sms and ("验证码" in msg or "captcha" in msg.lower() or data.get("captchaId")):
        return image_challenge(ctx, state, data)
    if code:
        raise AuthenticationError("登录未通过，请核对账号、密码或验证码。" + (f"服务代码 {code}" if code.isdigit() else ""))
    if admin and (data.get("login_record") or {}).get("sms_verified") is False:
        return sms_challenge(ctx, state, message="后台尚未确认短信验证。")
    result = remember(ctx, state["username"], data.get("token"), data.get("user"))
    if state.get("remember"):
        ctx.remember_login(state["username"], state["password"])
        result["remembered"] = True
    return result

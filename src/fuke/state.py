"""Named environments, profiles and local state. No network calls on import."""
from __future__ import annotations

from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .knowledge.common import ExportError
from . import secrets

DEFAULT_PREFIX = "www1"
DEFAULT_PATH = "/csrc/api/v1"


def api_url(value=DEFAULT_PREFIX, version=None):
    """A prefix, host or full API root. A custom path is part of the identity."""
    value = str(value).strip().rstrip("/")
    if re.fullmatch(r"[\w-]+", value) and value != "localhost":
        value += ".zhihuige.cc"
    if "://" not in value:
        value = "https://" + value
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ExportError("服务地址或端口无法识别。") from None
    if (parts.scheme not in ("https", "http") or not host or parts.username is not None
            or parts.query or parts.fragment or "\\" in value or any(c.isspace() for c in value)):
        raise ExportError("请使用服务前缀、域名或完整的 HTTP(S) 接口根地址。")
    host = f"[{host}]" if ":" in host else host.encode("idna").decode()
    if port is not None and port != (443 if parts.scheme == "https" else 80):
        host += f":{port}"
    path = parts.path.rstrip("/") or DEFAULT_PATH
    if version:
        version = str(version).strip("/")
        if version.isdigit():
            version = "v" + version
        path = re.sub(r"/v[0-9][^/]*$", "", path) + "/" + version
    return f"{parts.scheme}://{host}{path}"


def load_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        raise ExportError(f"无法读取本机记录 {path}。") from None


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
            tmp = Path(f.name)
            json.dump(obj, f, ensure_ascii=False, indent=2)
        tmp.replace(path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def digest(*keys):
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False).encode()).hexdigest()


class Context:
    """A profile remembers its last environment and role. Overrides stay local."""
    def __init__(self, args):
        self.home = Path(args.home or os.getenv("FUKE_HOME") or "~/.fuke").expanduser().resolve()
        self.settings_path = self.home / "settings.json"
        self.settings = load_json(self.settings_path, {})
        self.envs = self.settings.setdefault("environments", {})
        self.profiles = self.settings.setdefault("profiles", {})
        self.name = args.profile or os.getenv("FUKE_PROFILE") or self.settings.get("current", "default")
        profile = self.profiles.get(self.name, {})
        self.role = args.role or profile.get("role", "center")
        self.default_env = (os.getenv("FUKE_BASE_URL") or os.getenv("FUKE_ENV")
                            or os.getenv("FUKE_BACKEND_URL") or os.getenv("FUKE_ORIGIN")
                            or self.settings.get("environment") or profile.get("env"))
        self.default_version = os.getenv("FUKE_API_VERSION")
        self.env = args.base_url or args.env or self.default_env or DEFAULT_PREFIX
        self.version = args.api_version or self.default_version
        self.timeout = args.timeout

    def resolve_url(self, env, version=None):
        return api_url(self.envs.get(env, env), version)

    # Clearing or replacing a broken default does not require accessing that service.
    @cached_property
    def url(self):
        return self.resolve_url(self.env, self.version)

    @cached_property
    def key(self):
        return digest(self.url, self.role, self.name)

    @cached_property
    def path(self):
        return self.home / "sessions" / (self.key + ".json")

    def matches_login_environment(self):
        profile = os.getenv("FUKE_PROFILE")
        if profile and profile != self.name:
            return False
        # With no binding, a caller may supply credentials for the requested URL directly.
        if not self.default_env and not self.default_version:
            return True
        try:
            default = self.resolve_url(self.default_env or self.env, self.default_version)
        except ExportError:
            return False
        return self.url == default

    def save_settings(self):
        save_json(self.settings_path, self.settings)

    def select(self):
        self.settings["current"] = self.name
        # Follow a named environment if its address is edited later. Session
        # lookup still uses the actual URL, so a moved alias cannot reuse it.
        env = self.env if self.env in self.envs and not self.version else self.url
        self.profiles[self.name] = {"role": self.role, "env": env}
        self.save_settings()

    def describe(self):
        return {"profile": self.name, "role": self.role, "base_url": self.url}

    @property
    def secret_key(self):
        return digest(str(self.home), self.key)

    @property
    def login_path(self):
        return self.home / "logins" / (self.key + ".json")

    def remembered(self):
        entry = load_json(self.login_path, {})
        return secrets.unpack("login-" + self.secret_key, entry) if entry else {}

    def remember_login(self, username, password):
        key = "login-" + self.secret_key
        old = load_json(self.login_path, {})
        packed = secrets.pack(key, {"username": username, "password": password})
        save_json(self.login_path, packed)
        if old.get("storage") != packed["storage"]:
            secrets.discard(key, old)

    def forget_login(self):
        secrets.discard("login-" + self.secret_key, load_json(self.login_path, {}))
        self.login_path.unlink(missing_ok=True)
        # A verification can outlive the choice to remember the password.
        record = self.load()
        if record.get("pending", {}).pop("remember", False):
            self.save(pending=record["pending"], **{k:record[k] for k in ("kind","username","image_path") if k in record})

    def clear(self):
        secrets.discard(self.secret_key, load_json(self.path, {}))
        self.path.unlink(missing_ok=True)
        self.path.with_suffix(".png").unlink(missing_ok=True)

    def load(self, *, required=False, metadata=False):
        record = load_json(self.path, {})
        if record and any(record.get(k) != v for k, v in self.describe().items()):
            raise ExportError("本地记录与所选环境或身份不一致。")
        if record and not metadata:
            record.update(secrets.unpack(self.secret_key, record))
        if required and not record.get("token"):
            raise ExportError("此环境与身份尚未登录。可用 auth list 查看已有登录。")
        return record

    def save(self, **record):
        old = load_json(self.path, {})
        private = {k: record.pop(k) for k in ("token", "pending") if k in record}
        packed = secrets.pack(self.secret_key, private)
        save_json(self.path, {**record, **self.describe(), **packed})
        if old.get("storage") != packed["storage"]:
            secrets.discard(self.secret_key, old)
        if "pending" not in private:
            self.path.with_suffix(".png").unlink(missing_ok=True)

    def device(self, account):
        path = self.home / "devices" / (digest(self.url, self.role, account) + ".json")
        state = load_json(path)
        if not state:
            import uuid
            state = {"device_id": str(uuid.uuid4())}
            save_json(path, state)
        return state["device_id"]

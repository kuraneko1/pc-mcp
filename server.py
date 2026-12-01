#!/usr/bin/env python3
"""Personal PC-control MCP server with OAuth 2.1 auth.

Full shell command execution plus file, process and desktop tools, running
as the owner's user on the host. Exposed only via Tailscale Funnel. The
OAuth authorize endpoint is gated by a password login (argon2 hash in
login.hash; plaintext kept in login-password.txt, chmod 600, on the host
only, for the owner to read over SSH).

Pattern copied from the proven android-mcp server on x230 (same OAuth
provider, login gate and token-endpoint compatibility shim).
"""
import asyncio
import base64
import hashlib
import hmac
import html
import json
import os
import subprocess
import time
from urllib.parse import parse_qsl, quote, unquote, urlencode

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastmcp import FastMCP
from fastmcp.server.auth.providers.in_memory import InMemoryOAuthProvider
from fastmcp.utilities.types import Image
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_URL = os.environ.get("PCMCP_BASE_URL", "http://127.0.0.1:18766")
HOST = os.environ.get("PCMCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("PCMCP_PORT", "18766"))
SERVER_NAME = os.environ.get("PCMCP_NAME", "pc-control")

SECRET = open(os.path.join(BASE_DIR, "secret.key"), "rb").read().strip()
LOGIN_HASH = open(os.path.join(BASE_DIR, "login.hash")).read().strip()
_ph = PasswordHasher()
SESSION_TTL = 24 * 3600
COOKIE = "pcmcp_session"


def _sign(payload: bytes) -> str:
    return hmac.new(SECRET, payload, hashlib.sha256).hexdigest()


def make_session_cookie() -> str:
    exp = str(int(time.time()) + SESSION_TTL)
    return exp + "." + _sign(exp.encode())


def check_session_cookie(value) -> bool:
    if not value or "." not in value:
        return False
    exp, sig = value.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(exp.encode())):
        return False
    return int(exp) > int(time.time())


class LoginGateMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path == "/authorize" and request.method == "GET":
            if not check_session_cookie(request.cookies.get(COOKIE)):
                nxt = quote(str(request.url), safe="")
                root_path = request.scope.get("root_path", "")
                return RedirectResponse(url=f"{root_path}/login?next={nxt}", status_code=302)
        return await call_next(request)


class TokenClientIdMiddleware:
    """Compatibility shim for standards-compliant OAuth clients.

    RFC 6749 allows a confidential client to send its client_id only in the
    HTTP Basic Authorization header at /token. The MCP Python SDK's client
    authenticator additionally requires client_id in the form body, so copy
    just the identifier from Basic auth into the body when it is absent. The
    downstream authenticator still verifies the Basic credentials and checks
    that both client_id values match.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") != "http"
            or scope.get("path") != "/token"
            or scope.get("method") != "POST"
        ):
            await self.app(scope, receive, send)
            return

        body = b""
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            more_body = message.get("more_body", False)

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        content_type = headers.get(b"content-type", b"").decode("latin-1")
        auth = headers.get(b"authorization", b"").decode("latin-1")
        if "application/x-www-form-urlencoded" in content_type and auth.startswith("Basic "):
            fields = parse_qsl(body.decode("utf-8", errors="replace"), keep_blank_values=True)
            if not any(k == "client_id" and v for k, v in fields):
                try:
                    decoded = base64.b64decode(auth[6:]).decode("utf-8")
                    basic_client_id = unquote(decoded.split(":", 1)[0])
                except Exception:
                    basic_client_id = ""
                if basic_client_id:
                    fields.append(("client_id", basic_client_id))
                    body = urlencode(fields).encode()
                    new_headers = []
                    for k, v in scope["headers"]:
                        if k.lower() == b"content-length":
                            new_headers.append((k, str(len(body)).encode()))
                        else:
                            new_headers.append((k, v))
                    scope = dict(scope)
                    scope["headers"] = new_headers

        sent = False

        async def replay_receive():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay_receive, send)


LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>PC MCP - owner login</title></head>
<body style="font-family:sans-serif;max-width:22rem;margin:4rem auto">
<h1 style="font-size:1.2rem">PC MCP &mdash; owner login</h1>
<form method="post" action="">
<input type="hidden" name="next" value="{next}">
<label>Password <input type="password" name="password" style="width:100%"></label>
<button type="submit" style="margin-top:1rem;width:100%">Log in</button>
</form></body></html>"""

from mcp.server.auth.settings import ClientRegistrationOptions

# The in-memory provider's default access-token lifetime is 1 hour, and
# some clients (Gemini's connector backend) do not refresh reliably:
# every missed refresh surfaced as a "disconnected" connector that the
# owner had to re-authorize by hand. The provider module reads these
# constants at call time, so extending them here is enough. Refresh
# tokens already never expire.
import fastmcp.server.auth.providers.in_memory as _in_memory_auth

_in_memory_auth.DEFAULT_ACCESS_TOKEN_EXPIRY_SECONDS = 30 * 24 * 3600

class PersistentOAuthProvider(InMemoryOAuthProvider):
    """InMemoryOAuthProvider with its state mirrored to a JSON file.

    Client registrations and tokens otherwise live only in process
    memory, so every server restart forced each client to re-register
    and re-authorize from scratch ("Client ID not found"). The store
    sits next to this file (chmod 600) and is rewritten atomically on
    every mutation, so registrations and tokens survive restarts.
    """

    def __init__(self, *args, store_path: str, **kwargs):
        super().__init__(*args, **kwargs)
        self._store_path = store_path
        self._load_store()

    def _load_store(self) -> None:
        from mcp.server.auth.provider import AccessToken, AuthorizationCode, RefreshToken
        from mcp.shared.auth import OAuthClientInformationFull

        try:
            with open(self._store_path) as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return
        self.clients = {
            k: OAuthClientInformationFull.model_validate(v)
            for k, v in data.get("clients", {}).items()
        }
        self.auth_codes = {
            k: AuthorizationCode.model_validate(v)
            for k, v in data.get("auth_codes", {}).items()
        }
        self.access_tokens = {
            k: AccessToken.model_validate(v)
            for k, v in data.get("access_tokens", {}).items()
        }
        self.refresh_tokens = {
            k: RefreshToken.model_validate(v)
            for k, v in data.get("refresh_tokens", {}).items()
        }
        self._access_to_refresh_map = dict(data.get("access_to_refresh", {}))
        self._refresh_to_access_map = dict(data.get("refresh_to_access", {}))

    def _save_store(self) -> None:
        data = {
            "clients": {k: v.model_dump(mode="json") for k, v in self.clients.items()},
            "auth_codes": {k: v.model_dump(mode="json") for k, v in self.auth_codes.items()},
            "access_tokens": {
                k: v.model_dump(mode="json") for k, v in self.access_tokens.items()
            },
            "refresh_tokens": {
                k: v.model_dump(mode="json") for k, v in self.refresh_tokens.items()
            },
            "access_to_refresh": self._access_to_refresh_map,
            "refresh_to_access": self._refresh_to_access_map,
        }
        tmp = self._store_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self._store_path)

    async def register_client(self, *args, **kwargs):
        result = await super().register_client(*args, **kwargs)
        self._save_store()
        return result

    async def authorize(self, *args, **kwargs):
        result = await super().authorize(*args, **kwargs)
        self._save_store()
        return result

    async def load_authorization_code(self, *args, **kwargs):
        result = await super().load_authorization_code(*args, **kwargs)
        self._save_store()
        return result

    async def exchange_authorization_code(self, *args, **kwargs):
        result = await super().exchange_authorization_code(*args, **kwargs)
        self._save_store()
        return result

    async def load_refresh_token(self, *args, **kwargs):
        result = await super().load_refresh_token(*args, **kwargs)
        self._save_store()
        return result

    async def exchange_refresh_token(self, *args, **kwargs):
        result = await super().exchange_refresh_token(*args, **kwargs)
        self._save_store()
        return result

    async def load_access_token(self, *args, **kwargs):
        result = await super().load_access_token(*args, **kwargs)
        self._save_store()
        return result

    async def revoke_token(self, *args, **kwargs):
        result = await super().revoke_token(*args, **kwargs)
        self._save_store()
        return result


auth_provider = PersistentOAuthProvider(
    base_url=BASE_URL,
    issuer_url=BASE_URL,
    client_registration_options=ClientRegistrationOptions(enabled=True),
    store_path=os.path.join(BASE_DIR, "oauth-store.json"),
)

mcp = FastMCP(SERVER_NAME, auth=auth_provider)


@mcp.custom_route("/login", methods=["GET"])
async def login_get(request: Request) -> Response:
    nxt = request.query_params.get("next", "/")
    # The browser submits the hidden field's literal value, so it must carry
    # the decoded URL (HTML-escaped), not a percent-encoded URL.
    return HTMLResponse(LOGIN_PAGE.format(next=html.escape(nxt, quote=True)))


@mcp.custom_route("/login", methods=["POST"])
async def login_post(request: Request) -> Response:
    form = await request.form()
    password = str(form.get("password", ""))
    nxt = str(form.get("next", "/"))
    # Tolerate forms produced by the earlier percent-encoding bug.
    for _ in range(2):
        if nxt.startswith(("https%3A", "http%3A")):
            nxt = unquote(nxt)
        else:
            break
    try:
        _ph.verify(LOGIN_HASH, password)
    except VerifyMismatchError:
        return HTMLResponse("<p>Wrong password.</p>", status_code=401)
    resp = RedirectResponse(url=nxt, status_code=302)
    resp.set_cookie(
        COOKIE,
        make_session_cookie(),
        max_age=SESSION_TTL,
        httponly=True,
        secure=True,
        samesite="lax",
    )
    return resp


def _trunc(text: str, limit: int) -> str:
    if len(text) > limit:
        return text[:limit] + f"\n... [truncated, {len(text)} chars total]"
    return text


@mcp.tool
async def run_command(command: str, timeout: int = 120, cwd: str = "") -> str:
    """Run a shell command on this PC as the owner user (bash -lc).

    Full command execution: anything the owner could run in a terminal.
    Returns JSON with exit_code, stdout and stderr (each truncated).
    timeout is clamped to 1..600 seconds. cwd defaults to the home dir.

    Async subprocess on purpose: a long command must never stall the
    server's event loop, or other sessions' calls time out and their
    connections drop.
    """
    timeout = max(1, min(int(timeout), 600))
    workdir = os.path.expanduser(cwd) if cwd else os.path.expanduser("~")
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-lc",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=workdir,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, TimeoutError):
        proc.kill()
        out, err = await proc.communicate()
        return json.dumps(
            {
                "exit_code": None,
                "timed_out": True,
                "stdout": _trunc(out.decode(errors="replace"), 30000),
                "stderr": _trunc(err.decode(errors="replace"), 10000),
            },
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "exit_code": proc.returncode,
            "stdout": _trunc(out.decode(errors="replace"), 30000),
            "stderr": _trunc(err.decode(errors="replace"), 10000),
        },
        ensure_ascii=False,
    )


@mcp.tool
def read_file(path: str, max_bytes: int = 60000) -> str:
    """Read a text file (UTF-8, errors replaced), truncated to max_bytes."""
    p = os.path.expanduser(path)
    with open(p, "rb") as f:
        data = f.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    text = data[:max_bytes].decode(errors="replace")
    if truncated:
        text += "\n... [truncated]"
    return text


@mcp.tool
def write_file(path: str, content: str) -> str:
    """Write a text file (UTF-8), creating parent directories if needed."""
    p = os.path.expanduser(path)
    parent = os.path.dirname(p)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(content)
    return f"wrote {len(content)} chars to {p}"


@mcp.tool
def list_dir(path: str = "~") -> str:
    """List a directory as JSON: name, type (file/dir/link), size."""
    p = os.path.expanduser(path)
    entries = []
    for name in sorted(os.listdir(p)):
        full = os.path.join(p, name)
        try:
            st = os.lstat(full)
            kind = "link" if os.path.islink(full) else ("dir" if os.path.isdir(full) else "file")
            entries.append({"name": name, "type": kind, "size": st.st_size})
        except OSError as e:
            entries.append({"name": name, "error": str(e)})
    return json.dumps(entries, ensure_ascii=False)


@mcp.tool
async def list_processes(filter: str = "") -> str:
    """List processes (ps aux), optionally filtered by a substring."""
    r = await asyncio.to_thread(subprocess.run, ["ps", "aux"], capture_output=True, timeout=15)
    lines = r.stdout.decode(errors="replace").splitlines()
    if filter:
        lines = [lines[0]] + [ln for ln in lines[1:] if filter in ln] if lines else lines
    return _trunc("\n".join(lines), 20000)


@mcp.tool
async def system_info() -> str:
    """Hostname, OS, kernel, uptime, disk and memory overview."""
    r = await asyncio.to_thread(
        subprocess.run,
        ["/bin/bash", "-lc", "hostname; uname -a; uptime; df -h / /home 2>/dev/null; free -h"],
        capture_output=True,
        timeout=20,
    )
    return r.stdout.decode(errors="replace") + r.stderr.decode(errors="replace")


@mcp.tool
async def screenshot() -> Image:
    """Capture the desktop screen as a PNG image (best effort).

    Tries gnome-screenshot, then grim, then scrot, using the desktop
    session environment inherited from the service.
    """
    tmp = f"/tmp/pcmcp-shot-{os.getpid()}.png"
    attempts = [
        ["gnome-screenshot", "-f", tmp],
        ["grim", tmp],
        ["scrot", tmp],
    ]
    errors = []
    for cmd in attempts:
        try:
            r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, timeout=20)
            if r.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
                with open(tmp, "rb") as f:
                    data = f.read()
                os.unlink(tmp)
                return Image(data=data, format="png")
            errors.append(f"{cmd[0]}: rc={r.returncode} {r.stderr.decode(errors='replace')[:200]}")
        except FileNotFoundError:
            errors.append(f"{cmd[0]}: not installed")
        except Exception as e:
            errors.append(f"{cmd[0]}: {e}")
    raise RuntimeError("screenshot failed: " + " | ".join(errors))


def _input_env() -> dict:
    env = dict(os.environ)
    return env


@mcp.tool
async def type_text(text: str) -> str:
    """Type text at the current focus (ydotool, falling back to xdotool)."""
    for cmd in (["ydotool", "type", "--", text], ["xdotool", "type", "--", text]):
        try:
            r = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, timeout=30, env=_input_env())
            if r.returncode == 0:
                return "ok"
        except FileNotFoundError:
            continue
    raise RuntimeError("type_text failed with both ydotool and xdotool")


@mcp.tool
async def press_key(key: str) -> str:
    """Press a key or combo, xdotool syntax (e.g. 'Return', 'ctrl+c', 'alt+Tab').

    With ydotool, common names are mapped to keycodes; xdotool is tried
    first because it accepts names directly.
    """
    try:
        r = await asyncio.to_thread(subprocess.run, ["xdotool", "key", "--", key], capture_output=True, timeout=15, env=_input_env())
        if r.returncode == 0:
            return "ok"
    except FileNotFoundError:
        pass
    raise RuntimeError("press_key failed (xdotool unavailable or rejected the key)")


@mcp.tool
async def mouse_click(x: int, y: int, button: str = "left") -> str:
    """Move the pointer to (x, y) and click (xdotool; best effort)."""
    btn = {"left": "1", "middle": "2", "right": "3"}.get(button, "1")
    try:
        r1 = await asyncio.to_thread(subprocess.run, ["xdotool", "mousemove", str(x), str(y)], capture_output=True, timeout=15, env=_input_env())
        r2 = await asyncio.to_thread(subprocess.run, ["xdotool", "click", btn], capture_output=True, timeout=15, env=_input_env())
        if r1.returncode == 0 and r2.returncode == 0:
            return "ok"
    except FileNotFoundError:
        pass
    raise RuntimeError("mouse_click failed (xdotool unavailable)")


if __name__ == "__main__":
    import uvicorn

    # Stateless HTTP: no server-side session table. Clients that keep a
    # session id per chat (Gemini's connector backend) otherwise got a
    # 404 "session not found" whenever they resumed a forgotten session,
    # and one chat tearing its session down could break another chat
    # sharing it. Stateless requests are independent, so concurrent
    # sessions cannot disconnect each other.
    app = mcp.http_app(stateless_http=True)
    app.add_middleware(LoginGateMiddleware)
    app.add_middleware(TokenClientIdMiddleware)
    uvicorn.run(app, host=HOST, port=PORT, root_path=os.environ.get("PCMCP_ROOT_PATH", ""))

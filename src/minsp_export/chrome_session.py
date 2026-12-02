"""Read-only MinSP transport for an already authenticated local Chrome."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from .browser import AuthRequired
from .config import PORTAL_HOME
from .portal_reads import BASE, CSRF_PATH, PATIENT_PATH, READ_PATHS, PortalReadError, PortalReads

# The relay's private local file bridge carries data without placing payloads
# in terminal output or process arguments. Chrome supplies its own cookies.
READ_SCRIPT = r"""
const req = JSON.parse(await files.read(io.request, "utf8"));
const reply = await page.evaluate(async ({req, allowed, base}) => {
    const current = new URL(location.href);
    if (current.origin !== new URL(base).origin ||
        !current.pathname.toLowerCase().startsWith("/mychartppr1/") ||
        current.pathname.toLowerCase().includes("/authentication/login"))
        return {code: "auth"};
    const post = req.data !== null;
    if (post ? !allowed.includes(req.path) : !["/ProxySwitch", "/Home/CSRFToken"].includes(req.path))
        return {code: "guard"};
    const headers = {"Accept":"application/json","X-Requested-With":"XMLHttpRequest"};
    if (post || req.path === "/Home/CSRFToken") {
        const fields = document.querySelectorAll('input[type="hidden"][name="__RequestVerificationToken"]');
        const tokens = [...new Set([...fields].map(field => field.value).filter(Boolean))];
        if (tokens.length !== 1 || !/^[!-~]{1,4096}$/.test(tokens[0])) return {code:"token"};
        if (!post) return {code:"ok"};
        headers["Content-Type"] = "application/json";
        headers["__RequestVerificationToken"] = tokens[0];
    }
    const response = await fetch(base + req.path, {
        method: post ? "POST" : "GET",
        headers, credentials:"same-origin", mode:"same-origin", redirect:"manual", cache:"no-store",
        body:post ? JSON.stringify(req.data) : undefined, signal:AbortSignal.timeout(15000)
    });
    if ([401,403].includes(response.status) || response.type === "opaqueredirect")
        return {code:"auth"};
    if (!response.ok) return {code:"http_" + response.status};
    const body = await response.text();
    if (/^\s*</.test(body)) return {code:"auth"};
    if (!/application\/json/i.test(response.headers.get("content-type") || ""))
        return {code:"content_type"};
    return {code:"ok", body};
}, {req, allowed:io.allowed, base:io.base}).catch(() => ({code:"transport"}));
if (reply.body !== undefined) await files.write(io.body, reply.body);
await files.write(io.result, reply.code);
return true;
"""


class ChromeSessionReads(PortalReads):
    def __init__(self, store):
        self.store = store
        self.run_id = ""
        self.page_url = BASE + "/Home"
        self.errors = 0
        self.tab = f"minsp-export-{uuid4().hex}"
        self._scratch = None

    @staticmethod
    def _browse(*args: str) -> str:
        try:
            result = subprocess.run(
                ["browse", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PortalReadError("local Chrome connection unavailable") from exc
        if result.returncode:
            raise PortalReadError("local Chrome connection refused the operation")
        return result.stdout

    def _execute(self, script: str) -> str:
        return self._browse("execute", "--tab", self.tab, script)

    def __enter__(self):
        args = {
            "action": "new", "id": self.tab, "url": PORTAL_HOME,
            "allowedOrigins": ["https://minsundhedsplatform.dk"],
        }
        try:
            self._browse("tabs", "--json", json.dumps(args))
            result = self._execute("return files.dir;")
            _, sep, raw = result.partition("\n\n")
            if not sep:
                raise PortalReadError("local Chrome relay did not return a file root")
            raw = raw.strip()
            # Some relay versions quote string returns as JSON.
            path = Path(json.loads(raw) if raw.startswith('"') else raw)
            expected = Path(tempfile.gettempdir())
            if (path.parent != expected or not path.name.startswith("opencode-browser-files-")
                    or path.is_symlink() or not path.is_dir()):
                raise PortalReadError("local Chrome relay returned an unsupported file root")
            stat = path.stat()
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                raise PortalReadError("local Chrome relay file root is not private")
            self._scratch = tempfile.TemporaryDirectory(prefix="minsp-", dir=path)
            return self
        except (OSError, ValueError, PortalReadError) as exc:
            self.__exit__(None, None, None)
            if isinstance(exc, PortalReadError):
                raise
            raise PortalReadError("local Chrome relay could not prepare private transfer") from exc

    def __exit__(self, exc_type, exc, tb):
        try:
            self._browse("tabs", "close", "--tab", self.tab)
        except PortalReadError:
            pass
        if self._scratch is not None:
            self._scratch.cleanup()

    def _fetch(self, path: str, *, data=None, token=None) -> bytes:
        if path not in ({PATIENT_PATH, CSRF_PATH} if data is None else READ_PATHS):
            raise PortalReadError("request_not_allowlisted")
        assert self._scratch is not None
        folder = Path(self._scratch.name)
        request, response, body = (folder / name for name in ("request", "result", "body"))
        io = {key: f"{folder.name}/{name}" for key, name in
              (("request", "request"), ("result", "result"), ("body", "body"))}
        io.update(allowed=sorted(READ_PATHS), base=BASE)
        request.write_text(json.dumps({"path": path, "data": data}), encoding="utf-8")
        try:
            self._execute(f"const io = {json.dumps(io)};\n{READ_SCRIPT}")
            code = response.read_text(encoding="utf-8")
            if code == "auth":
                raise AuthRequired("AUTH_REQUIRED: current Chrome session is unavailable")
            if code != "ok":
                if not re.fullmatch(r"[a-z_0-9]{1,32}", code):
                    code = "unknown"
                raise PortalReadError("chrome_" + code)
            if path == CSRF_PATH:
                return b"native-browser"
            return body.read_bytes()
        except OSError as exc:
            raise PortalReadError("local Chrome relay did not complete the response") from exc
        finally:
            for file in (request, response, body):
                file.unlink(missing_ok=True)

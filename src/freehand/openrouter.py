"""Sign in with OpenRouter: its OAuth PKCE flow issues an API key on the person's own account, which is then kept
like a pasted one. https://openrouter.ai/docs/use-cases/oauth-pkce"""
from __future__ import annotations

import hashlib
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from freehand.runtime import auth

AUTH_URL = "https://openrouter.ai/auth"
KEYS_URL = "https://openrouter.ai/api/v1/auth/keys"


def exchange(code: str, verifier: str, timeout: float = 60) -> str:
    body = json.dumps({"code": code, "code_verifier": verifier, "code_challenge_method": "S256"}).encode()
    req = urllib.request.Request(KEYS_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with auth.api_opener().open(req, timeout=timeout) as resp:
            key = json.loads(resp.read().decode("utf-8")).get("key")
    except urllib.error.HTTPError as exc:
        # only the status: the body may echo the code
        raise auth.AuthError(f"OpenRouter did not issue a key (HTTP {exc.code}); sign in again") from None
    if not isinstance(key, str) or not key.strip():
        raise auth.AuthError("OpenRouter's answer did not contain a key")
    return key.strip()


def sign_in(open_browser: Callable[[str], Any] | None = None, notify: Callable[[str], Any] = print,
            timeout: float = 600) -> str:
    """Run the browser sign-in. Returns the issued key; the caller keeps it like a pasted one."""
    verifier = auth.b64url(secrets.token_bytes(32))
    state = secrets.token_urlsafe(32)
    cb = auth._Callback(state, 0, service="OpenRouter")      # OpenRouter accepts a localhost callback on any port
    try:
        params = {"callback_url": f"http://localhost:{cb.port}{auth.CALLBACK_PATH}",
                  "code_challenge": auth.b64url(hashlib.sha256(verifier.encode()).digest()),
                  "code_challenge_method": "S256", "state": state, "key_label": "Freehand"}
        url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
        notify(f"Sign in with OpenRouter in your browser. If it does not open, visit:\n{url}")
        if open_browser is None:
            import webbrowser
            open_browser = webbrowser.open
        open_browser(url)
        if not cb.done.wait(timeout):
            raise auth.AuthError("timed out waiting for the OpenRouter sign-in")
        result = cb.result
    finally:
        cb.close()
    if result.get("error") or not result.get("code"):
        raise auth.AuthError(f"OpenRouter sign-in was not completed ({result.get('error') or 'no code'})")
    return exchange(result["code"], verifier)

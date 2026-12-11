"""Origin-bound sessions for the dashboard and Scout."""

import base64
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import secrets
import sqlite3
from threading import RLock
import time
from urllib.parse import urlencode
from uuid import UUID

from cryptography.fernet import InvalidToken
import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, SecretStr, StrictBool

from . import remembered

router = APIRouter(prefix="/api/security/account")
CALLBACK = "/api/security/account/callback"
CONFIRMED = "/api/security/account/confirmed"
_lock = RLock()


def settings():
    url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()
    return url, key


def configured():
    url, key = settings()
    if not re.fullmatch(r"https://[a-z0-9-]+\.supabase\.co", url):
        return False
    if key.startswith("sb_publishable_"):
        return True
    try:
        claims = json.loads(base64.urlsafe_b64decode(key.split(".")[1] + "==="))
        return isinstance(claims, dict) and claims.get("role") == "anon"
    except (IndexError, ValueError):
        return False


def local_only():
    return os.getenv("SHORTFORGE_LOCAL_ONLY") == "1" and not any(settings())


def callback_origin():
    return "http://127.0.0.1:8787"


def provider(method, path, *, token=None, **kwargs):
    if not configured():
        raise HTTPException(
            503,
            "Set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY in ShortForge’s .env, then restart the engine.",
        )
    url, key = settings()
    headers = {"apikey": key, **kwargs.pop("headers", {})}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with httpx.Client(
            timeout=httpx.Timeout(25, connect=8), trust_env=False
        ) as client:
            res = client.request(method, url + path, headers=headers, **kwargs)
    except httpx.HTTPError:
        raise HTTPException(
            503, "Could not reach Supabase. Check your connection and try again."
        ) from None
    if not res.is_success:
        try:
            error = res.json()
            code = error.get("error_code") or error.get("code")
        except (ValueError, AttributeError):
            code = None
        message = {
            "invalid_credentials": "The email or password is incorrect.",
            "email_not_confirmed": "Confirm your email address, then sign in.",
            "weak_password": "Choose a stronger password and try again.",
            "over_email_send_rate_limit": "The email limit was reached. Wait before requesting another message.",
            "email_address_not_authorized": "ShortForge could not send the email. Try again later, or use Continue with Google.",
            "user_already_exists": "Try signing in with that email address.",
            "PGRST202": "Run the ShortForge library migration in your Supabase project.",
            "PGRST205": "Run the ShortForge library migration in your Supabase project.",
        }.get(
            code,
            "Supabase could not complete this request. Check the project configuration and try again.",
        )
        raise HTTPException(
            429 if res.status_code == 429 else 400 if res.status_code < 500 else 503,
            message,
        )
    return res


@dataclass(eq=False)
class Login:
    uid: str
    email: str
    access: str = field(repr=False)
    refresh: str = field(repr=False)
    expires: float
    recovery: bool = False
    scout_tokens: dict[str, str] = field(default_factory=dict, repr=False)
    active: bool = True
    lock: RLock = field(default_factory=RLock, repr=False)

    device: remembered.Device | None = field(default=None, repr=False)
    remember_unavailable: bool = False

    def forget_device(self):
        if self.device:
            remembered.forget(self.device)
            self.device = None

    def invalidate(self):
        self.active = False
        self.forget_device()
        raise HTTPException(403, "Your sign-in expired. Sign in again.")

    def token(self):
        with self.lock:
            if not self.active:
                raise HTTPException(403, "Sign in to your ShortForge account.")
            device = self.device
            if device and device.deadline <= time.time():
                self.invalidate()
            if self.expires > time.time() + 45:
                return self.access
            refresh = self.refresh
            if not refresh and device:
                try:
                    refresh = device.refresh_token()
                except (InvalidToken, ValueError, TypeError):
                    self.invalidate()
                except (RuntimeError, OSError):
                    raise HTTPException(
                        503,
                        "Unlock your computer’s keyring to restore your sign-in, or sign in again.",
                    ) from None
            try:
                renewed = read_login(
                    provider(
                        "POST",
                        "/auth/v1/token?grant_type=refresh_token",
                        json={"refresh_token": refresh},
                    ).json()
                )
            except HTTPException as exc:
                if exc.status_code == 400:
                    self.invalidate()
                raise
            if renewed.uid != self.uid:
                self.invalidate()
            if not self.active:
                raise HTTPException(403, "Sign in to your ShortForge account.")
            if device:
                try:
                    updated = remembered.rotate(device, renewed.refresh)
                except (RuntimeError, OSError, sqlite3.Error):
                    self.forget_device()
                    self.remember_unavailable = True
                else:
                    if updated is None:
                        self.invalidate()
                    with _lock:
                        if not self.active:
                            raise HTTPException(
                                403, "Sign in to your ShortForge account."
                            )
                        self.device = updated
                        _browsers[updated.browser] = (updated.origin, updated.deadline)
            self.access, self.refresh, self.expires, self.email = (
                renewed.access,
                renewed.refresh,
                renewed.expires,
                renewed.email,
            )
            return self.access


@dataclass(eq=False)
class LocalOwner:
    active: bool = True
    scout_tokens: dict[str, str] = field(default_factory=dict, repr=False)


current: ContextVar[Login | None] = ContextVar("shortforge_account", default=None)
subject: ContextVar[str] = ContextVar("shortforge_workspace", default="")
_clients: dict[str, Login | LocalOwner] = {}
_attempts: dict[str, str] = {}
_replacements: dict[str, tuple[str, str]] = {}
_flows: dict[str, tuple[str, str, str, float, bool]] = {}


BROWSER_HEADER = "X-ShortForge-Session"
_browsers: dict[str, tuple[str, float]] = {}


def _forget_browser(client_id):
    _browsers.pop(client_id, None)
    _clients.pop(client_id, None)
    _attempts.pop(client_id, None)
    _replacements.pop(client_id, None)


def open_browser(origin, replacing=None):
    token = secrets.token_urlsafe(32)
    identity = "web:" + hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with _lock:
        for key, (_, expires) in list(_browsers.items()):
            if expires <= now:
                _forget_browser(key)
        # Anonymous handles only need to last through confirmation or PKCE.
        _browsers[identity] = (origin, now + 3600)
        if replacing:
            previous_id = replacing["id"]
            _replacements[identity] = (previous_id, begin_attempt(previous_id))
    return {"id": identity, "origin": origin}, token


def browser_client(token, origin):
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    identity = "web:" + hashlib.sha256(token.encode()).hexdigest()
    with _lock:
        record = _browsers.get(identity)
        if not record or origin != record[0]:
            return None
        login = _clients.get(identity)
        if record[1] <= time.time() or (login and not login.active):
            _forget_browser(identity)
            return None
        return {"id": identity, "origin": origin}


def close_browser(client_id):
    with _lock:
        if client_id in _browsers:
            _forget_browser(client_id)


def read_login(data):
    try:
        user = data["user"]
        uid = str(UUID(user["id"]))
        token, refresh, email = (
            data["access_token"],
            data["refresh_token"],
            user["email"],
        )
        if not all(isinstance(v, str) and v for v in (token, refresh, email)):
            raise ValueError()
        return Login(uid, email, token, refresh, time.time() + int(data["expires_in"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(
            502, "Supabase returned an incomplete account session."
        ) from None


def for_client(client):
    with _lock:
        login = _clients.get(client["id"]) if client else None
        return login if login and login.active else None


def bind(client_id, login):
    with _lock:
        _clients[client_id] = login
        if client_id in _browsers:
            origin, _ = _browsers[client_id]
            _browsers[client_id] = (origin, time.time() + 30 * 86400)


def begin_attempt(client_id):
    nonce = secrets.token_urlsafe(32)
    with _lock:
        _attempts[client_id] = nonce
        for key, (owner, _, _, expires, _) in list(_flows.items()):
            if expires <= time.time() or owner == client_id:
                del _flows[key]
    return nonce


def finish_attempt(client_id, nonce, login, remember=False):
    if remember and isinstance(login, Login) and not login.recovery:
        with _lock:
            browser = _browsers.get(client_id)
        if browser:
            try:
                login.device = remembered.prepare(
                    settings()[0], client_id, browser[0], login.uid, login.refresh
                )
            except (RuntimeError, OSError):
                login.remember_unavailable = True
    with _lock:
        if _attempts.get(client_id) != nonce:
            raise HTTPException(409, "A newer account action replaced this sign-in.")
        replaced = _replacements.get(client_id)
        if replaced and _attempts.get(replaced[0]) != replaced[1]:
            raise HTTPException(409, "A newer account action replaced this sign-in.")
        previous = _clients.get(replaced[0] if replaced else client_id)
        old_device = previous.device if isinstance(previous, Login) else None
        device = login.device if isinstance(login, Login) else None
        try:
            remembered.replace_device(old_device, device)
        except (OSError, sqlite3.Error):
            if old_device:
                # A sign-in change must actually revoke its predecessor on disk.
                raise HTTPException(
                    503, "Your saved sign-in could not be updated. Please try again."
                ) from None
            if isinstance(login, Login):
                login.device = None
                login.remember_unavailable = True
        if previous:
            previous.active = False
            for handle, other in list(_clients.items()):
                if other is previous and handle != client_id:
                    _forget_browser(handle)
        _replacements.pop(client_id, None)
        del _attempts[client_id]
        bind(client_id, login)


def start_sessions():
    with _lock:
        for login in _clients.values():
            login.active = False
        _clients.clear()
        _attempts.clear()
        _replacements.clear()
        _flows.clear()
        _browsers.clear()
        if configured():
            # No token exchange or keyring prompt at startup. Only a browser proving
            # possession of its handle can request restoration from the provider.
            for device in remembered.existing(settings()[0]):
                _browsers[device.browser] = (device.origin, device.deadline)
                _clients[device.browser] = Login(
                    device.uid, "", "", "", 0, device=device
                )


class RememberChoice(BaseModel):
    remember: StrictBool = False


class EmailInput(BaseModel):
    email: str = Field(
        min_length=3, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$"
    )


class Credentials(EmailInput, RememberChoice):
    password: SecretStr = Field(min_length=1, max_length=1024)


class NewPassword(BaseModel):
    password: SecretStr = Field(min_length=8, max_length=1024)


def info(request):
    login = for_client(request.state.account_client)
    cloud = (
        login if isinstance(login, Login) and login.access and configured() else None
    )
    return {
        "configured": configured(),
        "local_only": local_only(),
        "local_authenticated": local_only() and isinstance(login, LocalOwner),
        "user": {"id": cloud.uid, "email": cloud.email}
        if cloud and not cloud.recovery
        else None,
        "recovery": bool(cloud and cloud.recovery),
        "remembered": bool(cloud and cloud.device and not cloud.recovery),
        "remember_unavailable": bool(cloud and cloud.remember_unavailable),
    }


class LocalPassword(BaseModel):
    password: SecretStr = Field(min_length=1, max_length=1024)


@router.post("/local")
def unlock(body: LocalPassword, request: Request):
    if not local_only():
        raise HTTPException(404, "Device-only mode is disabled.")
    from engine.installation import matches_imported_password

    expected = os.getenv("SHORTFORGE_LOCAL_PASSWORD", "")
    verifier = os.getenv("SHORTFORGE_LOCAL_PASSWORD_VERIFIER", "")
    if not expected and not verifier:
        raise HTTPException(
            503,
            "Set SHORTFORGE_LOCAL_PASSWORD in this project’s .env and restart ShortForge.",
        )
    password = body.password.get_secret_value()
    valid = (
        secrets.compare_digest(password.encode(), expected.encode())
        if expected
        else matches_imported_password(password, verifier)
    )
    if not valid:
        raise HTTPException(400, "The local workspace password is incorrect.")
    identity = request.state.account_client["id"]
    finish_attempt(identity, begin_attempt(identity), LocalOwner())
    return info(request)


@router.post("/scout-session")
def scout_session(request: Request):
    from .security import dashboard_origins, scout_origins

    client = request.state.account_client
    login = for_client(client)
    if not login or client["origin"] not in dashboard_origins():
        raise HTTPException(403, "Sign in to the ShortForge dashboard first.")
    grants = []
    with _lock:
        for origin in scout_origins():
            token = login.scout_tokens.get(origin, "")
            if not browser_client(token, origin):
                scout, token = open_browser(origin)
                bind(scout["id"], login)
                login.scout_tokens[origin] = token
            grants.append(
                {
                    "extension_id": origin.removeprefix("chrome-extension://"),
                    "session": token,
                }
            )
    return {
        **grants[0],
        "alternates": grants[1:],
        "account_id": login.uid if isinstance(login, Login) else "local",
    }


@router.get("")
def status(request: Request):
    login = for_client(request.state.account_client)
    if isinstance(login, Login) and not login.access:
        try:
            login.token()
        except HTTPException as exc:
            if login.active:
                return {**info(request), "restore_error": str(exc.detail)}
    return info(request)


@router.post("/login")
def sign_in(body: Credentials, request: Request):
    client_id = request.state.account_client["id"]
    attempt = begin_attempt(client_id)
    result = provider(
        "POST",
        "/auth/v1/token?grant_type=password",
        json={"email": body.email, "password": body.password.get_secret_value()},
    )
    finish_attempt(client_id, attempt, read_login(result.json()), body.remember)
    return info(request)


@router.post("/signup")
def sign_up(body: Credentials, request: Request):
    password = body.password.get_secret_value()
    if len(password) < 8:
        raise HTTPException(422, "Use at least eight characters for your password.")
    client_id = request.state.account_client["id"]
    attempt = begin_attempt(client_id)
    data = provider(
        "POST",
        "/auth/v1/signup",
        params={"redirect_to": callback_origin() + CALLBACK + "?intent=confirm"},
        json={"email": body.email, "password": password},
    ).json()
    if data.get("access_token"):
        finish_attempt(client_id, attempt, read_login(data), body.remember)
    return info(request)


def new_flow(client_id, kind, remember=False):
    if not configured():
        raise HTTPException(
            503,
            "Connect your free Supabase project in ShortForge’s .env, then restart.",
        )
    verifier = secrets.token_urlsafe(48)
    with _lock:
        nonce = begin_attempt(client_id)
        _flows[nonce] = (client_id, kind, verifier, time.time() + 3600, remember)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    return callback_origin() + CALLBACK + "?flow=" + nonce, challenge


@router.post("/google")
def google(request: Request, body: RememberChoice = RememberChoice()):
    providers = provider("GET", "/auth/v1/settings").json().get("external", {})
    if providers.get("google") is not True:
        raise HTTPException(
            409,
            "Google sign-in needs to be enabled in this project's Supabase Auth Providers. You can also sign in with email.",
        )
    redirect, challenge = new_flow(
        request.state.account_client["id"], "google", body.remember
    )
    return {
        "remember_requested": body.remember,
        "url": settings()[0]
        + "/auth/v1/authorize?"
        + urlencode(
            {
                "provider": "google",
                "redirect_to": redirect,
                "code_challenge": challenge,
                "code_challenge_method": "s256",
            }
        ),
    }


@router.post("/recover")
def recover(body: EmailInput, request: Request):
    redirect, challenge = new_flow(request.state.account_client["id"], "recover")
    provider(
        "POST",
        "/auth/v1/recover",
        params={"redirect_to": redirect},
        json={
            "email": body.email,
            "code_challenge": challenge,
            "code_challenge_method": "s256",
        },
    )
    return {"sent": True}


def result_page(title, detail, status_code=200):
    # Both strings are static application copy. Provider errors and tokens never enter HTML.
    return HTMLResponse(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} · ShortForge</title><style>body{{margin:12vh auto;padding:2rem;max-width:32rem;font:1rem/1.6 system-ui;background:#e4f3fb;color:#172633}}h1{{line-height:1.15}}</style><main><b>ShortForge</b><h1>{title}</h1><p>{detail}</p></main></html>',
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/confirmed")
def confirmed(done: bool = False):
    if not done:
        # Explicitly replace the fragment on redirects from implicit email confirmation.
        return RedirectResponse(CONFIRMED + "?done=1#confirmed", status_code=303)
    return result_page(
        "Return to ShortForge",
        "Open your original ShortForge tab and sign in with your email and password.",
    )


@router.get("/callback")
def callback(flow: str = "", code: str = "", error: str = "", intent: str = ""):
    # Signup and Google use the same registered return path. Email confirmation
    # only shows next steps; it never creates or restores a browser session.
    if intent == "confirm" and not flow and not error:
        return RedirectResponse(CONFIRMED + "?done=1#confirmed", status_code=303)
    with _lock:
        record = _flows.pop(flow, None)
    if not record or record[3] <= time.time() or not code or len(code) > 2048 or error:
        return result_page(
            "Sign-in was not completed", "Return to ShortForge and start again.", 400
        )
    client_id, kind, verifier, _, remember = record
    try:
        login = read_login(
            provider(
                "POST",
                "/auth/v1/token?grant_type=pkce",
                json={"auth_code": code, "code_verifier": verifier},
            ).json()
        )
    except HTTPException:
        return result_page(
            "The link could not be verified",
            "Return to your original ShortForge tab and request a fresh link.",
            400,
        )
    login.recovery = kind == "recover"
    try:
        finish_attempt(client_id, flow, login, remember)
    except HTTPException:
        return result_page(
            "Sign-in was replaced", "Return to ShortForge to continue.", 409
        )
    return result_page(
        "Return to ShortForge",
        "You can close this tab and continue in your original ShortForge window.",
    )


@router.post("/password")
def change_password(body: NewPassword, request: Request):
    login = for_client(request.state.account_client)
    if not isinstance(login, Login) or not login.recovery:
        raise HTTPException(403, "Request a password reset email first.")
    provider(
        "PUT",
        "/auth/v1/user",
        token=login.token(),
        json={"password": body.password.get_secret_value()},
    )
    login.recovery = False
    return info(request)


@router.post("/logout")
def logout(request: Request):
    client_id = request.state.account_client["id"]
    with _lock:
        replacement = _replacements.get(client_id)
        active_id = (
            replacement[0]
            if replacement and _attempts.get(replacement[0]) == replacement[1]
            else client_id
        )
        login = _clients.get(active_id)
        if isinstance(login, Login):
            try:
                login.forget_device()
            except (OSError, sqlite3.Error):
                raise HTTPException(
                    503, "Your saved sign-in could not be cleared. Please try again."
                ) from None
        if login:
            login.active = False
            for key, value in list(_clients.items()):
                if value is login:
                    _forget_browser(key)
        _forget_browser(client_id)
        for key, record in list(_flows.items()):
            if record[0] in (client_id, active_id):
                del _flows[key]
    if isinstance(login, Login) and login.access:
        try:
            provider("POST", "/auth/v1/logout?scope=local", token=login.access)
        except HTTPException:
            pass  # The local session and refresh token have already been discarded.
    return info(request)

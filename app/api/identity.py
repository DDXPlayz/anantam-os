"""HTTP side of accounts and sign-in (ADR-0012). The sign-in page is /login; the API is /api/v1/auth/*.

Every handler is a plain function (FastAPI runs it on its thread pool); changes to who-can-do-what are
run in the organisation's turn order (app/core/floor.py) through the identity hook built in attach_identity().
Sign-in requests must be JSON and, when the browser sends an Origin, come from this site.
Signed-in changes need the X-CSRF header, as the rest of the command center.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from app.access.permissions import PERMISSIONS, TEMPLATES
from app.dashboard.auth import COOKIE, csrf_token
from app.identity.face import CONSENT_TEXT, FaceSignIn, OpenCVFaceEngine
from app.identity.passkeys import Passkeys
from app.identity.service import ROLE_CHAT, ROLES, SESSION_TTL, AuthError, Identity
from app.identity.store import Store
from app.identity.vault import Sealer, WeakPassword, template_key

DEVICE_COOKIE = "aos_device"
DEVICE_TTL = 180 * 86400
PAGE = Path(__file__).resolve().parent.parent / "dashboard" / "login.html"
KIT = Path(__file__).resolve().parent.parent / "dashboard" / "auth-kit.js"
VENDOR = Path(__file__).resolve().parent.parent / "dashboard" / "vendor"
PUBLIC_VENDOR = {"fonts.css": "text/css", "tailwind.css": "text/css", "lucide.min.js": "text/javascript"}
LOGIN_CSP = ("default-src 'self'; img-src 'self' data: blob:; font-src 'self'; style-src 'self' 'unsafe-inline'; "
             "script-src 'self' 'unsafe-inline'; connect-src 'self'; media-src 'self' blob: mediastream:; "
             "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def attach_identity(state: Any, env: dict | None = None) -> None:
    """Build the identity service once per app and link it to the session cookie and the access table."""
    if getattr(state, "identity", None) is not None:
        return
    env = os.environ if env is None else env
    path = env.get("IDENTITY_DB_PATH") or (str(Path(env["AOS_DB_PATH"]).with_name("identity.sqlite"))
                                           if env.get("AOS_DB_PATH") else ":memory:")
    identity = Identity(Store(path))
    state.identity = identity
    state.passkeys = Passkeys(identity, rp_name=env.get("ORG_NAME", "Anantam OS"))
    key = template_key(env) or (template_key({"DASHBOARD_SECRET": state.auth.secret}) if state.auth.secret else None)
    state.face = FaceSignIn(identity, getattr(state, "face_engine", None) or OpenCVFaceEngine(), Sealer(key))
    state.auth.identity = identity

    def on_access_change(account: str, perms: set[str] | None) -> None:
        access = state.access
        if access is None or perms is None:
            return

        def apply() -> None:
            access.set_exact(account, perms)
            org = getattr(state, "org", None)
            if org is not None and hasattr(org, "audit"):
                org.audit.record("dashboard", "access.set", account, "ok", ",".join(sorted(perms))[:300])
        state.run_sync(apply)
    identity.on_access_change = on_access_change
    identity.sync_all()


class PasswordLogin(BaseModel):
    account: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)
    trust_device: bool = False
    device_label: str = Field("", max_length=80)


class Credential(BaseModel):
    token: str = Field(..., max_length=64)
    credential: dict
    trust_device: bool = False
    device_label: str = Field("", max_length=80)
    nickname: str = Field("", max_length=60)


class FaceFrames(BaseModel):
    token: str = Field(..., max_length=64)
    frames: list[str] = Field(..., max_length=16)
    consent: bool = False


class InviteAccept(BaseModel):
    code: str = Field(..., max_length=100)
    password: str = Field(..., max_length=256)
    trust_device: bool = False
    device_label: str = Field("", max_length=80)


class Recover(BaseModel):
    account: str = Field(..., max_length=64)
    code: str = Field(..., max_length=20)
    password: str = Field(..., max_length=256)


class Confirm(BaseModel):
    password: str = Field(..., max_length=256)


class NewPassword(BaseModel):
    password: str = Field(..., max_length=256)


class Label(BaseModel):
    label: str = Field("", max_length=80)


class NewAccount(BaseModel):
    account: str = Field(..., min_length=2, max_length=40)
    name: str = Field(..., min_length=1, max_length=80)
    role: str
    email: str | None = Field(None, max_length=200)


class AccountChange(BaseModel):
    role: str | None = None
    grants: list[str] | None = None
    denies: list[str] | None = None
    active: bool | None = None


def build_identity_router(state: Any) -> APIRouter:
    router = APIRouter()
    identity: Identity = state.identity
    passkeys: Passkeys = state.passkeys
    face: FaceSignIn = state.face

    def origin(request: Request) -> str:
        if state.base_url:
            return state.base_url.rstrip("/")
        return f"{request.url.scheme}://{request.url.netloc}"

    def secure(request: Request) -> bool:
        return origin(request).startswith("https")

    def ip(request: Request) -> str:
        return request.client.host if request.client else ""

    def agent(request: Request) -> str:
        return request.headers.get("user-agent", "")[:200]

    def same_site(request: Request) -> None:
        o = request.headers.get("origin")
        if o and o.rstrip("/") != origin(request):
            raise HTTPException(status_code=403, detail="Cross-site request refused.")

    def fail(exc: AuthError | WeakPassword) -> HTTPException:
        status = exc.status if isinstance(exc, AuthError) else 400
        return HTTPException(status_code=status, detail=str(exc))

    def signed_in(request: Request, csrf: bool = False) -> tuple[str, str]:
        cookie = request.cookies.get(COOKIE)
        sid = state.auth.sid_from(cookie)
        s = identity.session(sid) if sid else None
        if s is None:
            raise HTTPException(status_code=401, detail="Sign in first.")
        if csrf:
            given = request.headers.get("X-CSRF", "")
            if not given or not hmac.compare_digest(given, csrf_token(state.auth, cookie)):
                raise HTTPException(status_code=403, detail="This page has expired. Reload it.")
        return s["account_id"], sid

    def perms_of(person: str) -> set[str]:
        access = state.access
        if access is None:
            return set(identity.permissions(person) or set())
        return {p for p in PERMISSIONS if access.can(person, p)}

    def strong(sid: str) -> None:
        try:
            identity.require_strong(sid)
        except AuthError as exc:
            raise fail(exc) from None

    def start_session(request: Request, sid: str, body: dict, trust: bool = False, label: str = "") -> JSONResponse:
        cookie = state.auth.cookie_for(sid)
        payload = dict(body, ok=True, csrf=csrf_token(state.auth, cookie))
        r = JSONResponse(payload)
        r.set_cookie(COOKIE, cookie, max_age=SESSION_TTL, httponly=True, secure=secure(request), samesite="lax")
        if trust:
            token = identity.trust_device(sid, label or agent(request)[:80])
            r.set_cookie(DEVICE_COOKIE, token, max_age=DEVICE_TTL, httponly=True, secure=secure(request),
                         samesite="strict", path="/api/v1/auth")
        return r

    def frames(raw: list[str]) -> list[bytes]:
        out = []
        for f in raw:
            try:
                out.append(base64.b64decode(f.split(",", 1)[-1], validate=True))
            except (binascii.Error, ValueError):
                raise HTTPException(status_code=400, detail="A frame was not a picture.") from None
        return out

    # -- the page ------------------------------------------------------------------------------------------
    @router.get("/login", response_class=HTMLResponse)
    def login_page() -> HTMLResponse:
        return HTMLResponse(PAGE.read_text(encoding="utf-8"),
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                     "Content-Security-Policy": LOGIN_CSP, "Referrer-Policy": "no-referrer",
                                     "Permissions-Policy": "camera=(self), microphone=()"})

    @router.get("/login/auth-kit.js")
    def auth_kit() -> FileResponse:
        return FileResponse(KIT, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @router.get("/login/vendor/{name:path}")
    def login_vendor(name: str) -> Response:
        path = (VENDOR / name).resolve()
        if name == "fonts.css" and path.is_file():          # the kit's font sheet points at the signed-in path
            css = path.read_text(encoding="utf-8").replace("/api/v1/ui/vendor/", "/login/vendor/")
            return Response(css, media_type="text/css", headers={"Cache-Control": "public, max-age=86400"})
        ok = name in PUBLIC_VENDOR or (name.startswith("fonts/") and path.suffix == ".woff2")
        if not ok or VENDOR not in path.parents or not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type=PUBLIC_VENDOR.get(name, "font/woff2"),
                            headers={"Cache-Control": "public, max-age=86400"})

    # -- before sign-in ------------------------------------------------------------------------------------------
    @router.get("/api/v1/auth/status")
    def status(request: Request) -> dict:
        device_account = identity.device_account(request.cookies.get(DEVICE_COOKIE))
        cookie = request.cookies.get(COOKIE)
        sid = state.auth.sid_from(cookie)
        s = identity.session(sid) if sid else None
        a = identity.get(device_account) if device_account else None
        return {
            "accounts_exist": identity.count() > 0,
            "methods": {"password": True, "passkey": True, "face": face.available,
                        "face_note": face.why_unavailable(), "chat_link": True},
            "device": ({"trusted": True, "account": device_account, "name": a["display_name"],
                        "face": bool(face.enrolled(device_account))} if a else {"trusted": False}),
            "signed_in": ({"account": s["account_id"], "method": s["method"]} if s else None),
            "consent_text": CONSENT_TEXT,
        }

    @router.post("/api/v1/auth/password")
    def password_login(body: PasswordLogin, request: Request) -> JSONResponse:
        same_site(request)
        try:
            sid = identity.login_password(body.account, body.password, ip(request), agent(request))
        except AuthError as exc:
            raise fail(exc) from None
        return start_session(request, sid, {"account": body.account.strip().lower()},
                             body.trust_device, body.device_label)

    @router.post("/api/v1/auth/passkey/begin")
    def passkey_begin(request: Request) -> dict:
        same_site(request)
        try:
            identity.throttle(f"ip:{ip(request)}")
        except AuthError as exc:
            raise fail(exc) from None
        return passkeys.begin_login(origin(request))

    @router.post("/api/v1/auth/passkey/finish")
    def passkey_finish(body: Credential, request: Request) -> JSONResponse:
        same_site(request)
        try:
            account, _ = passkeys.finish_login(body.token, body.credential, origin(request), ip(request))
        except AuthError as exc:
            raise fail(exc) from None
        sid = identity.new_session(account, "passkey", ip(request), agent(request))
        return start_session(request, sid, {"account": account}, body.trust_device, body.device_label)

    @router.post("/api/v1/auth/face/begin")
    def face_begin(request: Request) -> dict:
        same_site(request)
        if identity.device_account(request.cookies.get(DEVICE_COOKIE)) is None:
            raise HTTPException(status_code=403, detail="Face sign-in works only on a device you've trusted.")
        try:
            return face.begin("login")
        except AuthError as exc:
            raise fail(exc) from None

    @router.post("/api/v1/auth/face/finish")
    def face_finish(body: FaceFrames, request: Request) -> JSONResponse:
        same_site(request)
        try:
            account = face.login(request.cookies.get(DEVICE_COOKIE), body.token, frames(body.frames), ip(request))
        except AuthError as exc:
            raise fail(exc) from None
        sid = identity.new_session(account, "face", ip(request), agent(request))
        return start_session(request, sid, {"account": account})

    @router.get("/api/v1/auth/invite/{code}")
    def invite_info(code: str) -> dict:
        info = identity.invite_info(code)
        if info is None:
            raise HTTPException(status_code=410, detail="This link has expired or was already used.")
        return info

    @router.post("/api/v1/auth/invite/accept")
    def invite_accept(body: InviteAccept, request: Request) -> JSONResponse:
        same_site(request)
        try:
            sid, codes = identity.accept_invite(body.code, body.password, ip(request), agent(request))
        except (AuthError, WeakPassword) as exc:
            raise fail(exc) from None
        account = identity.session(sid)["account_id"]
        return start_session(request, sid, {"account": account, "recovery_codes": codes},
                             body.trust_device, body.device_label)

    @router.post("/api/v1/auth/recover")
    def recover(body: Recover, request: Request) -> JSONResponse:
        same_site(request)
        try:
            sid = identity.recover(body.account, body.code, body.password, ip(request), agent(request))
        except (AuthError, WeakPassword) as exc:
            raise fail(exc) from None
        r = start_session(request, sid, {"account": body.account.strip().lower()})
        r.delete_cookie(DEVICE_COOKIE, path="/api/v1/auth")
        return r

    @router.post("/api/v1/auth/logout")
    def logout(request: Request) -> Response:
        _, sid = signed_in(request, csrf=True)
        identity.logout(sid)
        r = JSONResponse({"ok": True})
        r.delete_cookie(COOKIE)
        return r

    # -- my account -----------------------------------------------------------------------------------------
    @router.get("/api/v1/auth/me")
    def me(request: Request) -> dict:
        person, sid = signed_in(request)
        a = identity.get(person)
        s = identity.session(sid)
        return {
            "account": identity.public(a), "session": {"method": s["method"], "strong": identity.is_strong(s)},
            "csrf": csrf_token(state.auth, request.cookies.get(COOKIE)),
            "permissions": sorted(perms_of(person)),
            "sessions": identity.list_sessions(person, sid), "devices": identity.list_devices(person),
            "this_device_trusted": identity.device_account(request.cookies.get(DEVICE_COOKIE)) == person,
            "passkeys": passkeys.list(person), "face": face.enrolled(person), "face_available": face.available,
            "face_note": face.why_unavailable(), "recovery_codes_left": identity.recovery_left(person),
            "consent_text": CONSENT_TEXT,
        }

    @router.post("/api/v1/auth/confirm/password")
    def confirm_password(body: Confirm, request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        try:
            identity.throttle(f"ip:{ip(request)}")
        except AuthError as exc:
            raise fail(exc) from None
        a = identity.get(person)
        from app.identity.vault import verify_password
        if a["locked_until"] > identity.clock() or not verify_password(body.password, a["password_hash"]):
            identity._fail(a, ip(request), "confirm")
            identity.audit(person, "auth.confirm", person, "failed", "password", ip(request))
            raise HTTPException(status_code=401, detail="That password isn't right.")
        identity.mark_strong(sid)
        identity.audit(person, "auth.confirm", person, detail="password", ip=ip(request))
        return {"ok": True}

    @router.post("/api/v1/auth/confirm/passkey")
    def confirm_passkey(body: Credential, request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        try:
            account, _ = passkeys.finish_login(body.token, body.credential, origin(request), ip(request))
        except AuthError as exc:
            raise fail(exc) from None
        if account != person:
            raise HTTPException(status_code=403, detail="That passkey belongs to another account.")
        identity.mark_strong(sid)
        identity.audit(person, "auth.confirm", person, detail="passkey", ip=ip(request))
        return {"ok": True}

    @router.post("/api/v1/auth/password/change")
    def change_password(body: NewPassword, request: Request) -> dict:
        _, sid = signed_in(request, csrf=True)
        try:
            identity.change_password(sid, body.password, ip(request))
        except (AuthError, WeakPassword) as exc:
            raise fail(exc) from None
        return {"ok": True}

    @router.post("/api/v1/auth/passkeys/begin")
    def add_passkey_begin(request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        strong(sid)
        return passkeys.begin_register(person, origin(request))

    @router.post("/api/v1/auth/passkeys/finish")
    def add_passkey_finish(body: Credential, request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        strong(sid)
        try:
            return passkeys.finish_register(person, body.token, body.credential, origin(request), body.nickname)
        except AuthError as exc:
            raise fail(exc) from None

    @router.delete("/api/v1/auth/passkeys/{short_id}")
    def remove_passkey(short_id: str, request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        strong(sid)
        return {"ok": passkeys.remove(person, short_id)}

    @router.post("/api/v1/auth/face/enroll/begin")
    def face_enroll_begin(request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        strong(sid)
        try:
            return face.begin("enroll", person)
        except AuthError as exc:
            raise fail(exc) from None

    @router.post("/api/v1/auth/face/enroll/finish")
    def face_enroll_finish(body: FaceFrames, request: Request) -> JSONResponse:
        person, sid = signed_in(request, csrf=True)
        try:
            out = face.enroll(sid, body.token, frames(body.frames), body.consent, ip(request))
        except AuthError as exc:
            raise fail(exc) from None
        r = JSONResponse(dict(out, ok=True))
        if identity.device_account(request.cookies.get(DEVICE_COOKIE)) != person:
            token = identity.trust_device(sid, agent(request)[:80])
            r.set_cookie(DEVICE_COOKIE, token, max_age=DEVICE_TTL, httponly=True, secure=secure(request),
                         samesite="strict", path="/api/v1/auth")
        return r

    @router.delete("/api/v1/auth/face")
    def face_delete(request: Request) -> dict:
        person, _ = signed_in(request, csrf=True)          # deleting your own template never needs more
        return {"ok": face.delete(person, ip=ip(request))}

    @router.post("/api/v1/auth/devices/trust")
    def trust_this_device(body: Label, request: Request) -> JSONResponse:
        _, sid = signed_in(request, csrf=True)
        strong(sid)
        token = identity.trust_device(sid, body.label or agent(request)[:80])
        r = JSONResponse({"ok": True})
        r.set_cookie(DEVICE_COOKIE, token, max_age=DEVICE_TTL, httponly=True, secure=secure(request),
                     samesite="strict", path="/api/v1/auth")
        return r

    @router.delete("/api/v1/auth/devices/{short_id}")
    def forget_device(short_id: str, request: Request) -> dict:
        person, _ = signed_in(request, csrf=True)
        return {"ok": identity.forget_device(person, short_id)}

    @router.delete("/api/v1/auth/sessions/{short_id}")
    def end_session(short_id: str, request: Request) -> dict:
        person, _ = signed_in(request, csrf=True)
        return {"ok": identity.revoke_session(person, short_id)}

    @router.post("/api/v1/auth/sessions/signout-others")
    def sign_out_others(request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        return {"ok": True, "ended": identity.logout_all(person, keep=sid)}

    @router.post("/api/v1/auth/recovery-codes")
    def new_codes(request: Request) -> dict:
        person, sid = signed_in(request, csrf=True)
        strong(sid)
        return {"codes": identity.new_recovery_codes(person)}

    # -- people (needs 'manage people'; changes need a strong sign-in) --------------------------------------
    def manager(request: Request, change: bool) -> tuple[str, set[str]]:
        person, sid = signed_in(request, csrf=change)
        perms = perms_of(person)
        if "people.view" not in perms and "people.manage" not in perms:
            raise HTTPException(status_code=403, detail="Missing permission: people.view")
        if change:
            if "people.manage" not in perms:
                raise HTTPException(status_code=403, detail="Missing permission: people.manage")
            strong(sid)
        return person, perms

    @router.get("/api/v1/auth/accounts")
    def accounts(request: Request) -> dict:
        _, perms = manager(request, change=False)
        from app.wiring_accounts import LABELS
        return {"accounts": identity.list_accounts(), "roles": {r: sorted(TEMPLATES[r]) for r in ROLES},
                "labels": LABELS, "can_manage": "people.manage" in perms, "chat_role": ROLE_CHAT}

    def invite_link(request: Request, code: str) -> str:
        return f"{origin(request)}/login?invite={code}"

    @router.post("/api/v1/auth/accounts")
    def create_account(body: NewAccount, request: Request) -> dict:
        person, perms = manager(request, change=True)
        try:
            code = identity.invite(person, perms, body.account, body.name, body.role, body.email)
        except AuthError as exc:
            raise fail(exc) from None
        account = body.account.strip().lower().replace(" ", "_")
        return {"ok": True, "account": account, "invite_link": invite_link(request, code), "expires_days": 7}

    @router.patch("/api/v1/auth/accounts/{account}")
    def change_account(account: str, body: AccountChange, request: Request) -> dict:
        person, perms = manager(request, change=True)
        try:
            if body.role is not None:
                identity.set_role(person, perms, account, body.role)
            if body.grants is not None or body.denies is not None:
                a = identity.get(account) or {}
                identity.set_access(person, perms, account,
                                    body.grants if body.grants is not None else identity.store_json(a.get("grants")),
                                    body.denies if body.denies is not None else identity.store_json(a.get("denies")))
            if body.active is not None:
                identity.set_status(person, perms, account, body.active)
        except AuthError as exc:
            raise fail(exc) from None
        return {"ok": True, "account": identity.public(identity.get(account))}

    @router.post("/api/v1/auth/accounts/{account}/unlock")
    def unlock(account: str, request: Request) -> dict:
        person, perms = manager(request, change=True)
        try:
            identity.unlock(person, perms, account)
        except AuthError as exc:
            raise fail(exc) from None
        return {"ok": True}

    @router.post("/api/v1/auth/accounts/{account}/reset-link")
    def reset_link(account: str, request: Request) -> dict:
        person, perms = manager(request, change=True)
        try:
            code = identity.reset_link(person, perms, account)
        except AuthError as exc:
            raise fail(exc) from None
        return {"ok": True, "reset_link": invite_link(request, code), "expires_hours": 24}

    @router.delete("/api/v1/auth/accounts/{account}")
    def delete_account(account: str, request: Request) -> dict:
        person, perms = manager(request, change=True)
        try:
            identity.delete_account(person, perms, account)
        except AuthError as exc:
            raise fail(exc) from None
        return {"ok": True}

    @router.get("/api/v1/auth/audit")
    def audit(request: Request, limit: int = 100) -> dict:
        person, _ = signed_in(request)
        everyone = "people.manage" in perms_of(person)
        rows = identity.audit_log(min(max(limit, 1), 500), None if everyone else person)
        return {"entries": rows, "scope": "everyone" if everyone else "me"}

    return router

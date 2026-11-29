"""Usuarios, contraseñas (Argon2), sesiones, 2FA (TOTP) y limitación de intentos."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from collections import defaultdict, deque
from urllib.parse import quote

import qrcode
import qrcode.image.svg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request

from . import db
from .config import settings

COOKIE = "homekit_session"
MAX_FAILS, WINDOW = 5, 15 * 60
ph = PasswordHasher()
_DUMMY = ph.hash("dummy-password-for-timing")
_fails: dict[str, deque] = defaultdict(deque)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- Limitación de intentos (por IP en login, por usuario en 2FA) ----------
def _check_rate(key: str) -> None:
    fails, now = _fails[key], time.time()
    while fails and fails[0] < now - WINDOW:
        fails.popleft()
    if len(fails) >= MAX_FAILS:
        raise HTTPException(429, "Demasiados intentos. Espera unos minutos.")


def _fail(key: str) -> None:
    _fails[key].append(time.time())


# ---------- TOTP (RFC 6238, compatible con Aegis, Google Authenticator, etc.) ----------
def totp_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), "sha1").digest()
    o = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_verify(secret: str, code: str, last_step: int | None) -> int | None:
    """Devuelve el paso válido (±30 s de margen) o None. Rechaza códigos ya usados (replay)."""
    now = int(time.time() // 30)
    for step in (now - 1, now, now + 1):
        if step > (last_step or -1) and hmac.compare_digest(totp_at(secret, step), code):
            return step
    return None


# ---------- Usuarios ----------
def _check_password(password: str) -> None:
    if len(password) < 10:
        raise ValueError("La contraseña debe tener al menos 10 caracteres")


def _user(uid: int):
    rows = db.q("SELECT * FROM users WHERE id=?", (uid,))
    if not rows:
        raise ValueError("Usuario no encontrado")
    return rows[0]


def _password_ok(row, password: str) -> bool:
    try:
        return ph.verify(row["pw_hash"], password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def _set_hash(uid: int, password: str) -> None:
    _check_password(password)
    db.q("UPDATE users SET pw_hash=? WHERE id=?", (ph.hash(password), uid))
    db.q("DELETE FROM sessions WHERE user_id=?", (uid,))  # cierra todas las sesiones abiertas


def create_user(username: str, password: str, role: str = "user") -> None:
    if role not in ("admin", "user"):
        raise ValueError("Rol inválido")
    _check_password(password)
    db.q("INSERT INTO users(username,pw_hash,role,created) VALUES(?,?,?,?)",
         (username, ph.hash(password), role, time.time()))


def _uid(username: str) -> int | None:
    rows = db.q("SELECT id FROM users WHERE username=?", (username,))
    return rows[0]["id"] if rows else None


def set_password(username: str, password: str) -> bool:
    uid = _uid(username)
    if uid is None:
        return False
    _set_hash(uid, password)
    return True


def change_password(uid: int, old: str, new: str) -> None:
    key = f"user:{uid}"
    _check_rate(key)
    if not _password_ok(_user(uid), old):
        _fail(key)
        raise ValueError("La contraseña actual no es correcta")
    _set_hash(uid, new)


def totp_setup(uid: int, username: str) -> dict:
    if _user(uid)["totp_enabled"]:
        raise ValueError("La 2FA ya está activada; desactívala primero")
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    db.q("UPDATE users SET totp_secret=?, totp_last=NULL WHERE id=?", (secret, uid))
    uri = f"otpauth://totp/HomeKit:{quote(username)}?secret={secret}&issuer=HomeKit"
    svg = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage).to_string()
    return {"secret": secret, "uri": uri, "qr": "data:image/svg+xml;base64," + base64.b64encode(svg).decode()}


def totp_enable(uid: int, code: str) -> None:
    key = f"user:{uid}"
    _check_rate(key)
    u = _user(uid)
    if u["totp_enabled"] or not u["totp_secret"]:
        raise ValueError("Primero genera el código QR")
    step = totp_verify(u["totp_secret"], code, None)
    if step is None:
        _fail(key)
        raise ValueError("Código incorrecto. Revisa que la hora del móvil sea correcta.")
    db.q("UPDATE users SET totp_enabled=1, totp_last=? WHERE id=?", (step, uid))


def totp_disable(uid: int, password: str, code: str) -> None:
    key = f"user:{uid}"
    _check_rate(key)
    u = _user(uid)
    if not u["totp_enabled"] or not _password_ok(u, password) or \
            totp_verify(u["totp_secret"], code, u["totp_last"]) is None:
        _fail(key)
        raise ValueError("Contraseña o código incorrectos")
    reset_totp(uid)


def reset_totp(uid: int) -> None:
    db.q("UPDATE users SET totp_secret=NULL, totp_enabled=0, totp_last=NULL WHERE id=?", (uid,))


def reset_totp_by_name(username: str) -> bool:
    uid = _uid(username)
    if uid is not None:
        reset_totp(uid)
    return uid is not None


# ---------- Sesiones ----------
def login(username: str, password: str, ip: str, code: str | None = None) -> tuple[str, dict]:
    _check_rate(ip)
    rows = db.q("SELECT * FROM users WHERE username=?", (username,))
    try:
        # Verificamos siempre (aunque el usuario no exista) para no filtrar qué usuarios existen
        ph.verify(rows[0]["pw_hash"] if rows else _DUMMY, password)
        if not rows:
            raise VerifyMismatchError
    except (VerifyMismatchError, InvalidHashError):
        _fail(ip)
        db.audit(username, "login_failed", ip)
        raise HTTPException(401, "Usuario o contraseña incorrectos")

    u = rows[0]
    if u["totp_enabled"]:
        if not code:
            raise HTTPException(401, "totp_required")
        step = totp_verify(u["totp_secret"], code, u["totp_last"])
        if step is None:
            _fail(ip)
            db.audit(username, "login_failed_2fa", ip)
            raise HTTPException(401, "Código 2FA incorrecto")
        db.q("UPDATE users SET totp_last=? WHERE id=?", (step, u["id"]))

    _fails.pop(ip, None)
    now = time.time()
    token = secrets.token_urlsafe(32)
    db.q("DELETE FROM sessions WHERE expires<?", (now,))
    db.q("INSERT INTO sessions(token_hash,user_id,expires) VALUES(?,?,?)",
         (_h(token), u["id"], now + settings.session_hours * 3600))
    return token, {"id": u["id"], "username": u["username"], "role": u["role"], "totp_enabled": u["totp_enabled"]}


def logout(token: str | None) -> None:
    if token:
        db.q("DELETE FROM sessions WHERE token_hash=?", (_h(token),))


def user_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    rows = db.q("SELECT u.id,u.username,u.role,u.totp_enabled FROM sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.expires>?", (_h(token), time.time()))
    return dict(rows[0]) if rows else None


def current_user(request: Request) -> dict:
    user = user_from_token(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "No autenticado")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Solo administradores")
    return user

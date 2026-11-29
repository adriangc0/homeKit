"""Usuarios, contraseñas (Argon2), sesiones y limitación de intentos de login."""
import hashlib
import secrets
import time
from collections import defaultdict, deque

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


def _check_password(password: str) -> None:
    if len(password) < 10:
        raise ValueError("La contraseña debe tener al menos 10 caracteres")


def create_user(username: str, password: str, role: str = "user") -> None:
    if role not in ("admin", "user"):
        raise ValueError("Rol inválido")
    _check_password(password)
    db.q("INSERT INTO users(username,pw_hash,role,created) VALUES(?,?,?,?)",
         (username, ph.hash(password), role, time.time()))


def set_password(username: str, password: str) -> bool:
    _check_password(password)
    rows = db.q("SELECT id FROM users WHERE username=?", (username,))
    if not rows:
        return False
    db.q("UPDATE users SET pw_hash=? WHERE id=?", (ph.hash(password), rows[0]["id"]))
    db.q("DELETE FROM sessions WHERE user_id=?", (rows[0]["id"],))  # cierra sesiones abiertas
    return True


def login(username: str, password: str, ip: str) -> tuple[str, dict]:
    fails = _fails[ip]
    now = time.time()
    while fails and fails[0] < now - WINDOW:
        fails.popleft()
    if len(fails) >= MAX_FAILS:
        raise HTTPException(429, "Demasiados intentos. Espera unos minutos.")

    rows = db.q("SELECT id,username,role,pw_hash FROM users WHERE username=?", (username,))
    try:
        # Verificamos siempre (aunque el usuario no exista) para no filtrar qué usuarios existen
        ph.verify(rows[0]["pw_hash"] if rows else _DUMMY, password)
        if not rows:
            raise VerifyMismatchError
    except (VerifyMismatchError, InvalidHashError):
        fails.append(now)
        db.audit(username, "login_failed", ip)
        raise HTTPException(401, "Usuario o contraseña incorrectos")

    fails.clear()
    token = secrets.token_urlsafe(32)
    db.q("DELETE FROM sessions WHERE expires<?", (now,))
    db.q("INSERT INTO sessions(token_hash,user_id,expires) VALUES(?,?,?)",
         (_h(token), rows[0]["id"], now + settings.session_hours * 3600))
    return token, {k: rows[0][k] for k in ("id", "username", "role")}


def logout(token: str | None) -> None:
    if token:
        db.q("DELETE FROM sessions WHERE token_hash=?", (_h(token),))


def user_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    rows = db.q("SELECT u.id,u.username,u.role FROM sessions s JOIN users u ON u.id=s.user_id "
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

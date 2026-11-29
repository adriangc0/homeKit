import asyncio
import json
import logging
import mimetypes
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi.concurrency import run_in_threadpool
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, db
from .automations import Engine
from .backup import Backups
from .discovery import Discovery
from .homeassistant import HomeAssistantBridge
from .config import settings
from .history import History, chartable
from .modes import MODES, Modes
from .mqtt import Hub
from .notify import Notifier
from .presence import PresenceSimulator
from .sun import sun_times

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("homekit")
mimetypes.add_type("application/manifest+json", ".webmanifest")
STATIC = Path(__file__).resolve().parent.parent / "static"
VERSION = "0.4.0"

hub = Hub()
engine = Engine(hub, settings.automations_path, settings.timezone, settings.latitude, settings.longitude)
history = History(hub, settings.history_days)
discovery = Discovery(hub, settings.discovery_prefix)
hub.read_only = settings.read_only
ha = HomeAssistantBridge(hub, settings.ha_url, settings.ha_token) if settings.ha_url and settings.ha_token else None
modes = Modes(hub)
notifier = Notifier(hub)
engine.notifier = notifier
backups = Backups(engine, hub, modes, notifier, settings.backup_dir, settings.backup_keep)
presence = PresenceSimulator(hub, engine.tz, settings.latitude, settings.longitude, settings.presence_end)
clients: dict[WebSocket, str] = {}  # websocket -> token de sesión (para revalidar)


async def broadcast(ev: dict) -> None:
    if ev["type"] == "state":
        msg = {"type": "state", "device": ev["device"], "state": ev["state"]}
    elif ev["type"] == "devices":
        msg = {"type": "devices", "devices": hub.snapshot()}
    else:
        msg = ev
    for ws in list(clients):
        try:
            await ws.send_json(msg)
        except Exception:
            clients.pop(ws, None)

hub.listeners.append(broadcast)


async def revalidate_sockets(interval: float = 30) -> None:
    """Cierra los WebSocket cuya sesión ha caducado o se ha revocado (logout, cambio de contraseña…)."""
    while True:
        await asyncio.sleep(interval)
        for ws, token in list(clients.items()):
            if not auth.user_from_token(token):
                clients.pop(ws, None)
                try:
                    await ws.close(code=1008)
                except Exception as e:  # el socket ya estaba cerrado
                    log.debug("Cierre de WebSocket revocado: %s", e)


def load_meta() -> None:
    hub.meta = {r["ieee"]: {"room": r["room"], "label": r["label"]} for r in db.q("SELECT * FROM device_meta")}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.conn()
    load_meta()
    modes.load()
    try:
        engine.load()
    except Exception as e:
        log.error("No se pudieron cargar las automatizaciones: %s", e)
    if hub.mode == "vacaciones":
        presence.start()
    coros = [hub.run(), engine.clock(), history.janitor(), notifier.janitor(), backups.scheduler(), revalidate_sockets()]
    if ha:
        coros.append(ha.run())
    tasks = [asyncio.create_task(c) for c in coros]
    yield
    for t in tasks:
        t.cancel()
    await presence.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                               "base-uri 'none'; form-action 'self'; object-src 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


@app.middleware("http")
async def security(request: Request, call_next):
    # Anti-CSRF: un formulario de otra web no puede enviar cabeceras personalizadas
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.headers.get("x-homekit") != "1":
        return JSONResponse({"detail": "Petición rechazada (CSRF)"}, status_code=403)
    resp = await call_next(request)
    resp.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/api"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


User = Annotated[dict, Depends(auth.current_user)]
Admin = Annotated[dict, Depends(auth.require_admin)]
Code = Annotated[str, Field(pattern=r"^\d{6}$")]


def bad_request(fn, *args):
    try:
        return fn(*args)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


async def mqtt_call(coro):
    try:
        return await coro
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from None


# ---------- Auth ----------
class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    code: str | None = Field(default=None, max_length=8)


@app.post("/api/auth/login")
async def login(body: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    ua = request.headers.get("user-agent", "")
    known = db.q("SELECT 1 FROM audit a JOIN users u ON u.username=a.username WHERE a.action='login' "
                 "AND a.username=? AND a.detail=? LIMIT 1", (body.username, ip))
    token, user = await run_in_threadpool(auth.login, body.username, body.password, ip, body.code, ua)
    response.set_cookie(auth.COOKIE, token, max_age=settings.session_hours * 3600, httponly=True,
                        secure=settings.cookie_secure, samesite="strict", path="/")
    first = not db.q("SELECT 1 FROM audit WHERE action='login' AND username=? LIMIT 1", (user["username"],))
    db.audit(user["username"], "login", ip)
    if not known and not first:  # el primer login de la cuenta no avisa
        await notifier.send("login", f"Nuevo inicio de sesión de {user['username']}",
                            f"Desde la IP {ip}. Si no has sido tú, cierra esa sesión en Cuenta y cambia la contraseña.",
                            "warning", key=f"login:{user['username']}:{ip}")
    return user


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    auth.logout(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.get("/api/health")
def health():
    """Para el healthcheck de Docker. Sin datos sensibles (ni versión ni dispositivos)."""
    return {"status": "ok", "mqtt": hub.connected}


@app.get("/api/me")
def me(user: User):
    return user


@app.get("/api/info")
def info(_: User):
    now = engine.now()
    times = sun_times(now.date(), settings.latitude, settings.longitude, engine.tz)
    return {"version": VERSION, "modes": MODES, "mode": hub.mode, "mqtt": hub.connected,
            "bridge": hub.bridge_online, "presence": presence.active, "read_only": hub.read_only,
            "ha": ha.connected if ha else None, "energy_price": settings.energy_price,
            "sunrise": times[0].strftime("%H:%M") if times else None,
            "sunset": times[1].strftime("%H:%M") if times else None}


# ---------- Mi cuenta: contraseña, 2FA y sesiones ----------
class PasswordIn(BaseModel):
    old: str = Field(max_length=256)
    new: str = Field(min_length=10, max_length=256)


class CodeIn(BaseModel):
    code: Code


class DisableTotpIn(BaseModel):
    password: str = Field(max_length=256)
    code: Code


@app.post("/api/me/password")
def change_password(body: PasswordIn, response: Response, user: User):
    bad_request(auth.change_password, user["id"], body.old, body.new)
    db.audit(user["username"], "password_change")
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.post("/api/me/totp/setup")
def totp_setup(user: User):
    return bad_request(auth.totp_setup, user["id"], user["username"])


@app.post("/api/me/totp/enable")
def totp_enable(body: CodeIn, user: User):
    bad_request(auth.totp_enable, user["id"], body.code)
    db.audit(user["username"], "2fa_enabled")
    return {"ok": True}


@app.post("/api/me/totp/disable")
def totp_disable(body: DisableTotpIn, user: User):
    bad_request(auth.totp_disable, user["id"], body.password, body.code)
    db.audit(user["username"], "2fa_disabled")
    return {"ok": True}


@app.get("/api/me/sessions")
def my_sessions(request: Request, user: User):
    return auth.list_sessions(user["id"], request.cookies.get(auth.COOKIE))


@app.delete("/api/me/sessions/{sid}")
def revoke_session(sid: int, user: User):
    if not auth.revoke_session(user["id"], sid):
        raise HTTPException(404, "Sesión no encontrada")
    db.audit(user["username"], "session_revoke", str(sid))
    return {"ok": True}


@app.post("/api/me/sessions/revoke-others")
def revoke_others(request: Request, user: User):
    auth.revoke_others(user["id"], request.cookies.get(auth.COOKIE))
    db.audit(user["username"], "session_revoke_others")
    return {"ok": True}


# ---------- Modos de casa ----------
class ModeIn(BaseModel):
    mode: Literal[tuple(MODES)]  # type: ignore[valid-type]


@app.put("/api/mode")
async def set_mode(body: ModeIn, user: User):
    old = await modes.set(body.mode)
    db.audit(user["username"], "mode", f"{old} -> {body.mode}")
    return {"mode": hub.mode, "presence": presence.active}


# ---------- Dispositivos ----------
@app.get("/api/devices")
def devices(_: User):
    return hub.snapshot()


@app.post("/api/devices/{name:path}/set")
async def set_device(name: str, body: dict[str, Any], user: User):
    payload = await mqtt_call(hub.set_device(name, body))
    db.audit(user["username"], "set", f"{name} {json.dumps(payload)}")
    return {"ok": True}


class MetaIn(BaseModel):
    room: str | None = Field(default=None, max_length=40)
    label: str | None = Field(default=None, max_length=60)


def _device(name: str) -> dict:
    dev = hub.devices.get(name)
    if not dev:
        raise HTTPException(404, "Dispositivo desconocido")
    return dev


@app.put("/api/devices/{name:path}/meta")
async def set_meta(name: str, body: MetaIn, user: Admin):
    dev = _device(name)
    if not dev.get("ieee"):
        raise HTTPException(400, "El dispositivo no tiene dirección IEEE")
    room, label = (body.room or "").strip() or None, (body.label or "").strip() or None
    db.q("INSERT INTO device_meta(ieee,room,label) VALUES(?,?,?) "
         "ON CONFLICT(ieee) DO UPDATE SET room=excluded.room, label=excluded.label", (dev["ieee"], room, label))
    load_meta()
    db.audit(user["username"], "device_meta", f"{name}: {room} / {label}")
    await broadcast({"type": "devices"})
    return hub.device_view(name)


@app.post("/api/devices/{name:path}/remove")
async def remove_device(name: str, user: Admin):
    _device(name)
    await mqtt_call(hub.publish(f"{hub.base}/bridge/request/device/remove", {"id": name}))
    db.audit(user["username"], "device_remove", name)
    return {"ok": True}


@app.get("/api/history/{name:path}")
def device_history(name: str, user: User, property: str, hours: int = Query(24, ge=1, le=24 * 90)):
    dev = _device(name)
    if not any(f["property"] == property and chartable(f) for f in dev["features"]):
        raise HTTPException(404, "Sin histórico para esa propiedad")
    return history.query(name, property, hours)


@app.get("/api/energy")
def energy(_: User):
    now = time.time()
    today = engine.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    out = []
    for name, dev in hub.devices.items():
        if not any(f["property"] == "power" and f.get("type") == "numeric" for f in dev["features"]):
            continue
        k30 = history.energy_kwh(name, "power", now - 30 * 86400, now)
        out.append({"device": name, "label": hub.meta.get(dev.get("ieee") or "", {}).get("label"),
                    "power": hub.states.get(name, {}).get("power"),
                    "today": history.energy_kwh(name, "power", today, now),
                    "week": history.energy_kwh(name, "power", now - 7 * 86400, now),
                    "month": k30, "cost_month": round(k30 * settings.energy_price, 2)})
    return out


class PermitIn(BaseModel):
    seconds: int = Field(ge=0, le=254)


@app.post("/api/bridge/permit_join")
async def permit_join(body: PermitIn, user: Admin):
    await mqtt_call(hub.publish(f"{hub.base}/bridge/request/permit_join", {"time": body.seconds}))
    db.audit(user["username"], "permit_join", f"{body.seconds}s")
    return {"ok": True}


# ---------- Automatizaciones y escenas ----------
@app.get("/api/automations")
def automations(_: User):
    return engine.summary()


@app.get("/api/automations/rules")
def get_rules(_: Admin):
    return engine.rules


@app.put("/api/automations/rules")
def put_rules(body: list[dict[str, Any]], user: Admin):
    try:
        engine.save(body)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from None
    db.audit(user["username"], "automations_save", f"{len(body)} reglas")
    return engine.rules


@app.post("/api/automations/reload")
async def reload_automations(user: Admin):
    try:
        engine.load()
    except Exception as e:
        raise HTTPException(400, f"Error en automations.yaml: {e}") from None
    db.audit(user["username"], "automations_reload")
    return engine.summary()


@app.post("/api/automations/{rid}/run")
async def run_automation(rid: str, user: User):
    if not engine.run_manual(rid):
        raise HTTPException(404, "No existe")
    db.audit(user["username"], "automation_run", rid)
    return {"ok": True}


# ---------- Avisos ----------
class NotifySettingsIn(BaseModel):
    events: dict[str, bool] | None = None
    url: str | None = Field(default=None, max_length=300)
    topic: str | None = Field(default=None, max_length=64)
    token: str | None = Field(default=None, max_length=200)


@app.get("/api/notifications")
def notifications(_: User, limit: int = Query(50, ge=1, le=200)):
    return notifier.inbox(limit)


@app.post("/api/notifications/read-all")
def notifications_read(_: User):
    notifier.mark_all_read()
    return {"ok": True}


@app.get("/api/notify/settings")
def notify_settings(_: Admin):
    return notifier.public_settings()


@app.put("/api/notify/settings")
def save_notify_settings(body: NotifySettingsIn, user: Admin):
    bad_request(notifier.save_settings, body.events, body.url, body.topic, body.token)
    db.audit(user["username"], "notify_settings")
    return notifier.public_settings()


@app.post("/api/notify/test")
async def notify_test(user: Admin):
    r = await notifier.send("automation", "Aviso de prueba", f"Enviado por {user['username']} desde el panel de HomeKit.",
                            "info", force=True)
    return {"ntfy": r["ntfy"]}


# ---------- Copias de seguridad (admin) ----------
@app.get("/api/backup")
def export_backup(user: Admin):
    db.audit(user["username"], "backup_export")
    name = f"homekit-config-{time.strftime('%Y%m%d')}.json"
    return JSONResponse(backups.export(), headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/backup/restore")
async def restore_backup(body: dict[str, Any], user: Admin):
    try:
        summary = await backups.restore(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    db.audit(user["username"], "backup_restore", json.dumps(summary))
    return summary


@app.get("/api/backups")
def list_backups(_: Admin):
    return backups.list()


@app.post("/api/backups")
async def create_backup(user: Admin):
    try:
        path = await asyncio.to_thread(backups.snapshot)
    except OSError as e:
        raise HTTPException(500, f"No se pudo crear la copia: {e}") from None
    db.audit(user["username"], "backup_snapshot", path.name)
    return backups.list()


# ---------- Usuarios y auditoría (admin) ----------
class UserIn(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{3,32}$")
    password: str = Field(min_length=10, max_length=256)
    role: Literal["admin", "user"] = "user"


class RoleIn(BaseModel):
    role: Literal["admin", "user"]


def _other_admins(uid: int) -> int:
    return db.q("SELECT COUNT(*) n FROM users WHERE role='admin' AND id<>?", (uid,))[0]["n"]


def _target(uid: int) -> dict:
    rows = db.q("SELECT id, username, role FROM users WHERE id=?", (uid,))
    if not rows:
        raise HTTPException(404, "Usuario no encontrado")
    return dict(rows[0])


@app.get("/api/users")
def list_users(_: Admin):
    return [dict(r) for r in db.q("SELECT id,username,role,created,totp_enabled FROM users ORDER BY username")]


@app.post("/api/users")
def create_user(body: UserIn, user: Admin):
    try:
        auth.create_user(body.username, body.password, body.role)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "El usuario ya existe") from None
    db.audit(user["username"], "user_create", f"{body.username} ({body.role})")
    return {"ok": True}


@app.patch("/api/users/{uid}")
def set_role(uid: int, body: RoleIn, user: Admin):
    target = _target(uid)
    if target["role"] == "admin" and body.role != "admin" and not _other_admins(uid):
        raise HTTPException(400, "Debe quedar al menos un administrador")
    db.q("UPDATE users SET role=? WHERE id=?", (body.role, uid))
    db.audit(user["username"], "user_role", f"{target['username']} -> {body.role}")
    return {"ok": True}


@app.post("/api/users/{uid}/reset-2fa")
def admin_reset_2fa(uid: int, user: Admin):
    target = _target(uid)
    auth.reset_totp(uid)
    db.audit(user["username"], "user_reset_2fa", target["username"])
    return {"ok": True}


@app.delete("/api/users/{uid}")
def delete_user(uid: int, user: Admin):
    if uid == user["id"]:
        raise HTTPException(400, "No puedes borrarte a ti mismo")
    target = _target(uid)
    db.q("DELETE FROM users WHERE id=?", (uid,))
    db.audit(user["username"], "user_delete", target["username"])
    return {"ok": True}


@app.get("/api/audit")
def audit_log(_: Admin, limit: int = Query(200, ge=1, le=1000)):
    return [dict(r) for r in db.q("SELECT ts,username,action,detail FROM audit ORDER BY id DESC LIMIT ?", (limit,))]


# ---------- Tiempo real ----------
@app.websocket("/api/ws")
async def ws_endpoint(ws: WebSocket):
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        await ws.close(code=1008)  # evita secuestro de WebSocket desde otra web
        return
    token = ws.cookies.get(auth.COOKIE)
    if not auth.user_from_token(token):
        await ws.close(code=1008)
        return
    await ws.accept()
    clients[ws] = token
    if hub.bridge_seen:
        await ws.send_json({"type": "bridge", "online": hub.bridge_online})
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clients.pop(ws, None)


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")

import asyncio
import json
import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, db
from .automations import Engine
from .config import settings
from .mqtt import Hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("homekit")
STATIC = Path(__file__).resolve().parent.parent / "static"

hub = Hub()
engine = Engine(hub, settings.automations_path, settings.timezone)
clients: set[WebSocket] = set()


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
            clients.discard(ws)

hub.listeners.append(broadcast)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.conn()
    try:
        engine.load()
    except Exception as e:
        log.error("No se pudieron cargar las automatizaciones: %s", e)
    tasks = [asyncio.create_task(hub.run()), asyncio.create_task(engine.clock())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                               "base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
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


# ---------- Auth ----------
class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    token, user = auth.login(body.username, body.password, ip)
    response.set_cookie(auth.COOKIE, token, max_age=settings.session_hours * 3600, httponly=True,
                        secure=settings.cookie_secure, samesite="strict", path="/")
    db.audit(user["username"], "login", ip)
    return user


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    auth.logout(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(auth.current_user)):
    return user


# ---------- Dispositivos ----------
@app.get("/api/devices")
def devices(_: dict = Depends(auth.current_user)):
    return hub.snapshot()


@app.post("/api/devices/{name:path}/set")
async def set_device(name: str, body: dict[str, Any], user: dict = Depends(auth.current_user)):
    try:
        payload = await hub.set_device(name, body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    db.audit(user["username"], "set", f"{name} {json.dumps(payload)}")
    return {"ok": True}


class PermitIn(BaseModel):
    seconds: int = Field(ge=0, le=254)


@app.post("/api/bridge/permit_join")
async def permit_join(body: PermitIn, user: dict = Depends(auth.require_admin)):
    try:
        await hub.publish(f"{hub.base}/bridge/request/permit_join", {"time": body.seconds})
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    db.audit(user["username"], "permit_join", f"{body.seconds}s")
    return {"ok": True}


# ---------- Automatizaciones ----------
@app.get("/api/automations")
def automations(_: dict = Depends(auth.current_user)):
    return engine.summary()


@app.post("/api/automations/reload")
async def reload_automations(user: dict = Depends(auth.require_admin)):
    try:
        engine.load()
    except Exception as e:
        raise HTTPException(400, f"Error en automations.yaml: {e}")
    db.audit(user["username"], "automations_reload")
    return engine.summary()


@app.post("/api/automations/{rid}/run")
async def run_automation(rid: str, user: dict = Depends(auth.current_user)):
    if not engine.run_manual(rid):
        raise HTTPException(404, "No existe")
    db.audit(user["username"], "automation_run", rid)
    return {"ok": True}


# ---------- Usuarios y auditoría (admin) ----------
class UserIn(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{3,32}$")
    password: str = Field(min_length=10, max_length=256)
    role: Literal["admin", "user"] = "user"


@app.get("/api/users")
def list_users(_: dict = Depends(auth.require_admin)):
    return [dict(r) for r in db.q("SELECT id,username,role,created FROM users ORDER BY username")]


@app.post("/api/users")
def create_user(body: UserIn, user: dict = Depends(auth.require_admin)):
    try:
        auth.create_user(body.username, body.password, body.role)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "El usuario ya existe")
    db.audit(user["username"], "user_create", f"{body.username} ({body.role})")
    return {"ok": True}


@app.delete("/api/users/{uid}")
def delete_user(uid: int, user: dict = Depends(auth.require_admin)):
    if uid == user["id"]:
        raise HTTPException(400, "No puedes borrarte a ti mismo")
    db.q("DELETE FROM users WHERE id=?", (uid,))
    db.audit(user["username"], "user_delete", str(uid))
    return {"ok": True}


@app.get("/api/audit")
def audit_log(_: dict = Depends(auth.require_admin)):
    return [dict(r) for r in db.q("SELECT ts,username,action,detail FROM audit ORDER BY id DESC LIMIT 200")]


# ---------- Tiempo real ----------
@app.websocket("/api/ws")
async def ws_endpoint(ws: WebSocket):
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        await ws.close(code=1008)  # evita secuestro de WebSocket desde otra web
        return
    if not auth.user_from_token(ws.cookies.get(auth.COOKIE)):
        await ws.close(code=1008)
        return
    await ws.accept()
    clients.add(ws)
    await ws.send_json({"type": "bridge", "online": hub.bridge_online})
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")

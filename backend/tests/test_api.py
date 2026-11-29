"""Tests de la API completa con TestClient: permisos, validación, seguridad y funcionalidades."""
import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import auth, db, main
from app.simulator import DEVICES, STATE

H = {"X-HomeKit": "1"}
ADMIN, ADMIN_PW = "root", "admin-password-123"
published: list = []
REVALIDATE = main.revalidate_sockets  # original, antes de que el fixture lo sustituya


async def _noop(*a, **kw):
    return None


async def _publish(topic, payload):
    published.append((topic, payload))


@pytest.fixture(scope="module")
def client():
    mp = pytest.MonkeyPatch()
    for obj, name in ((main.hub, "run"), (main.engine, "clock"), (main.history, "janitor"),
                      (main.notifier, "janitor"), (main.backups, "scheduler")):
        mp.setattr(obj, name, _noop)
    mp.setattr(main, "revalidate_sockets", _noop)
    mp.setattr(main.hub, "publish", _publish)
    db.conn()
    if auth._uid(ADMIN) is None:  # el fixture lo reutilizan varios módulos
        auth.create_user(ADMIN, ADMIN_PW, "admin")
    with TestClient(main.app) as c:
        c.portal.call(main.hub.handle, "zigbee2mqtt/bridge/devices", json.dumps(DEVICES).encode())
        c.portal.call(main.hub.handle, "zigbee2mqtt/bridge/state", b'{"state":"online"}')
        for name, st in STATE.items():
            c.portal.call(main.hub.handle, f"zigbee2mqtt/{name}", json.dumps(st).encode())
            c.portal.call(main.hub.handle, f"zigbee2mqtt/{name}/availability", b'{"state":"online"}')
        r = c.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PW}, headers=H)
        assert r.status_code == 200
        yield c
    mp.undo()


def make_user(name, role="user", pw="user-password-123"):
    auth.create_user(name, pw, role)
    c = TestClient(main.app)
    assert c.post("/api/auth/login", json={"username": name, "password": pw}, headers=H).status_code == 200
    return c


def test_security_headers_csrf_and_auth(client):
    r = client.get("/")
    assert r.status_code == 200 and "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert client.post("/api/auth/logout").status_code == 403  # sin cabecera anti-CSRF
    anon = TestClient(main.app)
    for path in ("/api/devices", "/api/me", "/api/info", "/api/energy", "/api/automations"):
        assert anon.get(path).status_code == 401
    assert client.get("/api/devices").headers["cache-control"] == "no-store"
    assert client.get("/manifest.webmanifest").headers["content-type"].startswith("application/manifest+json")


def test_me_and_info(client):
    assert client.get("/api/me").json()["username"] == ADMIN
    info = client.get("/api/info").json()
    assert info["mode"] == "casa" and "vacaciones" in info["modes"] and info["bridge"] is True
    assert info["sunrise"] < info["sunset"]


def test_devices_and_commands(client):
    devs = {d["name"]: d for d in client.get("/api/devices").json()}
    assert devs["luz_salon"]["kind"] == "light" and devs["sensor_pasillo"]["kind"] == "sensor"
    published.clear()
    assert client.post("/api/devices/luz_salon/set", json={"state": "ON", "brightness": 100}, headers=H).status_code == 200
    assert published == [("zigbee2mqtt/luz_salon/set", {"state": "ON", "brightness": 100})]
    assert client.post("/api/devices/luz_salon/set", json={"brightness": 999}, headers=H).status_code == 400
    assert client.post("/api/devices/sensor_pasillo/set", json={"temperature": 5}, headers=H).status_code == 400
    assert client.post("/api/devices/nope/set", json={"state": "ON"}, headers=H).status_code == 400


def test_mqtt_down_returns_503(client, monkeypatch):
    async def down(*a):
        raise RuntimeError("MQTT no conectado")
    monkeypatch.setattr(main.hub, "publish", down)
    assert client.post("/api/devices/luz_salon/set", json={"state": "ON"}, headers=H).status_code == 503
    assert client.post("/api/bridge/permit_join", json={"seconds": 10}, headers=H).status_code == 503


def test_device_meta_and_remove(client):
    user = make_user("meta_user")
    assert user.put("/api/devices/luz_salon/meta", json={"room": "Salón"}, headers=H).status_code == 403
    r = client.put("/api/devices/luz_salon/meta", json={"room": " Salón ", "label": "Lámpara"}, headers=H)
    assert r.status_code == 200 and r.json()["room"] == "Salón" and r.json()["label"] == "Lámpara"
    assert client.put("/api/devices/nope/meta", json={"room": "x"}, headers=H).status_code == 404
    assert client.put("/api/devices/luz_salon/meta", json={"room": "x" * 41}, headers=H).status_code == 422
    published.clear()
    assert client.post("/api/devices/luz_salon/remove", headers=H).status_code == 200
    assert published == [("zigbee2mqtt/bridge/request/device/remove", {"id": "luz_salon"})]
    assert client.post("/api/devices/nope/remove", headers=H).status_code == 404


def test_device_meta_without_ieee(client):
    main.hub.devices["sin_ieee"] = {"name": "sin_ieee", "ieee": None, "features": []}
    try:
        assert client.put("/api/devices/sin_ieee/meta", json={"room": "x"}, headers=H).status_code == 400
    finally:
        del main.hub.devices["sin_ieee"]


def test_permit_join(client):
    published.clear()
    assert client.post("/api/bridge/permit_join", json={"seconds": 120}, headers=H).status_code == 200
    assert published == [("zigbee2mqtt/bridge/request/permit_join", {"time": 120})]
    assert client.post("/api/bridge/permit_join", json={"seconds": 999}, headers=H).status_code == 422


def test_history_and_energy(client):
    client.portal.call(main.hub.handle, "zigbee2mqtt/sensor_pasillo", b'{"temperature": 23.5}')
    pts = client.get("/api/history/sensor_pasillo?property=temperature&hours=1").json()
    assert pts and 21.5 <= pts[-1][1] <= 23.5  # media del intervalo de agregación
    assert client.get("/api/history/sensor_pasillo?property=nope").status_code == 404
    assert client.get("/api/history/nope?property=x").status_code == 404
    assert client.get("/api/history/sensor_pasillo?property=temperature&hours=0").status_code == 422
    now = time.time()
    db.many("INSERT INTO history(device,property,ts,value) VALUES(?,?,?,?)",
            [("enchufe_tele", "power", now - 7200, 1000.0), ("enchufe_tele", "power", now - 3600, 0.0)])
    e = {r["device"]: r for r in client.get("/api/energy").json()}
    assert e["enchufe_tele"]["month"] >= 1.0 and e["enchufe_tele"]["cost_month"] > 0
    assert "luz_salon" not in e


def test_automations_crud(client, tmp_tmp):
    summary = client.get("/api/automations").json()
    assert any(a["trigger"] is None for a in summary)  # hay escenas
    rules = client.get("/api/automations/rules").json()
    rules.append({"id": "nueva", "name": "Nueva", "trigger": {"sun": "sunset", "offset": -10},
                  "actions": [{"device": "luz_salon", "set": {"state": True}}]})
    r = client.put("/api/automations/rules", json=rules, headers=H)
    assert r.status_code == 200 and r.json()[-1]["actions"][0]["set"] == {"state": "ON"}  # normalizado
    assert (tmp_tmp / "automations.yaml.bak").exists()
    assert "id: nueva" in (tmp_tmp / "automations.yaml").read_text(encoding="utf-8")
    bad = rules + [{"id": "x", "actions": [{"device": "nope", "set": {"state": "ON"}}]}]
    assert "desconocido" in client.put("/api/automations/rules", json=bad, headers=H).json()["detail"]
    bad = rules + [{"id": "y", "actions": [{"device": "luz_salon", "set": {"brightness": 999}}]}]
    assert client.put("/api/automations/rules", json=bad, headers=H).status_code == 400
    assert client.post("/api/automations/nueva/run", headers=H).status_code == 200
    assert client.post("/api/automations/nope/run", headers=H).status_code == 404
    assert client.post("/api/automations/reload", headers=H).status_code == 200
    user = make_user("auto_user")
    assert user.get("/api/automations/rules").status_code == 403
    assert user.put("/api/automations/rules", json=[], headers=H).status_code == 403
    assert user.post("/api/automations/nueva/run", headers=H).status_code == 200  # ejecutar sí puede


def test_reload_broken_file(client, tmp_tmp):
    path = tmp_tmp / "automations.yaml"
    good = path.read_text(encoding="utf-8")
    path.write_text("- id: x\n  trigger: {time: 10:00}\n  actions: [{delay: 1}]\n", encoding="utf-8")
    try:
        assert "comillas" in client.post("/api/automations/reload", headers=H).json()["detail"]
    finally:
        path.write_text(good, encoding="utf-8")
        client.post("/api/automations/reload", headers=H)


def test_modes_and_presence(client):
    r = client.put("/api/mode", json={"mode": "vacaciones"}, headers=H)
    assert r.json() == {"mode": "vacaciones", "presence": True}
    assert db.kv_get("mode") == "vacaciones"
    r = client.put("/api/mode", json={"mode": "casa"}, headers=H)
    assert r.json() == {"mode": "casa", "presence": False}
    assert client.put("/api/mode", json={"mode": "fiesta"}, headers=H).status_code == 422


def test_users_admin(client):
    assert client.post("/api/users", json={"username": "pepe", "password": "contraseña-pepe"}, headers=H).status_code == 200
    assert client.post("/api/users", json={"username": "pepe", "password": "contraseña-pepe"}, headers=H).status_code == 409
    assert client.post("/api/users", json={"username": "x", "password": "corta"}, headers=H).status_code == 422
    users = {u["username"]: u for u in client.get("/api/users").json()}
    pid, rid = users["pepe"]["id"], users[ADMIN]["id"]
    assert client.patch(f"/api/users/{pid}", json={"role": "admin"}, headers=H).status_code == 200
    assert client.patch(f"/api/users/{pid}", json={"role": "user"}, headers=H).status_code == 200
    assert client.post(f"/api/users/{pid}/reset-2fa", headers=H).status_code == 200
    assert client.delete(f"/api/users/{rid}", headers=H).status_code == 400  # no a sí mismo
    assert client.delete(f"/api/users/{pid}", headers=H).status_code == 200
    assert client.delete(f"/api/users/{pid}", headers=H).status_code == 404
    assert client.patch("/api/users/99999", json={"role": "user"}, headers=H).status_code == 404
    user = make_user("plain")
    for method, path in (("get", "/api/users"), ("get", "/api/audit"), ("delete", f"/api/users/{rid}")):
        assert getattr(user, method)(path, headers=H).status_code == 403
    assert any(a["action"] == "user_delete" for a in client.get("/api/audit?limit=50").json())


def test_last_admin_cannot_be_demoted(client):
    admins = [u for u in client.get("/api/users").json() if u["role"] == "admin"]
    for u in admins:
        if u["username"] != ADMIN:
            client.patch(f"/api/users/{u['id']}", json={"role": "user"}, headers=H)
    rid = next(u["id"] for u in admins if u["username"] == ADMIN)
    r = client.patch(f"/api/users/{rid}", json={"role": "user"}, headers=H)
    assert r.status_code == 400 and "administrador" in r.json()["detail"]


def test_sessions(client):
    other = TestClient(main.app)
    other.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PW}, headers=H)
    sessions = client.get("/api/me/sessions").json()
    assert sum(s["current"] for s in sessions) == 1 and len(sessions) >= 2
    other_id = next(s["id"] for s in sessions if not s["current"])
    assert client.delete(f"/api/me/sessions/{other_id}", headers=H).status_code == 200
    assert other.get("/api/me").status_code == 401
    assert client.delete(f"/api/me/sessions/{other_id}", headers=H).status_code == 404
    other.post("/api/auth/login", json={"username": ADMIN, "password": ADMIN_PW}, headers=H)
    assert client.post("/api/me/sessions/revoke-others", headers=H).status_code == 200
    assert other.get("/api/me").status_code == 401 and client.get("/api/me").status_code == 200


def test_account_totp_and_password():
    c = make_user("cuenta", pw="cuenta-password-1")
    setup = c.post("/api/me/totp/setup", headers=H).json()
    assert setup["qr"].startswith("data:image/svg+xml;base64,") and setup["uri"].startswith("otpauth://")
    step = int(time.time() // 30)
    assert c.post("/api/me/totp/enable", json={"code": "12345"}, headers=H).status_code == 422
    assert c.post("/api/me/totp/enable", json={"code": auth.totp_at(setup["secret"], step)}, headers=H).status_code == 200
    assert c.post("/api/me/totp/setup", headers=H).status_code == 400
    r = c.post("/api/me/totp/disable", json={"password": "mal-password", "code": "000000"}, headers=H)
    assert r.status_code == 400
    r = c.post("/api/me/totp/disable", json={"password": "cuenta-password-1",
                                              "code": auth.totp_at(setup["secret"], step + 1)}, headers=H)
    assert r.status_code == 200
    assert c.post("/api/me/password", json={"old": "mal", "new": "nueva-password-1"}, headers=H).status_code == 400
    assert c.post("/api/me/password", json={"old": "cuenta-password-1", "new": "nueva-password-1"}, headers=H).status_code == 200
    assert c.get("/api/me").status_code == 401


def test_login_2fa_flow_via_api():
    auth.create_user("dos", "dos-password-12")
    uid = auth._uid("dos")
    secret = auth.totp_setup(uid, "dos")["secret"]
    step = int(time.time() // 30)
    auth.totp_enable(uid, auth.totp_at(secret, step))
    c = TestClient(main.app)
    r = c.post("/api/auth/login", json={"username": "dos", "password": "dos-password-12"}, headers=H)
    assert r.status_code == 401 and r.json()["detail"] == "totp_required"
    r = c.post("/api/auth/login", json={"username": "dos", "password": "dos-password-12",
                                        "code": auth.totp_at(secret, step + 1)}, headers=H)
    assert r.status_code == 200
    assert c.post("/api/auth/logout", headers=H).status_code == 200 and c.get("/api/me").status_code == 401


def test_websocket(client):
    with client.websocket_connect("/api/ws") as ws:
        assert ws.receive_json() == {"type": "bridge", "online": True}
        client.portal.call(main.hub.handle, "zigbee2mqtt/luz_pasillo", b'{"state":"ON"}')
        msg = ws.receive_json()
        while msg["type"] != "state":
            msg = ws.receive_json()
        assert msg["device"] == "luz_pasillo" and msg["state"]["state"] == "ON"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with TestClient(main.app).websocket_connect("/api/ws") as ws:
            ws.receive_json()


def test_revalidate_sockets_closes_revoked():
    class WS:
        closed = False

        async def close(self, code):
            self.closed = True
            raise RuntimeError("ya cerrado")  # el error al cerrar no debe romper el bucle

    ws = WS()
    main.clients[ws] = "token-invalido"

    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(REVALIDATE(0.001), 0.05)

    asyncio.run(run())
    assert ws.closed and ws not in main.clients


def test_broadcast_drops_dead_clients():
    class Dead:
        async def send_json(self, m):
            raise RuntimeError("desconectado")

    d = Dead()
    main.clients[d] = "x"
    asyncio.run(main.broadcast({"type": "bridge", "online": False}))
    assert d not in main.clients


def test_static_files_present():
    static = Path(main.STATIC)
    for f in ("index.html", "app.js", "style.css", "sw.js", "icon.svg", "manifest.webmanifest"):
        assert (static / f).exists()


def test_cannot_revoke_other_users_session(client):
    victim = make_user("victima_sesion")
    sid = next(x["id"] for x in victim.get("/api/me/sessions").json() if x["current"])
    assert client.delete(f"/api/me/sessions/{sid}", headers=H).status_code == 404  # IDOR bloqueado
    assert victim.get("/api/me").status_code == 200


def test_health_is_public_and_minimal():
    r = TestClient(main.app).get("/api/health")
    assert r.status_code == 200 and set(r.json()) == {"status", "mqtt"}

"""Tests de avisos: detección de eventos, tiempos de espera, ntfy (simulado), ajustes y API."""
import asyncio
import json

import httpx
import pytest
from conftest import FakeHub
from fastapi.testclient import TestClient

from app import auth, db, main
from app.automations import Engine
from app.notify import Notifier
from test_api import H, client  # noqa: F401  (fixture compartido del cliente admin)

SENT: list = []


def ntfy_factory(status=200):
    def handler(request: httpx.Request):
        SENT.append({"url": str(request.url), "auth": request.headers.get("authorization"),
                     "json": json.loads(request.content)})
        return httpx.Response(status)
    return lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)


def make(status=200, devices=None):
    hub = FakeHub(devices or {"pir": {"ieee": "0xa", "features": []}, "puerta": {"ieee": "0xb", "features": []}})
    hub.meta = {"0xa": {"label": "Sensor pasillo"}}
    n = Notifier(hub, client_factory=ntfy_factory(status))
    db.kv_set("notify", {})  # ajustes por defecto
    return hub, n


def state(dev, old, data):
    return {"type": "state", "device": dev, "old": old, "data": data, "state": {**old, **data}}


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_detects_events_with_cooldown():
    hub, n = make()
    got = []

    async def rec(ev):
        if ev["type"] == "notification":
            got.append((ev["kind"], ev["level"], ev["title"]))

    hub.listeners.append(rec)

    async def go():
        await hub.emit(state("pir", {"occupancy": False}, {"occupancy": True}))           # en casa: nada
        hub.mode = "fuera"
        await hub.emit(state("pir", {"occupancy": False}, {"occupancy": True}))           # intrusión
        await hub.emit(state("pir", {"occupancy": False}, {"occupancy": True}))           # repetido: espera
        await hub.emit(state("puerta", {"contact": True}, {"contact": False}))            # apertura
        await hub.emit(state("pir", {}, {"water_leak": True}))                            # fuga
        await hub.emit(state("pir", {}, {"battery": 9}))                                  # batería
        await hub.emit(state("pir", {}, {"battery": 50}))
        await hub.emit({"type": "availability", "device": "puerta", "available": False})
        await hub.emit({"type": "availability", "device": "puerta", "available": True})
        await hub.emit({"type": "bridge", "online": False})
        await hub.emit({"type": "devices"})

    run(go())
    assert got == [("intrusion", "alert", "Detectado movimiento: Sensor pasillo"),
                   ("intrusion", "alert", "Detectado apertura: puerta"),
                   ("hazard", "alert", "Detectado fuga de agua: Sensor pasillo"),
                   ("battery", "info", "Batería baja en Sensor pasillo"),
                   ("offline", "warning", "puerta se ha desconectado"),
                   ("offline", "warning", "Zigbee2MQTT se ha desconectado")]
    assert n.inbox(10)["unread"] >= 6


def test_ntfy_delivery_settings_and_errors():
    hub, n = make()
    SENT.clear()
    assert run(n.send("automation", "Hola", "Sin ntfy"))["ntfy"] == "sin configurar"
    n.save_settings(None, "https://ntfy.example/", "casa_123", "tk_secreto")
    pub = n.public_settings()
    assert pub["ntfy"] == {"url": "https://ntfy.example", "topic": "casa_123", "token_set": True}
    assert "tk_secreto" not in json.dumps(pub)                     # el token nunca se devuelve
    r = run(n.send("automation", "Título", "Cuerpo", "alert"))
    assert r == {"sent": True, "ntfy": "ok"}
    assert SENT[-1] == {"url": "https://ntfy.example", "auth": "Bearer tk_secreto",
                        "json": {"topic": "casa_123", "title": "Título", "message": "Cuerpo", "priority": 5,
                                 "tags": ["rotating_light"]}}
    n.save_settings({"automation": False}, None, None, None)       # token=None lo conserva
    assert run(n.send("automation", "x", "y")) == {"sent": False, "reason": "desactivado"}
    assert run(n.send("automation", "x", "y", force=True))["sent"]
    n.save_settings(None, None, None, "")
    assert not n.public_settings()["ntfy"]["token_set"]
    for bad in ((None, "ftp://x", None, None), (None, None, "tema con espacios", None), ({"inventado": True}, None, None, None)):
        with pytest.raises(ValueError):
            n.save_settings(*bad)
    failing = Notifier(FakeHub(), client_factory=ntfy_factory(500))
    db.kv_set("notify", {"ntfy": {"url": "https://ntfy.example", "topic": "t"}})
    assert run(failing.send("login", "a", "b", "nivel-raro"))["ntfy"].startswith("error")


def test_automation_notify_action(tmp_path):
    hub, n = make()
    f = tmp_path / "r.yaml"
    f.write_text(json.dumps([{"id": "aviso", "name": "Tele encendida",
                              "actions": [{"notify": "La tele sigue encendida", "level": "warning"}]}]), encoding="utf-8")
    eng = Engine(hub, str(f), "UTC")
    eng.load()
    eng.notifier = n

    async def go():
        assert eng.run_manual("aviso")
        await asyncio.sleep(0.05)

    run(go())
    item = n.inbox(1)["items"][0]
    assert (item["kind"], item["title"], item["body"], item["level"]) == ("automation", "Tele encendida", "La tele sigue encendida", "warning")
    for bad in ({"notify": ""}, {"notify": "x", "level": "urgente"}, {"notify": "x" * 301}):
        with pytest.raises(ValueError):
            eng.save([{"id": "b", "actions": [bad]}])


def test_janitor_runs():
    _, n = make()

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(n.janitor(), 0.01)

    run(go())


def test_notify_api(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.notifier, "client_factory", ntfy_factory())
    s = client.get("/api/notify/settings").json()
    assert {e["id"] for e in s["events"]} >= {"intrusion", "login"}
    r = client.put("/api/notify/settings", json={"url": "https://ntfy.example", "topic": "casa", "token": "abc"}, headers=H)
    assert r.status_code == 200 and r.json()["ntfy"]["token_set"]
    assert client.put("/api/notify/settings", json={"url": "javascript:alert(1)"}, headers=H).status_code == 400
    assert client.post("/api/notify/test", headers=H).json() == {"ntfy": "ok"}
    inbox = client.get("/api/notifications").json()
    assert inbox["items"][0]["title"] == "Aviso de prueba" and inbox["unread"] >= 1
    assert client.post("/api/notifications/read-all", headers=H).status_code == 200
    assert client.get("/api/notifications").json()["unread"] == 0
    user = TestClient(main.app)
    auth.create_user("aviso_user", "aviso-password-1")
    user.post("/api/auth/login", json={"username": "aviso_user", "password": "aviso-password-1"}, headers=H)
    assert user.get("/api/notifications").status_code == 200        # la bandeja es de toda la casa
    assert user.get("/api/notify/settings").status_code == 403
    assert user.post("/api/notify/test", headers=H).status_code == 403
    db.kv_set("notify", {})


def test_login_from_new_ip_notifies(client):  # noqa: F811
    auth.create_user("viajero", "viajero-password")
    c = TestClient(main.app)
    body = {"username": "viajero", "password": "viajero-password"}
    c.post("/api/auth/login", json=body, headers=H)                    # primer login: no avisa
    assert not any("viajero" in i["title"] for i in main.notifier.inbox(20)["items"])
    db.q("UPDATE audit SET detail='192.0.2.1' WHERE username='viajero' AND action='login'")  # simula otra IP previa
    c.post("/api/auth/login", json=body, headers=H)                    # IP "nueva": avisa
    assert any(i["title"] == "Nuevo inicio de sesión de viajero" for i in main.notifier.inbox(20)["items"])

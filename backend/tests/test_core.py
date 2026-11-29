import asyncio
import base64
import time
import os

os.environ.setdefault("DB_PATH", ":memory:")

import pytest

from app import auth
from app.automations import Engine, in_window, satisfies, validate_rules
from app.mqtt import flatten_exposes, validate_command

FEATS = flatten_exposes([
    {"type": "light", "features": [
        {"type": "binary", "property": "state", "value_on": "ON", "value_off": "OFF", "value_toggle": "TOGGLE", "access": 7},
        {"type": "numeric", "property": "brightness", "value_min": 0, "value_max": 254, "access": 7}]},
    {"type": "numeric", "property": "power", "access": 1},
])


def test_validate_command():
    assert validate_command(FEATS, {"state": True, "brightness": 10}) == {"state": "ON", "brightness": 10}
    for bad in ({"power": 5}, {"brightness": 999}, {"brightness": "x"}, {"state": "MAYBE"}, {"nope": 1}, {}):
        with pytest.raises(ValueError):
            validate_command(FEATS, bad)


def test_helpers():
    assert in_window("23:00", "20:00", "08:00") and in_window("07:59", "20:00", "08:00")
    assert not in_window("12:00", "20:00", "08:00") and in_window("12:00", "09:00", "13:00")
    assert satisfies({"to": True}, "ON") and satisfies({"above": 25}, 26) and not satisfies({"above": 25}, "x")
    with pytest.raises(ValueError, match="comillas"):
        validate_rules([{"id": "a", "trigger": {"time": 1410}, "actions": [{"delay": 1}]}])
    with pytest.raises(ValueError):
        validate_rules([{"id": True, "trigger": {"time": "10:00"}, "actions": [{"delay": 1}]}])


def test_auth():
    auth.create_user("ana", "contraseña-larga")
    with pytest.raises(ValueError):
        auth.create_user("bob", "corta")
    token, user = auth.login("ana", "contraseña-larga", "1.2.3.4")
    assert auth.user_from_token(token)["username"] == "ana"
    for _ in range(5):
        with pytest.raises(Exception) as e:
            auth.login("ana", "mal", "9.9.9.9")
        assert e.value.status_code == 401
    with pytest.raises(Exception) as e:
        auth.login("ana", "contraseña-larga", "9.9.9.9")
    assert e.value.status_code == 429  # bloqueado tras 5 fallos
    auth.set_password("ana", "otra-contraseña")
    assert auth.user_from_token(token) is None  # cambiar contraseña cierra sesiones


class FakeHub:
    def __init__(self):
        self.listeners, self.states, self.sent = [], {}, []

    async def set_device(self, name, payload):
        self.sent.append((name, payload))


def test_engine(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text("""
- id: encender
  trigger: {device: pir, property: occupancy, to: true}
  actions: [{device: luz, set: {state: "ON"}}]
- id: apagar
  trigger: {device: pir, property: occupancy, to: false, for: 0.05}
  actions: [{device: luz, set: {state: "OFF"}}]
""", encoding="utf-8")
    hub = FakeHub()
    eng = Engine(hub, str(f), "UTC")
    eng.load()

    def ev(old, new):
        return {"type": "state", "device": "pir", "old": {"occupancy": old}, "data": {"occupancy": new},
                "state": {"occupancy": new}}

    async def scenario():
        await eng.on_event({"type": "state", "device": "pir", "old": {}, "data": {"occupancy": True},
                            "state": {"occupancy": True}})
        await asyncio.sleep(0.01)
        assert hub.sent == []  # primer valor tras arrancar: no dispara
        await eng.on_event(ev(False, True))
        await asyncio.sleep(0.01)
        assert hub.sent == [("luz", {"state": "ON"})]
        await eng.on_event(ev(True, False))
        await eng.on_event(ev(False, True))  # vuelve el movimiento antes de 'for': cancela el apagado
        await asyncio.sleep(0.1)
        assert ("luz", {"state": "OFF"}) not in hub.sent
        await eng.on_event(ev(True, False))
        await asyncio.sleep(0.1)
        assert hub.sent[-1] == ("luz", {"state": "OFF"})

    asyncio.run(scenario())


def test_totp_rfc6238_vector():
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert auth.totp_at(secret, 59 // 30) == "287082"  # RFC 6238, T=59 (últimos 6 dígitos)


def test_login_2fa_and_password_change():
    auth.create_user("carla", "contraseña-larga")
    uid = auth._uid("carla")
    secret = auth.totp_setup(uid, "carla")["secret"]
    step = int(time.time() // 30)
    with pytest.raises(ValueError):
        auth.totp_enable(uid, "000000" if auth.totp_at(secret, step) != "000000" else "111111")
    auth.totp_enable(uid, auth.totp_at(secret, step))
    with pytest.raises(ValueError):
        auth.totp_setup(uid, "carla")  # no se puede regenerar con la 2FA activa

    with pytest.raises(Exception) as e:
        auth.login("carla", "contraseña-larga", "5.5.5.5")
    assert e.value.detail == "totp_required"
    with pytest.raises(Exception) as e:  # código ya usado al activar: replay rechazado
        auth.login("carla", "contraseña-larga", "5.5.5.5", auth.totp_at(secret, step))
    assert e.value.status_code == 401
    token, user = auth.login("carla", "contraseña-larga", "5.5.5.5", auth.totp_at(secret, step + 1))
    assert user["totp_enabled"] == 1

    with pytest.raises(ValueError):
        auth.change_password(uid, "incorrecta", "nueva-contraseña")
    auth.change_password(uid, "contraseña-larga", "nueva-contraseña")
    assert auth.user_from_token(token) is None
    assert auth.reset_totp_by_name("carla")
    auth.login("carla", "nueva-contraseña", "5.5.5.5")  # sin 2FA tras el reset del admin


def test_history():
    from app.history import History

    class H:
        listeners = []
        devices = {"s": {"features": [
            {"type": "numeric", "property": "temperature", "access": 1},
            {"type": "binary", "property": "state", "value_on": "ON", "value_off": "OFF", "access": 7},
            {"type": "enum", "property": "mode", "values": ["a"], "access": 7}]}}

    hist = History(H(), days=30)

    def ev(data):
        return {"type": "state", "device": "s", "old": {}, "data": data, "state": data}

    async def scenario():
        await hist.on_event(ev({"temperature": 20.5, "state": "ON", "mode": "a"}))
        await hist.on_event(ev({"temperature": 20.5, "state": "ON"}))  # sin cambios: no se guarda
        await hist.on_event(ev({"temperature": 21.0, "state": "OFF"}))

    asyncio.run(scenario())
    assert [p[1] for p in hist.query("s", "temperature", 1)] == [20.75]  # mismo intervalo -> media
    assert len(hist.query("s", "mode", 1)) == 0
    from app import db
    assert db.q("SELECT COUNT(*) n FROM history WHERE device='s'")[0]["n"] == 4

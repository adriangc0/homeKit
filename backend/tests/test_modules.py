"""Tests de módulos: MQTT, motor (sol/modos/condiciones), sol, presencia, energía, CLI y simulador."""
import asyncio
import datetime as dt
import json
import sys
import time
from zoneinfo import ZoneInfo

import aiomqtt
import pytest
from conftest import FakeClient, FakeHub, FakeMsg

from app import auth, cli, db, mqtt, simulator
from app.automations import Engine, validate_rules
from app.history import History
from app.modes import Modes
from app.presence import PresenceSimulator
from app.sun import is_night, sun_times

MADRID = ZoneInfo("Europe/Madrid")
LIGHT = {"name": "l", "ieee": "0x1", "kind": "light", "features": [
    {"type": "binary", "property": "state", "value_on": "ON", "value_off": "OFF", "access": 7},
    {"type": "numeric", "property": "brightness", "value_min": 0, "value_max": 254, "access": 7},
    {"type": "enum", "property": "effect", "values": ["blink"], "access": 2},
    {"type": "text", "property": "label", "access": 2}]}


# ---------- MQTT ----------
def test_hub_handle_all_topics():
    hub = mqtt.Hub()
    events = []

    async def rec(ev):
        events.append(ev)

    async def boom(ev):
        raise RuntimeError("listener roto")  # no debe afectar a los demás

    hub.listeners += [boom, rec]

    async def go():
        await hub.handle("otro/topic", b"{}")
        await hub.handle("zigbee2mqtt/bridge/devices", json.dumps(simulator.DEVICES).encode())
        await hub.handle("zigbee2mqtt/bridge/state", b"online")
        await hub.handle("zigbee2mqtt/bridge/event", b'{"type":"device_joined"}')
        await hub.handle("zigbee2mqtt/bridge/logging", b'{"message":"x"}')
        await hub.handle("zigbee2mqtt/luz_salon/set", b'{"state":"ON"}')
        await hub.handle("zigbee2mqtt/luz_salon/availability", b'{"state":"offline"}')
        await hub.handle("zigbee2mqtt/luz_pasillo/availability", b"online")
        await hub.handle("zigbee2mqtt/luz_salon", b'{"state":"ON"}')
        await hub.handle("zigbee2mqtt/luz_salon", b"no-json")
        await hub.handle("zigbee2mqtt/luz_salon", b"")

    asyncio.run(go())
    assert [e["type"] for e in events] == ["devices", "bridge", "bridge_event", "availability", "availability", "state"]
    assert hub.bridge_online and hub.available == {"luz_salon": False, "luz_pasillo": True}
    assert "Coordinator" not in hub.devices and hub.states["luz_salon"] == {"state": "ON"}
    assert not hub.connected


def test_hub_run_reconnects(monkeypatch):
    hub = mqtt.Hub()
    fake = FakeClient([FakeMsg("zigbee2mqtt/bridge/state", b'{"state":"online"}'),
                       FakeMsg("zigbee2mqtt/x", b'{"a":1}')])
    calls = {"n": 0}

    def factory(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return fake
        raise aiomqtt.MqttError("caído")

    async def bad_handle(topic, payload):
        if topic.endswith("/x"):
            raise ValueError("mensaje roto")  # se registra y se sigue
        await orig(topic, payload)

    orig = hub.handle
    monkeypatch.setattr(hub, "handle", bad_handle)
    monkeypatch.setattr(mqtt.aiomqtt, "Client", factory)
    sleeps = {"n": 0}

    async def fake_sleep(s):
        sleeps["n"] += 1
        if sleeps["n"] >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(mqtt.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(hub.run())
    assert fake.subscribed == ["zigbee2mqtt/#"] and hub.bridge_online and calls["n"] == 2


def test_hub_publish_and_set_device_errors():
    hub = mqtt.Hub()
    with pytest.raises(RuntimeError):
        asyncio.run(hub.publish("t", {}))
    with pytest.raises(ValueError):
        asyncio.run(hub.set_device("nope", {"state": "ON"}))
    hub.devices["l"] = LIGHT
    hub._client = FakeClient()
    assert asyncio.run(hub.set_device("l", {"effect": "blink"})) == {"effect": "blink"}
    assert hub._client.published == [("zigbee2mqtt/l/set", '{"effect": "blink"}', False)]
    for bad in ({"effect": "x"}, {"label": "x"}):
        with pytest.raises(ValueError):
            mqtt.validate_command(LIGHT["features"], bad)


# ---------- Motor de automatizaciones ----------
@pytest.mark.parametrize("rules", [
    {"no": "lista"},
    [{"id": "a b", "actions": [{"delay": 1}]}],
    [{"id": "a", "name": "x" * 81, "actions": [{"delay": 1}]}],
    [{"id": "a", "actions": [{"delay": 1}]}, {"id": "a", "actions": [{"delay": 1}]}],
    [{"id": "a", "trigger": "x", "actions": [{"delay": 1}]}],
    [{"id": "a", "trigger": {"sun": "noon"}, "actions": [{"delay": 1}]}],
    [{"id": "a", "trigger": {"mode": "fiesta"}, "actions": [{"delay": 1}]}],
    [{"id": "a", "trigger": {"device": "x"}, "actions": [{"delay": 1}]}],
    [{"id": "a", "conditions": "x", "actions": [{"delay": 1}]}],
    [{"id": "a", "conditions": [{"time_after": "25:00"}], "actions": [{"delay": 1}]}],
    [{"id": "a", "conditions": [{"weekdays": ["lun"]}], "actions": [{"delay": 1}]}],
    [{"id": "a", "conditions": [{"mode": ["fiesta"]}], "actions": [{"delay": 1}]}],
    [{"id": "a", "conditions": [{"sun": "tarde"}], "actions": [{"delay": 1}]}],
    [{"id": "a"}],
    [{"id": "a", "actions": [{"delay": -1}]}],
    [{"id": "a", "actions": [{"device": "x", "set": {}}]}],
])
def test_validate_rules_rejects(rules):
    with pytest.raises(ValueError):
        validate_rules(rules)


def make_engine(tmp_path, rules, hub=None):
    f = tmp_path / "a.yaml"
    f.write_text(json.dumps(rules), encoding="utf-8")  # JSON es YAML válido
    hub = hub or FakeHub({"l": LIGHT})
    eng = Engine(hub, str(f), "Europe/Madrid")
    eng.load()
    return eng, hub


def test_engine_conditions(tmp_path, monkeypatch):
    eng, hub = make_engine(tmp_path, [])
    noon = dt.datetime(2024, 6, 21, 12, 0, tzinfo=MADRID)  # viernes
    monkeypatch.setattr(eng, "now", lambda: noon)
    hub.states["l"] = {"brightness": 100}
    ok = [[{"time_after": "11:00", "time_before": "13:00"}], [{"weekdays": ["fri"]}], [{"mode": "casa"}],
          [{"mode": ["casa", "fuera"]}], [{"sun": "day"}], [{"device": "l", "property": "brightness", "above": 50}]]
    bad = [[{"time_after": "20:00", "time_before": "08:00"}], [{"weekdays": ["sat"]}], [{"mode": "fuera"}],
           [{"sun": "night"}], [{"device": "l", "property": "brightness", "below": 50}]]
    assert all(eng.conditions_ok(c) for c in ok)
    assert not any(eng.conditions_ok(c) for c in bad)


def test_engine_sun_and_time_triggers(tmp_path):
    rules = [{"id": "sol", "trigger": {"sun": "sunset", "offset": 15}, "actions": [{"device": "l", "set": {"state": "ON"}}]},
             {"id": "hora", "trigger": {"time": "07:00"}, "actions": [{"device": "l", "set": {"state": "OFF"}}]}]
    eng, hub = make_engine(tmp_path, rules)
    day = dt.datetime(2024, 6, 21, 0, 0, tzinfo=MADRID)
    hm = eng.sun_hm("sunset", 15, day)
    h, m = map(int, hm.split(":"))

    async def go():
        eng.tick(day.replace(hour=h, minute=m))
        eng.tick(day.replace(hour=h, minute=m, second=30))  # mismo minuto: no repite
        eng.tick(day.replace(hour=7))
        await asyncio.sleep(0.01)

    asyncio.run(go())
    assert hub.sent == [("l", {"state": "ON"}), ("l", {"state": "OFF"})]
    assert Engine(hub, "x", "UTC", lat=89.9).sun_hm("sunset", 0, dt.datetime(2024, 6, 21, tzinfo=ZoneInfo("UTC"))) is None


def test_engine_mode_trigger_numeric_triggers_and_errors(tmp_path):
    rules = [{"id": "fuera", "trigger": {"mode": "fuera"}, "actions": [{"device": "l", "set": {"state": "OFF"}}]},
             {"id": "calor", "trigger": {"device": "l", "property": "brightness", "above": 200},
              "actions": [{"delay": 0}, {"device": "l", "set": {"brightness": 100}}]},
             {"id": "off", "enabled": False, "trigger": {"device": "l", "property": "state"}, "actions": [{"delay": 0}]}]
    eng, hub = make_engine(tmp_path, rules)

    async def fail(name, payload):
        raise ValueError("fallo")

    async def go():
        await hub.emit({"type": "mode", "mode": "fuera", "old": "casa"})
        await hub.emit({"type": "availability", "device": "l", "available": True})
        ev = {"type": "state", "device": "l", "old": {"brightness": 100, "state": "OFF"},
              "data": {"brightness": 250, "state": "ON"}, "state": {"brightness": 250, "state": "ON"}}
        await hub.emit(ev)
        await asyncio.sleep(0.01)
        assert eng.summary()[1]["running"] is False and eng.summary()[2]["enabled"] is False
        hub.set_device = fail
        assert eng.run_manual("fuera") and not eng.run_manual("nope")
        await asyncio.sleep(0.01)  # la acción falla y solo se registra

    asyncio.run(go())
    assert hub.sent == [("l", {"state": "OFF"}), ("l", {"brightness": 100})]


def test_engine_clock_runs_once(tmp_path):
    eng, _ = make_engine(tmp_path, [])

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(eng.clock(), 0.01)

    asyncio.run(go())


def test_engine_save_without_known_devices(tmp_path):
    eng, hub = make_engine(tmp_path, [])
    hub.devices = {}
    eng.save([{"id": "s", "actions": [{"device": "lo-que-sea", "set": {"state": "ON"}}]}])
    assert eng.rules[0]["id"] == "s" and "id: s" in (tmp_path / "a.yaml").read_text(encoding="utf-8")


# ---------- Sol ----------
def test_sun_times_madrid_and_polar():
    rise, set_ = sun_times(dt.date(2024, 6, 21), 40.4168, -3.7038, MADRID)
    assert abs((rise - rise.replace(hour=6, minute=45)).total_seconds()) < 600
    assert abs((set_ - set_.replace(hour=21, minute=48)).total_seconds()) < 600
    assert sun_times(dt.date(2024, 12, 21), 78.2, 15.6, ZoneInfo("UTC")) is None
    assert is_night(dt.datetime(2024, 6, 21, 23, tzinfo=MADRID), 40.4, -3.7)
    assert not is_night(dt.datetime(2024, 6, 21, 12, tzinfo=MADRID), 40.4, -3.7)
    utc = ZoneInfo("UTC")
    assert is_night(dt.datetime(2024, 12, 21, 12, tzinfo=utc), 78.2, 15.6)       # noche polar
    assert not is_night(dt.datetime(2024, 6, 21, 0, tzinfo=utc), 78.2, 15.6)     # sol de medianoche
    assert not is_night(dt.datetime(2024, 12, 21, 0, tzinfo=utc), -78.2, 15.6)   # hemisferio sur


# ---------- Presencia ----------
class Rng:
    def random(self):
        return 0.0

    def choice(self, seq):
        return seq[0]

    def randint(self, a, b):
        return a


def test_presence_simulation():
    hub = FakeHub({"l": LIGHT, "s": {"kind": "sensor", "features": []}})
    sim = PresenceSimulator(hub, MADRID, 40.4, -3.7, "23:30", rng=Rng())
    night = dt.datetime(2024, 6, 21, 22, 0, tzinfo=MADRID)

    async def go():
        await sim.tick(night.replace(hour=12))           # fuera de la ventana: nada
        await sim.tick(night)                            # enciende la única luz
        await sim.tick(night + dt.timedelta(minutes=5))  # sigue encendida
        await sim.tick(night + dt.timedelta(minutes=11)) # caduca y se apaga
        await sim.tick(night)
        await hub.emit({"type": "mode", "mode": "vacaciones", "old": "casa"})
        assert sim.active
        sim.start()                                      # idempotente
        await hub.emit({"type": "mode", "mode": "casa", "old": "vacaciones"})
        assert not sim.active and not sim.on
        await hub.emit({"type": "state", "device": "l"})

    asyncio.run(go())
    assert hub.sent == [("l", {"state": "ON"}), ("l", {"state": "OFF"}), ("l", {"state": "ON"}), ("l", {"state": "OFF"})]


def test_presence_errors_and_polar_window():
    hub = FakeHub({"l": LIGHT})

    async def fail(name, payload):
        raise RuntimeError("MQTT caído")

    hub.set_device = fail
    sim = PresenceSimulator(hub, ZoneInfo("UTC"), 89.9, 0, rng=Rng())
    assert sim.window(dt.datetime(2024, 6, 21, 20, 0, tzinfo=ZoneInfo("UTC")))  # sin atardecer: desde 18:30

    async def go():
        await sim.tick(dt.datetime(2024, 6, 21, 20, 0, tzinfo=ZoneInfo("UTC")))
        sim.start()
        await asyncio.sleep(0)
        await sim.stop()

    asyncio.run(go())
    assert not sim.on


# ---------- Modos, BD, energía ----------
def test_modes_persistence():
    hub = FakeHub()
    m = Modes(hub)
    db.kv_set("mode", "inventado")
    m.load()
    assert hub.mode == "casa"
    asyncio.run(m.set("noche"))
    assert db.kv_get("mode") == "noche" and asyncio.run(m.set("noche")) == "noche"
    with pytest.raises(ValueError):
        asyncio.run(m.set("fiesta"))
    assert db.kv_get("no-existe", 42) == 42


def test_energy_integration_and_prune():
    hist = History(FakeHub(), days=1)
    now = time.time()
    db.many("INSERT INTO history(device,property,ts,value) VALUES(?,?,?,?)",
            [("p", "power", now - 10 * 3600, 500.0), ("p", "power", now - 2 * 3600, 2000.0),
             ("p", "power", now - 3600, -5.0), ("old", "power", now - 3 * 86400, 1.0)])
    # 500 W desde 'since' (punto anterior) durante 1 h (tope), 2000 W 1 h, negativo cuenta 0
    assert hist.energy_kwh("p", "power", now - 3 * 3600, now) == pytest.approx(2.5, abs=0.01)
    hist.prune()
    assert not db.q("SELECT 1 FROM history WHERE device='old'")

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(hist.janitor(), 0.01)

    asyncio.run(go())


# ---------- CLI ----------
def run_cli(monkeypatch, argv, passwords=()):
    it = iter(passwords)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(it))
    monkeypatch.setattr(sys, "argv", ["homekit", *argv])
    cli.main()


def test_cli(monkeypatch, capsys):
    run_cli(monkeypatch, ["create-user", "cli_admin", "--admin"], ["cli-password-1", "cli-password-1"])
    assert db.q("SELECT role FROM users WHERE username='cli_admin'")[0]["role"] == "admin"
    run_cli(monkeypatch, ["set-password", "cli_admin"], ["otra-password-1", "otra-password-1"])
    run_cli(monkeypatch, ["reset-2fa", "cli_admin"])
    assert "✔" in capsys.readouterr().out
    for argv, pws in ((["create-user", "x"], ["a", "b"]), (["create-user", "cli_admin"], ["cli-password-1"] * 2),
                      (["create-user", "y"], ["corta", "corta"]), (["set-password", "nadie"], ["password-123", "password-123"]),
                      (["reset-2fa", "nadie"], [])):
        with pytest.raises(SystemExit):
            run_cli(monkeypatch, argv, pws)
    assert not auth.set_password("nadie", "password-123")


# ---------- Simulador ----------
def test_simulator_apply_set():
    assert not simulator.apply_set("nope", {"state": "ON"}) and not simulator.apply_set("luz_salon", "x")
    simulator.STATE["luz_salon"]["state"] = "OFF"
    assert simulator.apply_set("luz_salon", {"state": "TOGGLE", "inventada": 1})
    assert simulator.STATE["luz_salon"]["state"] == "ON" and "inventada" not in simulator.STATE["luz_salon"]
    simulator.apply_set("enchufe_tele", {"state": "OFF"})
    assert simulator.STATE["enchufe_tele"]["power"] == 0.0


def test_simulator_wifi_device(monkeypatch):
    monkeypatch.setenv("SIM_WIFI", "1")
    fake = FakeClient([FakeMsg(simulator.ESP_CMD, b"OFF"), FakeMsg(simulator.ESP_CMD, b"???")])
    monkeypatch.setattr(simulator.aiomqtt, "Client", fake)
    asyncio.run(simulator.main())
    topics = [p[0] for p in fake.published]
    assert "homeassistant/switch/sim-esp-cocina/rele/config" in topics and simulator.ESP_CMD in fake.subscribed
    assert simulator.WIFI == {"rele": "OFF", "power": 0.0}
    simulator.WIFI["rele"] = "ON"
    calls = {"n": 0}

    async def fake_sleep(s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(simulator.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(simulator.sensors(fake))
    assert 900 <= simulator.WIFI["power"] <= 1500


def test_simulator_main_and_sensors(monkeypatch):
    fake = FakeClient([FakeMsg("zigbee2mqtt/luz_pasillo/set", b'{"state":"ON"}'),
                       FakeMsg("zigbee2mqtt/bridge/request/permit_join", b'{"time":10}'),
                       FakeMsg("zigbee2mqtt/luz_pasillo/set", b"no-json")])
    monkeypatch.setattr(simulator.aiomqtt, "Client", fake)
    asyncio.run(simulator.main())
    topics = [p[0] for p in fake.published]
    assert "zigbee2mqtt/bridge/devices" in topics and "zigbee2mqtt/bridge/response/permit_join" in topics
    assert simulator.STATE["luz_pasillo"]["state"] == "ON"

    calls = {"n": 0}

    async def fake_sleep(s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(simulator.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(simulator.random, "random", lambda: 0.0)
    simulator.STATE["enchufe_tele"]["state"] = "ON"
    before = simulator.STATE["sensor_pasillo"]["occupancy"]
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(simulator.sensors(fake))
    assert simulator.STATE["sensor_pasillo"]["occupancy"] != before


def test_login_rate_limit_per_user():
    auth.create_user("victima", "victima-password")
    for i in range(auth.MAX_FAILS_USER):  # desde IPs distintas (ataque distribuido)
        with pytest.raises(Exception):
            auth.login("victima", "mal", f"10.0.0.{i}")
    with pytest.raises(Exception) as e:
        auth.login("victima", "victima-password", "10.9.9.9")
    assert e.value.status_code == 429

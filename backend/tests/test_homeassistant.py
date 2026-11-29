"""Tests del puente con Home Assistant usando un servidor WebSocket simulado (protocolo real)."""
import asyncio
import json

import pytest

from app import mqtt
from app.homeassistant import HomeAssistantBridge

AREAS = [{"area_id": "salon", "name": "Salón"}]
DEVICES = [
    {"id": "d1", "name": "Hue color lamp", "name_by_user": "Lámpara sofá", "manufacturer": "Signify", "model": "LCT015", "area_id": "salon"},
    {"id": "d2", "name": "Sensor puerta", "manufacturer": "Aqara", "model": "MCCGQ11LM", "area_id": None},
]
ENTITIES = [
    {"entity_id": "light.lampara", "device_id": "d1"},
    {"entity_id": "binary_sensor.puerta", "device_id": "d2", "area_id": "salon"},
    {"entity_id": "sensor.puerta_battery", "device_id": "d2", "entity_category": "diagnostic", "original_device_class": "battery"},
    {"entity_id": "sensor.puerta_linkquality", "device_id": "d2", "entity_category": "diagnostic"},
    {"entity_id": "light.apagada", "device_id": "d1", "disabled_by": "user"},
]
STATES = [
    {"entity_id": "light.lampara", "state": "on", "attributes": {"friendly_name": "Lámpara", "brightness": 200,
     "supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500, "color_temp_kelvin": 2700}},
    {"entity_id": "binary_sensor.puerta", "state": "off", "attributes": {"device_class": "door"}},
    {"entity_id": "sensor.puerta_battery", "state": "87", "attributes": {"unit_of_measurement": "%", "device_class": "battery"}},
    {"entity_id": "sensor.puerta_linkquality", "state": "120", "attributes": {}},
    {"entity_id": "switch.enchufe", "state": "off", "attributes": {"friendly_name": "Enchufe tele"}},
    {"entity_id": "sensor.texto", "state": "hola", "attributes": {}},
    {"entity_id": "sensor.temp", "state": "21.5", "attributes": {"unit_of_measurement": "°C", "device_class": "temperature", "friendly_name": "Temp"}},
    {"entity_id": "automation.algo", "state": "on", "attributes": {}},
    {"entity_id": "light.apagada", "state": "off", "attributes": {}},
    {"entity_id": "light.simple", "state": "unavailable", "attributes": {"supported_color_modes": ["onoff"], "friendly_name": "Simple"}},
]


class FakeHA:
    """Simula el servidor WebSocket de Home Assistant."""

    def __init__(self, token="buen-token", admin=True, fail_services=False):
        self.token, self.admin, self.fail_services = token, admin, fail_services
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.calls, self.urls = [], []

    def __call__(self, url, **kw):
        self.urls.append(url)
        self.inbox = asyncio.Queue()
        self.inbox.put_nowait({"type": "auth_required"})
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def recv(self):
        return json.dumps(await self.inbox.get())

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.inbox.get()
        if msg is None:
            raise StopAsyncIteration
        return json.dumps(msg)

    def push_event(self, entity_id, new_state):
        self.inbox.put_nowait({"type": "event", "event": {"data": {"entity_id": entity_id, "new_state": new_state}}})

    def close(self):
        self.inbox.put_nowait(None)

    async def send(self, raw):
        m = json.loads(raw)
        t = m["type"]
        if t == "auth":
            self.inbox.put_nowait({"type": "auth_ok" if m["access_token"] == self.token else "auth_invalid"})
            return
        ok, result = True, None
        if t.startswith("config/"):
            ok = self.admin
            result = {"config/area_registry/list": AREAS, "config/device_registry/list": DEVICES,
                      "config/entity_registry/list": ENTITIES}[t]
        elif t == "get_states":
            result = STATES
        elif t == "call_service":
            self.calls.append((m["domain"], m["service"], m["target"]["entity_id"], m["service_data"]))
            ok = not self.fail_services
        msg = {"type": "result", "id": m["id"], "success": ok, "result": result}
        if not ok:
            msg["error"] = {"code": "unauthorized", "message": "Sin permiso"}
        self.inbox.put_nowait(msg)


async def start(fake, url="http://ha.local:8123"):
    hub = mqtt.Hub()
    bridge = HomeAssistantBridge(hub, url, "buen-token", connect=fake)
    task = asyncio.create_task(bridge.run(retry=0.01))
    for _ in range(200):
        if bridge.connected and hub.devices:
            break
        await asyncio.sleep(0.005)
    return hub, bridge, task


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_import_states_events_and_commands():
    fake = FakeHA()

    async def go():
        hub, bridge, task = await start(fake)
        assert fake.urls[0] == "ws://ha.local:8123/api/websocket"
        assert set(hub.devices) == {"lampara_sofa", "sensor_puerta", "enchufe_tele", "temp", "simple"}
        lamp = hub.device_view("lampara_sofa")
        assert lamp["room"] == "Salón" and lamp["kind"] == "light" and lamp["vendor"] == "Signify"
        assert [(f["property"], f.get("value_min"), f.get("value_max")) for f in lamp["features"]] == [
            ("state", None, None), ("brightness", 0, 255), ("color_temp", 154, 500)]
        assert hub.states["lampara_sofa"] == {"state": "ON", "brightness": 200, "color_temp": 370}
        assert hub.states["sensor_puerta"] == {"contact": True, "battery": 87}            # puerta cerrada
        assert [f["property"] for f in hub.devices["simple"]["features"]] == ["state"]    # solo on/off
        assert hub.available["simple"] is False and hub.available["lampara_sofa"] is True
        assert "_room" not in lamp

        fake.push_event("binary_sensor.puerta", {"state": "on", "attributes": {}})       # se abre
        fake.push_event("sensor.temp", {"state": "22", "attributes": {}})
        fake.push_event("sensor.desconocido", {"state": "1", "attributes": {}})
        fake.push_event("switch.enchufe", None)                                           # entidad eliminada
        await asyncio.sleep(0.05)
        assert hub.states["sensor_puerta"]["contact"] is False and hub.states["temp"]["temperature"] == 22
        assert hub.available["enchufe_tele"] is False

        await hub.set_device("lampara_sofa", {"state": "ON", "brightness": 100, "color_temp": 250})
        await hub.set_device("lampara_sofa", {"state": "OFF"})
        await hub.set_device("lampara_sofa", {"brightness": 30})
        await hub.set_device("enchufe_tele", {"state": "TOGGLE"})
        assert fake.calls == [("light", "turn_on", "light.lampara", {"brightness": 100, "color_temp_kelvin": 4000}),
                              ("light", "turn_off", "light.lampara", {}),
                              ("light", "turn_on", "light.lampara", {"brightness": 30}),
                              ("switch", "toggle", "switch.enchufe", {})]
        with pytest.raises(ValueError):
            await hub.set_device("sensor_puerta", {"contact": True})                      # solo lectura por naturaleza

        hub.read_only = True
        with pytest.raises(RuntimeError, match="solo lectura"):
            await hub.set_device("lampara_sofa", {"state": "ON"})
        with pytest.raises(RuntimeError, match="solo lectura"):
            await hub.publish("zigbee2mqtt/x/set", {})
        assert len(fake.calls) == 4                                                       # no salió nada
        task.cancel()

    run(go())


def test_service_error_non_admin_token_and_reconnect():
    fake = FakeHA(admin=False, fail_services=True)

    async def go():
        hub, bridge, task = await start(fake, url="https://ha.example:8123/")
        assert fake.urls[0] == "wss://ha.example:8123/api/websocket"
        # sin registros (token no admin): un dispositivo por entidad, sin habitaciones
        assert "lampara" in hub.devices and hub.device_view("lampara")["room"] is None
        with pytest.raises(RuntimeError, match="Sin permiso"):
            await hub.set_device("lampara", {"state": "ON"})
        fake.close()                                                                      # HA se reinicia
        for _ in range(200):
            if len(fake.urls) >= 2 and bridge.connected:
                break
            await asyncio.sleep(0.005)
        assert len(fake.urls) >= 2 and bridge.connected                                   # reconectado
        task.cancel()

    run(go())


def test_bad_token_and_disconnected_errors():
    fake = FakeHA(token="otro")

    async def go():
        hub = mqtt.Hub()
        bridge = HomeAssistantBridge(hub, "http://ha:8123", "malo", connect=fake)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(bridge.run(retry=0.01), 0.1)
        assert not bridge.connected and not hub.devices and len(fake.urls) > 1
        with pytest.raises(RuntimeError, match="no conectado"):
            await bridge._call({"type": "get_states"})

    run(go())


def test_unexpected_greeting_and_network_errors():
    class Weird(FakeHA):
        def __call__(self, url, **kw):
            super().__call__(url)
            self.inbox = asyncio.Queue()
            self.inbox.put_nowait({"type": "hola"})
            return self

    def down(url, **kw):
        raise OSError("sin red")

    async def go():
        for connect in (Weird(), down):
            bridge = HomeAssistantBridge(mqtt.Hub(), "http://ha:8123", "t", connect=connect)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(bridge.run(retry=0.01), 0.05)
            assert not bridge.connected

    run(go())

"""Tests del autodescubrimiento MQTT (ESPHome / Tasmota / Shelly) con configuraciones reales."""
import asyncio
import json

import pytest
from conftest import FakeClient

from app import mqtt
from app.discovery import Discovery, expand, render, slug

ESP = {"name": "Enchufe cocina", "identifiers": ["esp-cocina"], "manufacturer": "Espressif", "model": "ESP8266"}


def setup():
    hub = mqtt.Hub()
    hub._client = FakeClient()
    disc = Discovery(hub)
    events = []

    async def rec(ev):
        events.append(ev)

    hub.listeners.append(rec)
    return hub, disc, events


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def cfg(hub, topic, payload):
    await hub.handle(topic, json.dumps(payload).encode() if payload is not None else b"")


def test_helpers():
    assert expand({"~": "tasmota/x", "stat_t": "~/STATE", "cmd_t": "cmnd/~", "dev": {"ids": ["a"]}}) == {
        "~": "tasmota/x", "state_topic": "tasmota/x/STATE", "command_topic": "cmnd/tasmota/x", "device": {"identifiers": ["a"]}}
    assert render(None, "21.5") == "21.5" and render("{{ value }}", "x") == "x"
    assert render("{{ value_json.ENERGY.Power }}", '{"ENERGY": {"Power": 12}}') == 12
    assert render("{{ value_json['temp'] | float }}", '{"temp": 3}') == 3
    for tpl, payload in (("{{ value_json.a }}", "no-json"), ("{{ value_json.a.b }}", '{"a": 1}'),
                         ("{% if x %}", "1"), ("{{ value_json.zz }}", "{}")):
        assert render(tpl, payload) is None
    assert slug("Enchufe Cocina!") == "enchufe_cocina" and slug("***") == "dispositivo" and slug("Salón Ñu") == "salon_nu"


def test_esphome_switch_sensor_and_commands():
    hub, disc, events = setup()

    async def go():
        await cfg(hub, "homeassistant/switch/esp-cocina/rele/config",
                  {"name": "Relé", "stat_t": "esp-cocina/switch/rele/state", "cmd_t": "esp-cocina/switch/rele/command",
                   "avty_t": "esp-cocina/status", "uniq_id": "esp-cocina-rele", "dev": ESP})
        await cfg(hub, "homeassistant/sensor/esp-cocina/potencia/config",
                  {"name": "Potencia", "stat_t": "esp-cocina/sensor/potencia/state", "unit_of_meas": "W",
                   "dev_cla": "power", "dev": ESP})
        await cfg(hub, "homeassistant/sensor/esp-cocina/raro/config", {"name": "Sin temas", "dev": ESP})   # ignorado
        await cfg(hub, "homeassistant/climate/esp-cocina/x/config", {"stat_t": "x"})                     # no soportado
        await hub.handle("homeassistant/sensor/esp-cocina/roto/config", b"{no-json")
        await hub.handle("esp-cocina/status", b"online")
        await hub.handle("esp-cocina/switch/rele/state", b"ON")
        await hub.handle("esp-cocina/sensor/potencia/state", b"1234.5")
        await hub.handle("esp-cocina/sensor/potencia/state", b"nan?")
        await hub.handle("otro/tema/sin/dueño", b"1")
        await hub.set_device("enchufe_cocina", {"state": "OFF"})
        await hub.set_device("enchufe_cocina", {"state": "TOGGLE"})

    run(go())
    dev = hub.devices["enchufe_cocina"]
    assert dev["kind"] == "switch" and dev["ieee"] == "mqtt:esp-cocina" and dev["vendor"] == "Espressif"
    assert {f["property"] for f in dev["features"]} == {"state", "power"}
    assert hub.states["enchufe_cocina"] == {"state": "ON", "power": 1234.5} and hub.available["enchufe_cocina"] is True
    assert ("esp-cocina/switch/rele/command", "OFF", False) in hub._client.published
    assert ("esp-cocina/switch/rele/command", "OFF", False) == hub._client.published[-1]  # TOGGLE desde ON -> OFF
    assert {"esp-cocina/switch/rele/state", "esp-cocina/status"} <= set(hub._client.subscribed)
    assert "_avail" not in hub.device_view("enchufe_cocina")
    with pytest.raises(ValueError):
        run(hub.set_device("enchufe_cocina", {"power": 5}))   # solo lectura: validado como Zigbee


def test_json_light_binary_sensors_and_removal():
    hub, disc, events = setup()
    dev = {"name": "Salón", "identifiers": "esp-salon"}

    async def go():
        await cfg(hub, "homeassistant/light/esp-salon/lampara/config",
                  {"name": "Lámpara", "schema": "json", "stat_t": "salon/light/state", "cmd_t": "salon/light/set", "dev": dev})
        await cfg(hub, "homeassistant/binary_sensor/esp-salon/pir/config",
                  {"name": "PIR", "stat_t": "salon/pir", "dev_cla": "motion", "dev": dev})
        await cfg(hub, "homeassistant/binary_sensor/esp-salon/puerta/config",
                  {"name": "Puerta", "stat_t": "salon/puerta", "dev_cla": "door", "pl_on": "open", "pl_off": "closed", "dev": dev})
        await cfg(hub, "homeassistant/binary_sensor/esp-salon/otro/config",
                  {"name": "Botón", "stat_t": "salon/boton", "val_tpl": "{{ value_json.state }}", "dev": dev})
        await hub.handle("salon/light/state", b'{"state":"ON","brightness":128}')
        await hub.handle("salon/light/state", b"basura")
        await hub.handle("salon/pir", b"ON")
        await hub.handle("salon/puerta", b"open")
        await hub.handle("salon/boton", b'{"state":"OFF"}')
        await hub.handle("salon/boton", b'{"state":"???"}')
        await hub.set_device("salon", {"state": "TOGGLE", "brightness": 200})
        await hub.set_device("salon", {"brightness": 10})

    run(go())
    d = hub.devices["salon"]
    assert d["kind"] == "light"
    assert hub.states["salon"] == {"state": "ON", "brightness": 128, "occupancy": True, "contact": False, "boton": False}
    assert hub._client.published[-2:] == [("salon/light/set", '{"state": "OFF", "brightness": 200}', False),
                                          ("salon/light/set", '{"brightness": 10}', False)]

    async def remove():
        await cfg(hub, "homeassistant/binary_sensor/esp-salon/pir/config", None)
        await cfg(hub, "homeassistant/binary_sensor/esp-salon/pir/config", None)   # dos veces: sin error
        assert "occupancy" not in {f["property"] for f in hub.devices["salon"]["features"]}
        for obj in ("lampara", "puerta", "otro"):
            t = "light" if obj == "lampara" else "binary_sensor"
            await cfg(hub, f"homeassistant/{t}/esp-salon/{obj}/config", None)

    run(remove())
    assert "salon" not in hub.devices


def test_tasmota_default_light_with_brightness_topics_and_availability():
    hub, disc, events = setup()
    tas = {"~": "tasmota_A1B2/", "name": "Bombilla", "stat_t": "~stat/POWER", "cmd_t": "~cmnd/POWER",
           "bri_cmd_t": "~cmnd/Dimmer", "bri_stat_t": "~tele/STATE", "bri_val_tpl": "{{ value_json.Dimmer }}",
           "bri_scl": 100, "pl_on": "ON", "pl_off": "OFF", "avty_t": "~tele/LWT", "pl_avail": "Online",
           "pl_not_avail": "Offline", "uniq_id": "A1B2_light", "dev": {"ids": ["A1B2"], "name": "Bombilla", "mf": "Tasmota"}}

    async def go():
        await cfg(hub, "homeassistant/light/A1B2/light/config", tas)
        await cfg(hub, "homeassistant/light/A1B2/light/config", tas)   # reenvío retenido: no duplica
        await hub.handle("tasmota_A1B2/tele/LWT", b"Online")
        await hub.handle("tasmota_A1B2/stat/POWER", b"ON")
        await hub.handle("tasmota_A1B2/tele/STATE", b'{"Dimmer": 40}')
        await hub.handle("tasmota_A1B2/stat/POWER", b"???")
        await hub.handle("tasmota_A1B2/tele/LWT", b"Offline")
        await hub.set_device("bombilla", {"state": "OFF", "brightness": 70})

    run(go())
    d = hub.devices["bombilla"]
    assert [f["property"] for f in d["features"]] == ["state", "brightness"] and d["features"][1]["value_max"] == 100
    assert hub.states["bombilla"] == {"state": "ON", "brightness": 40} and hub.available["bombilla"] is False
    assert hub._client.published[-2:] == [("tasmota_A1B2/cmnd/POWER", "OFF", False), ("tasmota_A1B2/cmnd/Dimmer", "70", False)]
    with pytest.raises(ValueError):
        run(hub.set_device("bombilla", {"brightness": 101}))


def test_two_channel_names_collisions_and_zigbee_refresh():
    hub, disc, events = setup()
    hub.devices["shelly"] = {"name": "shelly", "ieee": "0xzigbee", "features": []}   # nombre ya usado por Zigbee
    sh = {"name": "Shelly", "identifiers": ["shelly-1"]}

    async def go():
        for ch in ("0", "1"):
            await cfg(hub, f"homeassistant/switch/shelly-1/rele{ch}/config",
                      {"name": f"Canal {ch}", "object_id": f"canal_{ch}", "stat_t": f"shellies/s1/relay/{ch}",
                       "cmd_t": f"shellies/s1/relay/{ch}/command", "pl_on": "on", "pl_off": "off", "dev": sh})
        await hub.handle("shellies/s1/relay/1", b"on")
        await hub.set_device("shelly_2", {"state_canal_1": "OFF"})
        await hub.handle("zigbee2mqtt/bridge/devices", b"[]")    # Zigbee refresca su lista: los Wi-Fi se conservan

    run(go())
    d = hub.devices["shelly_2"]
    assert [f["property"] for f in d["features"]] == ["state", "state_canal_1"]
    assert hub.states["shelly_2"] == {"state_canal_1": "ON"}
    assert hub._client.published[-1] == ("shellies/s1/relay/1/command", "off", False)
    assert "shelly" not in hub.devices   # el de Zigbee desaparece con el refresco; el Wi-Fi sigue


def test_offline_command_and_subscribe_without_client():
    hub, disc, _ = setup()
    run(cfg(hub, "homeassistant/switch/n/x/config", {"stat_t": "n/s", "cmd_t": "n/c", "uniq_id": "n1", "name": "N"}))
    hub._client = None
    with pytest.raises(RuntimeError):
        run(hub.set_device("n", {"state": "ON"}))
    with pytest.raises(RuntimeError):
        run(hub.publish_raw("t", "x"))
    run(hub.subscribe("nuevo/tema"))   # sin conexión: se guarda para la próxima reconexión
    assert "nuevo/tema" in hub.subscriptions


@pytest.mark.parametrize("topic_cfg", [
    {"stat_t": "x/state", "cmd_t": "zigbee2mqtt/bridge/request/permit_join"},
    {"stat_t": "homeassistant/otro/config"},
    {"stat_t": "homekit/x"},
    {"stat_t": "x/#"},
    {"stat_t": "x/+/y"},
    {"stat_t": "$SYS/broker/uptime"},
    {"stat_t": "ok", "avty_t": 5},
])
def test_rejects_reserved_or_wildcard_topics(topic_cfg):
    hub, disc, _ = setup()
    run(cfg(hub, "homeassistant/switch/evil/x/config", {"name": "Malo", "uniq_id": "evil", **topic_cfg}))
    assert not hub.devices and not disc.entities

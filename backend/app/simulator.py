"""Simula Zigbee2MQTT con dispositivos falsos para probar el sistema sin hardware."""
import asyncio
import json
import os
import random

import aiomqtt

from .config import settings

B = settings.z2m_base_topic


def binary(p, on="ON", off="OFF", access=7):
    f = {"type": "binary", "name": p, "property": p, "value_on": on, "value_off": off, "access": access}
    if access & 2:
        f["value_toggle"] = "TOGGLE"
    return f


def numeric(p, lo=None, hi=None, unit=None, access=7):
    f = {"type": "numeric", "name": p, "property": p, "access": access}
    if lo is not None:
        f.update(value_min=lo, value_max=hi)
    if unit:
        f["unit"] = unit
    return f


def dev(name, ieee, vendor, model, desc, exposes, kind="Router"):
    return {"friendly_name": name, "ieee_address": ieee, "type": kind,
            "definition": {"vendor": vendor, "model": model, "description": desc, "exposes": exposes}}


LIGHT = [binary("state"), numeric("brightness", 0, 254)]
DEVICES = [
    {"friendly_name": "Coordinator", "ieee_address": "0x00", "type": "Coordinator", "definition": None},
    dev("luz_salon", "0x01", "IKEA", "LED2101G4", "Bombilla TRADFRI E27",
        [{"type": "light", "features": LIGHT + [numeric("color_temp", 250, 454, "mired")]}]),
    dev("luz_pasillo", "0x02", "IKEA", "LED2102G3", "Bombilla TRADFRI GU10", [{"type": "light", "features": LIGHT}]),
    dev("enchufe_tele", "0x03", "SONOFF", "S26R2ZB", "Enchufe inteligente",
        [{"type": "switch", "features": [binary("state")]}, numeric("power", unit="W", access=1)]),
    dev("sensor_pasillo", "0x04", "Aqara", "RTCGQ11LM", "Sensor de movimiento",
        [binary("occupancy", True, False, access=1), numeric("temperature", unit="°C", access=1),
         numeric("battery", 0, 100, "%", access=1)], "EndDevice"),
]
STATE = {
    "luz_salon": {"state": "OFF", "brightness": 180, "color_temp": 370},
    "luz_pasillo": {"state": "OFF", "brightness": 120},
    "enchufe_tele": {"state": "ON", "power": 85.0},
    "sensor_pasillo": {"occupancy": False, "temperature": 21.5, "battery": 93},
}


# Enchufe Wi-Fi simulado (ESPHome) que se anuncia por autodescubrimiento MQTT. Solo con SIM_WIFI=1.
ESP_DEV = {"name": "Enchufe cocina", "identifiers": ["sim-esp-cocina"], "manufacturer": "Espressif", "model": "ESPHome (simulado)"}
ESP_CMD = "esp-cocina/switch/rele/command"
WIFI_CONFIGS = {
    "homeassistant/switch/sim-esp-cocina/rele/config": {
        "name": "Relé", "stat_t": "esp-cocina/switch/rele/state", "cmd_t": ESP_CMD, "avty_t": "esp-cocina/status",
        "uniq_id": "sim-esp-cocina-rele", "dev": ESP_DEV},
    "homeassistant/sensor/sim-esp-cocina/potencia/config": {
        "name": "Potencia", "stat_t": "esp-cocina/sensor/potencia/state", "unit_of_meas": "W", "dev_cla": "power",
        "uniq_id": "sim-esp-cocina-potencia", "dev": ESP_DEV},
}
WIFI = {"rele": "ON", "power": 1200.0}


def wifi_enabled() -> bool:
    return os.environ.get("SIM_WIFI") == "1"


async def wifi_pub(c: aiomqtt.Client) -> None:
    await c.publish("esp-cocina/switch/rele/state", WIFI["rele"], retain=True)
    await c.publish("esp-cocina/sensor/potencia/state", str(WIFI["power"]), retain=True)


def apply_set(name: str, data) -> bool:
    """Aplica un comando /set al estado simulado. Devuelve True si el dispositivo existe."""
    if name not in STATE or not isinstance(data, dict):
        return False
    s = STATE[name]
    if data.get("state") == "TOGGLE":
        data = {**data, "state": "OFF" if s.get("state") == "ON" else "ON"}
    s.update({k: v for k, v in data.items() if k in s})  # ignora propiedades que no existen
    if name == "enchufe_tele":
        s["power"] = 85.0 if s["state"] == "ON" else 0.0
    return True


async def pub(c: aiomqtt.Client, name: str) -> None:
    await c.publish(f"{B}/{name}", json.dumps(STATE[name]), retain=True)


# random (no secrets) es correcto aquí: solo genera datos simulados, nada criptográfico.
async def sensors(c: aiomqtt.Client) -> None:
    while True:
        await asyncio.sleep(10)
        s = STATE["sensor_pasillo"]
        s["temperature"] = round(s["temperature"] + random.uniform(-0.3, 0.3), 1)  # nosec B311
        if random.random() < 0.2:  # nosec B311
            s["occupancy"] = not s["occupancy"]
        await pub(c, "sensor_pasillo")
        if wifi_enabled() and WIFI["rele"] == "ON":
            WIFI["power"] = round(random.uniform(900, 1500), 1)  # nosec B311
            await wifi_pub(c)
        tv = STATE["enchufe_tele"]
        if tv["state"] == "ON":
            tv["power"] = round(random.uniform(70, 110), 1)  # nosec B311
            await pub(c, "enchufe_tele")


async def main() -> None:
    async with aiomqtt.Client(settings.mqtt_host, settings.mqtt_port, username=settings.mqtt_user or None,
                              password=settings.mqtt_password or None, identifier="homekit-simulator") as c:
        await c.publish(f"{B}/bridge/state", json.dumps({"state": "online"}), retain=True)
        await c.publish(f"{B}/bridge/devices", json.dumps(DEVICES), retain=True)
        for n in STATE:
            await c.publish(f"{B}/{n}/availability", json.dumps({"state": "online"}), retain=True)
            await pub(c, n)
        if wifi_enabled():
            for topic, cfg in WIFI_CONFIGS.items():
                await c.publish(topic, json.dumps(cfg), retain=True)
            await c.publish("esp-cocina/status", "online", retain=True)
            await wifi_pub(c)
            await c.subscribe(ESP_CMD)
        await c.subscribe(f"{B}/+/set")
        await c.subscribe(f"{B}/bridge/request/#")
        _task = asyncio.create_task(sensors(c))
        print("Simulador listo:", ", ".join(STATE), flush=True)
        async for m in c.messages:
            topic = str(m.topic)
            if topic == ESP_CMD:
                cmd = m.payload.decode() if isinstance(m.payload, (bytes, bytearray)) else str(m.payload)
                if cmd in ("ON", "OFF"):
                    WIFI["rele"], WIFI["power"] = cmd, 1200.0 if cmd == "ON" else 0.0
                    await wifi_pub(c)
                continue
            try:
                data = json.loads(m.payload)
            except (ValueError, TypeError):
                continue
            if "/bridge/request/" in topic:
                await c.publish(topic.replace("/request/", "/response/"), json.dumps({"status": "ok", "data": data}))
                continue
            name = topic[len(B) + 1: -len("/set")]
            if apply_set(name, data):
                await pub(c, name)


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())

"""Puente MQTT <-> Zigbee2MQTT: registro de dispositivos, estado y envío validado de comandos."""
import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

import aiomqtt

from .config import settings

log = logging.getLogger("homekit.mqtt")
SPECIFIC = {"light", "switch", "fan", "cover", "lock", "climate"}


def flatten_exposes(exposes: list | None) -> list[dict]:
    """Convierte los 'exposes' de Zigbee2MQTT en una lista plana de propiedades."""
    out = []
    for e in exposes or []:
        if e.get("type") in SPECIFIC:
            out += [f for f in e.get("features", []) if "property" in f and "features" not in f]
        elif "property" in e and "features" not in e:
            out.append(e)
    return out


def validate_command(features: list[dict], payload: Any) -> dict:
    """Solo deja pasar propiedades escribibles con valores dentro de rango. Devuelve el payload limpio."""
    if not isinstance(payload, dict) or not payload:
        raise ValueError("Comando vacío")
    feats = {f["property"]: f for f in features}
    clean = {}
    for k, v in payload.items():
        f = feats.get(k)
        if not f or not f.get("access", 0) & 2:
            raise ValueError(f"Propiedad no modificable: {k}")
        t = f.get("type")
        if t == "binary":
            if isinstance(v, bool) and isinstance(f.get("value_on"), str):  # YAML: ON -> True
                v = f["value_on"] if v else f["value_off"]
            if v not in (f.get("value_on"), f.get("value_off"), f.get("value_toggle")):
                raise ValueError(f"Valor inválido para {k}: {v!r}")
        elif t == "numeric":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError(f"{k} debe ser numérico")
            lo, hi = f.get("value_min"), f.get("value_max")
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                raise ValueError(f"{k} fuera de rango [{lo}, {hi}]")
        elif t == "enum":
            if v not in (f.get("values") or []):
                raise ValueError(f"Valor inválido para {k}: {v!r}")
        else:
            raise ValueError(f"Tipo no soportado: {t}")
        clean[k] = v
    return clean


Listener = Callable[[dict], Awaitable[None]]


class Hub:
    def __init__(self) -> None:
        self.base = settings.z2m_base_topic
        self.devices: dict[str, dict] = {}
        self.states: dict[str, dict] = {}
        self.available: dict[str, bool] = {}
        self.bridge_online = False
        self.bridge_seen = False                   # ¿hay Zigbee2MQTT? (si no, el panel no muestra su estado)
        self.read_only = False                     # modo solo lectura: ninguna orden sale de HomeKit
        self.mode = "casa"                     # modo de casa actual (lo gestiona modes.Modes)
        self.meta: dict[str, dict] = {}        # ieee -> {room, label} (lo carga main desde la BD)
        self.listeners: list[Listener] = []
        self.adapters: dict[str, Any] = {}          # adaptadores extra (p. ej. "mqtt": descubrimiento Wi-Fi)
        self.routes: list[Callable] = []            # manejadores de temas que no son de Zigbee2MQTT
        self.subscriptions: set[str] = set()        # temas extra a los que suscribirse (se renuevan al reconectar)
        self._client: aiomqtt.Client | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None

    def device_view(self, name: str) -> dict:
        d = {k: v for k, v in self.devices[name].items() if not k.startswith("_")}
        meta = self.meta.get(d.get("ieee") or "", {})
        return {**d, "room": meta.get("room") or self.devices[name].get("_room"), "label": meta.get("label"),
                "state": self.states.get(name, {}), "available": self.available.get(name)}

    def snapshot(self) -> list[dict]:
        return [self.device_view(n) for n in self.devices]

    async def emit(self, ev: dict) -> None:
        for fn in self.listeners:
            try:
                await fn(ev)
            except Exception:
                log.exception("Error en listener")

    async def run(self) -> None:
        while True:
            try:
                async with aiomqtt.Client(settings.mqtt_host, settings.mqtt_port, username=settings.mqtt_user or None,
                                          password=settings.mqtt_password or None, identifier="homekit-backend") as c:
                    self._client = c
                    for t in {f"{self.base}/#", *self.subscriptions}:
                        await c.subscribe(t)
                    log.info("Conectado a MQTT")
                    async for m in c.messages:
                        try:
                            await self.handle(str(m.topic), m.payload)
                        except Exception:
                            log.exception("Error procesando %s", m.topic)
            except aiomqtt.MqttError as e:
                log.warning("MQTT desconectado (%s); reintento en 5 s", e)
            self._client = None
            await asyncio.sleep(5)

    async def handle(self, topic: str, payload: Any) -> None:
        if not topic.startswith(self.base + "/"):
            for route in self.routes:
                if await route(topic, payload):
                    return
            return
        rest = topic[len(self.base) + 1:]
        try:
            data = json.loads(payload) if payload else None
        except (ValueError, TypeError):
            data = payload.decode(errors="replace") if isinstance(payload, (bytes, bytearray)) else payload
        value = data.get("state") if isinstance(data, dict) else data

        if rest == "bridge/devices":
            # conserva los dispositivos de otros adaptadores (Wi-Fi); reconstruye solo los de Zigbee
            self.devices = {n: d for n, d in self.devices.items() if d.get("adapter")}
            for d in data or []:
                if d.get("type") == "Coordinator":
                    continue
                df = d.get("definition") or {}
                exposes = df.get("exposes") or []
                self.devices[d["friendly_name"]] = {
                    "name": d["friendly_name"], "ieee": d.get("ieee_address"), "type": d.get("type"),
                    "vendor": df.get("vendor"), "model": df.get("model"), "description": df.get("description"),
                    "kind": next((e["type"] for e in exposes if e.get("type") in SPECIFIC), "sensor"),
                    "features": flatten_exposes(exposes),
                }
            await self.emit({"type": "devices"})
        elif rest == "bridge/state":
            self.bridge_online, self.bridge_seen = value == "online", True
            await self.emit({"type": "bridge", "online": self.bridge_online})
        elif rest == "bridge/event":
            await self.emit({"type": "bridge_event", "data": data})
        elif rest.startswith("bridge/") or rest.endswith(("/set", "/get")):
            return
        elif rest.endswith("/availability"):
            name = rest[: -len("/availability")]
            self.available[name] = value == "online"
            await self.emit({"type": "availability", "device": name, "available": self.available[name]})
        elif isinstance(data, dict):
            await self.update_state(rest, data)

    async def update_state(self, name: str, data: dict) -> None:
        old = self.states.get(name, {})
        self.states[name] = new = {**old, **data}
        await self.emit({"type": "state", "device": name, "old": old, "data": data, "state": new})

    async def subscribe(self, topic: str) -> None:
        if topic not in self.subscriptions:
            self.subscriptions.add(topic)
            if self._client:
                await self._client.subscribe(topic)

    async def publish_raw(self, topic: str, payload: str) -> None:
        self._check_writable()
        if not self._client:
            raise RuntimeError("MQTT no conectado")
        await self._client.publish(topic, payload)

    def _check_writable(self) -> None:
        if self.read_only:
            raise RuntimeError("Modo solo lectura: HomeKit no envía órdenes (desactiva READ_ONLY para controlar)")

    async def publish(self, topic: str, payload: Any) -> None:
        self._check_writable()
        if not self._client:
            raise RuntimeError("MQTT no conectado")
        await self._client.publish(topic, json.dumps(payload))

    async def set_device(self, name: str, payload: Any) -> dict:
        dev = self.devices.get(name)
        if not dev:
            raise ValueError(f"Dispositivo desconocido: {name}")
        clean = validate_command(dev["features"], payload)
        self._check_writable()
        if dev.get("adapter"):
            await self.adapters[dev["adapter"]].command(name, clean)
        else:
            await self.publish(f"{self.base}/{name}/set", clean)
        return clean

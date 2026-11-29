"""Puente con Home Assistant (API WebSocket local, sin nube).

Permite usar HomeKit con dispositivos que ya gestiona Home Assistant (ZHA, Zigbee2MQTT, Wi-Fi…)
sin desemparejarlos. Importa luces, interruptores, sensores y sensores binarios agrupados por
dispositivo, con las áreas de Home Assistant como habitaciones, y reenvía las órdenes como
llamadas de servicio. Con READ_ONLY=1 no se envía ninguna orden.

Autenticación: token de acceso de larga duración (Perfil → Seguridad en Home Assistant).
"""
import asyncio
import json
import logging
from typing import Any

import websockets

from .discovery import BINARY_CLASS, INVERTED, slug, to_number

log = logging.getLogger("homekit.homeassistant")
DOMAINS = ("light", "switch", "input_boolean", "fan", "sensor", "binary_sensor")
SWITCHY = ("switch", "input_boolean", "fan")


class HomeAssistantBridge:
    def __init__(self, hub, url: str, token: str, connect=websockets.connect) -> None:
        self.hub, self.url, self.token, self._connect = hub, url.rstrip("/"), token, connect
        self.ws = None
        self._id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self.entities: dict[str, dict] = {}   # entity_id -> {device, domain, prop, inverted, extra}
        hub.adapters["ha"] = self

    @property
    def connected(self) -> bool:
        return self.ws is not None

    @property
    def ws_url(self) -> str:
        base = self.url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        return f"{base}/api/websocket"

    # ---------- Conexión ----------
    async def run(self, retry: float = 10) -> None:
        while True:
            try:
                async with self._connect(self.ws_url, max_size=2 ** 24) as ws:
                    await self._auth(ws)
                    self.ws = ws
                    reader = asyncio.create_task(self._reader(ws))
                    try:
                        await self._load()
                        await self._call({"type": "subscribe_events", "event_type": "state_changed"})
                        log.info("Conectado a Home Assistant (%d entidades)", len(self.entities))
                        await reader
                    finally:
                        reader.cancel()
            except PermissionError as e:
                log.error("Home Assistant: %s", e)
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException, RuntimeError, ValueError) as e:
                log.warning("Home Assistant no disponible (%s); reintento en %ss", e, retry)
            self.ws = None
            for fut in self._pending.values():
                fut.cancel()
            self._pending.clear()
            await asyncio.sleep(retry)

    async def _auth(self, ws) -> None:
        msg = json.loads(await ws.recv())
        if msg.get("type") != "auth_required":
            raise RuntimeError("Respuesta inesperada de Home Assistant")
        await ws.send(json.dumps({"type": "auth", "access_token": self.token}))
        msg = json.loads(await ws.recv())
        if msg.get("type") != "auth_ok":
            raise PermissionError("token inválido o caducado (créalo en Perfil → Seguridad)")

    async def _reader(self, ws) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "result":
                fut = self._pending.pop(msg.get("id"), None)
                if fut and not fut.done():
                    fut.set_result(msg)
            elif msg.get("type") == "event":
                data = (msg.get("event") or {}).get("data") or {}
                if data.get("entity_id"):
                    await self._apply(data["entity_id"], data.get("new_state"))

    async def _call(self, payload: dict) -> Any:
        if not self.ws:
            raise RuntimeError("Home Assistant no conectado")
        self._id += 1
        fut = asyncio.get_running_loop().create_future()
        self._pending[self._id] = fut
        await self.ws.send(json.dumps({**payload, "id": self._id}))
        msg = await asyncio.wait_for(fut, 15)
        if not msg.get("success"):
            raise RuntimeError((msg.get("error") or {}).get("message", "error de Home Assistant"))
        return msg.get("result")

    # ---------- Importación ----------
    async def _registry(self, kind: str) -> list:
        try:
            return await self._call({"type": f"config/{kind}_registry/list"}) or []
        except RuntimeError:  # el token no es de administrador: sin agrupar por dispositivo
            return []

    async def _load(self) -> None:
        areas = {a["area_id"]: a["name"] for a in await self._registry("area")}
        devices = {d["id"]: d for d in await self._registry("device")}
        reg = {e["entity_id"]: e for e in await self._registry("entity")}
        states = await self._call({"type": "get_states"}) or []
        self.hub.devices = {n: d for n, d in self.hub.devices.items() if d.get("adapter") != "ha"}
        self.entities.clear()
        for st in states:
            self._add(st, reg.get(st["entity_id"], {}), devices, areas)
        await self.hub.emit({"type": "devices"})
        for st in states:
            await self._apply(st["entity_id"], st)

    def _add(self, st: dict, reg: dict, devices: dict, areas: dict) -> None:
        eid = st["entity_id"]
        domain, obj = eid.split(".", 1)
        attrs = st.get("attributes") or {}
        dclass = attrs.get("device_class") or reg.get("device_class") or reg.get("original_device_class")
        if domain not in DOMAINS or reg.get("disabled_by") or reg.get("hidden_by"):
            return
        if reg.get("entity_category") in ("config", "diagnostic") and dclass != "battery":
            return
        if domain == "sensor" and to_number(st.get("state")) is None and not attrs.get("unit_of_measurement"):
            return  # sensores de texto: no se representan
        dev_id = reg.get("device_id") or eid
        dev = devices.get(dev_id, {})
        label = dev.get("name_by_user") or dev.get("name") or attrs.get("friendly_name") or obj
        name = self._device_name(f"ha:{dev_id}", label)
        d = self.hub.devices.setdefault(name, {
            "name": name, "ieee": f"ha:{dev_id}", "type": "HomeAssistant", "adapter": "ha", "kind": "sensor",
            "vendor": dev.get("manufacturer"), "model": dev.get("model"), "description": label, "features": [],
            "_room": areas.get(reg.get("area_id") or dev.get("area_id"))})
        used = {f["property"] for f in d["features"]}

        def free(prop: str) -> str:
            return prop if prop not in used else f"{prop}_{slug(obj)}"

        ent = {"device": name, "domain": domain, "inverted": False, "extra": []}
        if domain == "light":
            ent["prop"] = free("state")
            feats = [{"type": "binary", "name": "state", "property": ent["prop"], "value_on": "ON", "value_off": "OFF",
                      "value_toggle": "TOGGLE", "access": 7}]
            modes = set(attrs.get("supported_color_modes") or [])
            if modes - {"onoff"} and "brightness" not in used:
                feats.append({"type": "numeric", "name": "brightness", "property": "brightness", "value_min": 0,
                              "value_max": 255, "access": 7})
                ent["extra"].append("brightness")
            if "color_temp" in modes and "color_temp" not in used and attrs.get("min_color_temp_kelvin"):
                feats.append({"type": "numeric", "name": "color_temp", "property": "color_temp",
                              "value_min": round(1e6 / attrs["max_color_temp_kelvin"]),
                              "value_max": round(1e6 / attrs["min_color_temp_kelvin"]), "access": 7})
                ent["extra"].append("color_temp")
        elif domain in SWITCHY:
            ent["prop"] = free("state")
            feats = [{"type": "binary", "name": attrs.get("friendly_name") or "state", "property": ent["prop"],
                      "value_on": "ON", "value_off": "OFF", "value_toggle": "TOGGLE", "access": 7}]
        elif domain == "binary_sensor":
            ent["prop"] = free(BINARY_CLASS.get(dclass, slug(obj)))
            ent["inverted"] = BINARY_CLASS.get(dclass) in INVERTED
            feats = [{"type": "binary", "name": ent["prop"], "property": ent["prop"], "value_on": True,
                      "value_off": False, "access": 1}]
        else:
            ent["prop"] = free(dclass or slug(obj))
            f = {"type": "numeric", "name": ent["prop"], "property": ent["prop"], "access": 1}
            if attrs.get("unit_of_measurement"):
                f["unit"] = attrs["unit_of_measurement"]
            feats = [f]
        d["features"] += feats
        kinds = {e["domain"] for e in self.entities.values() if e["device"] == name} | {domain}
        d["kind"] = "light" if "light" in kinds else "switch" if kinds & set(SWITCHY) else "sensor"
        self.entities[eid] = ent

    def _device_name(self, ieee: str, label: str) -> str:
        for n, d in self.hub.devices.items():
            if d.get("ieee") == ieee:
                return n
        base = name = slug(label)
        i = 2
        while name in self.hub.devices:
            name = f"{base}_{i}"
            i += 1
        return name

    # ---------- Estado ----------
    async def _apply(self, eid: str, st: dict | None) -> None:
        ent = self.entities.get(eid)
        if not ent:
            return
        name = ent["device"]
        ok = st is not None and st.get("state") not in ("unavailable", None)
        if self.hub.available.get(name) != ok:
            self.hub.available[name] = ok
            await self.hub.emit({"type": "availability", "device": name, "available": ok})
        if not ok:
            return
        state, attrs, data = st["state"], st.get("attributes") or {}, {}
        if ent["domain"] in ("light", *SWITCHY):
            if state in ("on", "off"):
                data[ent["prop"]] = state.upper()
            if "brightness" in ent["extra"] and to_number(attrs.get("brightness")) is not None:
                data["brightness"] = to_number(attrs["brightness"])
            if "color_temp" in ent["extra"] and to_number(attrs.get("color_temp_kelvin")):
                data["color_temp"] = round(1e6 / attrs["color_temp_kelvin"])
        elif ent["domain"] == "binary_sensor":
            if state in ("on", "off"):
                data[ent["prop"]] = (state == "on") != ent["inverted"]
        elif (n := to_number(state)) is not None:
            data[ent["prop"]] = n
        if data:
            await self.hub.update_state(name, data)

    # ---------- Órdenes ----------
    async def command(self, name: str, payload: dict) -> None:
        for eid, ent in self.entities.items():
            if ent["device"] != name or ent["domain"] not in ("light", *SWITCHY):
                continue
            state = payload.get(ent["prop"])
            extra = {k: payload[k] for k in ent["extra"] if k in payload}
            if state is None and not extra:
                continue
            data: dict[str, Any] = {}
            if "brightness" in extra:
                data["brightness"] = extra["brightness"]
            if "color_temp" in extra:
                data["color_temp_kelvin"] = round(1e6 / extra["color_temp"])
            service = "toggle" if state == "TOGGLE" else "turn_off" if state == "OFF" else "turn_on"
            await self._call({"type": "call_service", "domain": ent["domain"], "service": service,
                              "target": {"entity_id": eid}, "service_data": data if service == "turn_on" else {}})

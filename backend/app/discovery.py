"""Dispositivos Wi-Fi (ESPHome, Tasmota, Shelly…) mediante autodescubrimiento MQTT.

Implementa el formato de descubrimiento "homeassistant/<componente>/<nodo>/<objeto>/config", que
publican de serie ESPHome, Tasmota (SetOption19) y otros firmwares. Cada dispositivo físico se
agrupa como un dispositivo de HomeKit con sus propiedades, y los comandos se validan igual que
los de Zigbee antes de publicarlos en el tema que declara el propio dispositivo.

Soportado: switch, light (esquema JSON y por defecto), sensor y binary_sensor.
Plantillas de valor: solo el subconjunto {{ value }} y {{ value_json.a.b }} / {{ value_json['a'] }}.
"""
import json
import logging
import re
import unicodedata
from typing import Any

log = logging.getLogger("homekit.discovery")

COMPONENTS = ("switch", "light", "sensor", "binary_sensor")
ABBR = {
    "stat_t": "state_topic", "cmd_t": "command_topic", "avty_t": "availability_topic", "val_tpl": "value_template",
    "unit_of_meas": "unit_of_measurement", "dev_cla": "device_class", "pl_on": "payload_on", "pl_off": "payload_off",
    "stat_on": "state_on", "stat_off": "state_off", "uniq_id": "unique_id", "dev": "device", "ids": "identifiers",
    "mf": "manufacturer", "mdl": "model", "bri_cmd_t": "brightness_command_topic", "bri_stat_t": "brightness_state_topic",
    "bri_scl": "brightness_scale", "bri_val_tpl": "brightness_value_template", "pl_avail": "payload_available",
    "pl_not_avail": "payload_not_available", "stat_val_tpl": "state_value_template", "obj_id": "object_id",
}
TEMPLATE = re.compile(r"^\{\{\s*value(?:_json((?:\.[A-Za-z_]\w*|\[\s*'[^']+'\s*\]|\[\s*\"[^\"]+\"\s*\])+))?\s*(?:\|\s*\w+\s*)?\}\}$")
BINARY_CLASS = {"motion": "occupancy", "occupancy": "occupancy", "presence": "occupancy", "door": "contact",
                "window": "contact", "opening": "contact", "garage_door": "contact", "moisture": "water_leak", "smoke": "smoke"}
INVERTED = {"contact"}  # en HA "on" = abierto; en Zigbee2MQTT contact=true = cerrado


def expand(cfg: dict) -> dict:
    """Expande claves abreviadas y el prefijo '~' de los temas."""
    out = {ABBR.get(k, k): v for k, v in cfg.items()}
    if isinstance(out.get("device"), dict):
        out["device"] = {ABBR.get(k, k): v for k, v in out["device"].items()}
    base = out.get("~")
    if isinstance(base, str):
        for k, v in list(out.items()):
            if k.endswith("_topic") and isinstance(v, str):
                out[k] = v.replace("~", base) if v.startswith("~") or v.endswith("~") else v
    return out


def render(template: str | None, payload: str) -> Any:
    """Aplica una plantilla de valor sencilla. Devuelve None si no se puede interpretar."""
    if not template:
        return payload
    m = TEMPLATE.match(template.strip())
    if not m:
        return None
    if m.group(1) is None:
        return payload
    try:
        value: Any = json.loads(payload)
    except ValueError:
        return None
    for key in re.findall(r"\.([A-Za-z_]\w*)|\[\s*['\"]([^'\"]+)['\"]\s*\]", m.group(1)):
        k = key[0] or key[1]
        if not isinstance(value, dict) or k not in value:
            return None
        value = value[k]
    return value


def slug(text: str) -> str:
    """"Salón 2" -> "salon_2" (sin acentos: identificador estable en temas y rutinas)."""
    plain = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")[:40] or "dispositivo"


def to_number(v) -> float | int | None:
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return int(n) if n.is_integer() else n


class Discovery:
    def __init__(self, hub, prefix: str = "homeassistant") -> None:
        self.hub, self.prefix = hub, prefix
        self.entities: dict[str, dict] = {}            # topic de config -> entidad
        self.state_topics: dict[str, list[dict]] = {}  # topic de estado -> entidades
        self.avail_topics: dict[str, list[str]] = {}   # topic de disponibilidad -> dispositivos
        hub.adapters["mqtt"] = self
        hub.routes.append(self.handle)
        hub.subscriptions.add(f"{prefix}/#")

    # ---------- Mensajes ----------
    async def handle(self, topic: str, payload: bytes) -> bool:
        if topic.startswith(self.prefix + "/") and topic.endswith("/config"):
            await self._config(topic, payload)
            return True
        text = payload.decode(errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
        handled = False
        for ent in self.state_topics.get(topic, []):
            await self._state(ent, text, topic)
            handled = True
        for name in self.avail_topics.get(topic, []):
            dev = self.hub.devices.get(name)
            if dev:
                cfg = dev.get("_avail", {})
                self.hub.available[name] = text == cfg.get("payload_available", "online")
                await self.hub.emit({"type": "availability", "device": name, "available": self.hub.available[name]})
            handled = True
        return handled

    async def _config(self, topic: str, payload: bytes) -> None:
        parts = topic[len(self.prefix) + 1:].split("/")
        component = parts[0]
        if component not in COMPONENTS:
            return
        if not payload:  # config vacía = el dispositivo retira la entidad
            await self._remove(topic)
            return
        try:
            cfg = expand(json.loads(payload))
        except (ValueError, AttributeError):
            log.warning("Descubrimiento: configuración inválida en %s", topic)
            return
        if not isinstance(cfg.get("state_topic") or cfg.get("command_topic"), str):
            return
        bad = self._forbidden(cfg)
        if bad:  # un dispositivo no puede apuntar a temas internos (Zigbee2MQTT, descubrimiento, HomeKit)
            log.warning("Descubrimiento: %s rechazado, usa un tema reservado: %s", topic, bad)
            return
        devinfo = cfg.get("device") if isinstance(cfg.get("device"), dict) else {}
        ids = devinfo.get("identifiers")
        ident = (ids[0] if isinstance(ids, list) and ids else ids) or cfg.get("unique_id") or parts[-2]
        await self._remove(topic, emit=False)
        name = self._device_name(str(ident), devinfo.get("name") or cfg.get("name") or parts[-2])
        ent = {"topic": topic, "component": component, "cfg": cfg, "device": name}
        ent["feature"], ent["property"] = self._feature(component, cfg, name)
        self.entities[topic] = ent
        dev = self.hub.devices.setdefault(name, {
            "name": name, "ieee": f"mqtt:{ident}", "type": "WiFi", "adapter": "mqtt", "kind": "sensor",
            "vendor": devinfo.get("manufacturer"), "model": devinfo.get("model"), "description": devinfo.get("name"),
            "features": []})
        dev["features"] = [f for f in dev["features"] if f["property"] != ent["property"]] + ent["feature"]
        dev["kind"] = "light" if any(e["component"] == "light" for e in self._of(name)) else \
            "switch" if any(e["component"] == "switch" for e in self._of(name)) else "sensor"
        for t in {cfg.get("state_topic"), cfg.get("brightness_state_topic")} - {None}:
            self.state_topics.setdefault(t, []).append(ent)
            await self.hub.subscribe(t)
        if isinstance(cfg.get("availability_topic"), str):
            dev["_avail"] = {k: cfg[k] for k in ("payload_available", "payload_not_available") if k in cfg}
            names = self.avail_topics.setdefault(cfg["availability_topic"], [])
            if name not in names:
                names.append(name)
            await self.hub.subscribe(cfg["availability_topic"])
        await self.hub.emit({"type": "devices"})

    def _forbidden(self, cfg: dict) -> str | None:
        reserved = (f"{self.hub.base}/", f"{self.prefix}/", "homekit/", "$")
        for k, v in cfg.items():
            if k.endswith("_topic") and (not isinstance(v, str) or v.startswith(reserved) or any(c in v for c in "#+")):
                return f"{k}={v!r}"
        return None

    def _of(self, name: str) -> list[dict]:
        return [e for e in self.entities.values() if e["device"] == name]

    def _device_name(self, ident: str, label: str) -> str:
        for n, d in self.hub.devices.items():
            if d.get("ieee") == f"mqtt:{ident}":
                return n
        base = name = slug(label)
        i = 2
        while name in self.hub.devices:
            name = f"{base}_{i}"
            i += 1
        return name

    def _feature(self, component: str, cfg: dict, device: str) -> tuple[list[dict], str]:
        used = {e["property"] for e in self._of(device)}

        def free(prop: str) -> str:
            return prop if prop not in used else f"{prop}_{slug(cfg.get('object_id') or cfg.get('name') or len(used))}"

        if component == "switch":
            prop = free("state")
            return [{"type": "binary", "name": cfg.get("name") or prop, "property": prop, "value_on": "ON",
                     "value_off": "OFF", "value_toggle": "TOGGLE", "access": 7 if cfg.get("command_topic") else 1}], prop
        if component == "light":
            prop = free("state")
            feats = [{"type": "binary", "name": "state", "property": prop, "value_on": "ON", "value_off": "OFF",
                      "value_toggle": "TOGGLE", "access": 7}]
            if cfg.get("schema") == "json" and cfg.get("brightness", True) or cfg.get("brightness_command_topic"):
                feats.append({"type": "numeric", "name": "brightness", "property": "brightness", "value_min": 0,
                              "value_max": int(cfg.get("brightness_scale", 255)), "access": 7})
            return feats, prop
        if component == "binary_sensor":
            prop = free(BINARY_CLASS.get(cfg.get("device_class"), slug(cfg.get("name") or "estado")))
            return [{"type": "binary", "name": prop, "property": prop, "value_on": True, "value_off": False, "access": 1}], prop
        prop = free(cfg.get("device_class") or slug(cfg.get("name") or "valor"))
        f = {"type": "numeric", "name": prop, "property": prop, "access": 1}
        if cfg.get("unit_of_measurement"):
            f["unit"] = cfg["unit_of_measurement"]
        return [f], prop

    async def _remove(self, topic: str, emit: bool = True) -> None:
        ent = self.entities.pop(topic, None)
        if not ent:
            return
        for t, ents in list(self.state_topics.items()):
            self.state_topics[t] = [e for e in ents if e is not ent]
        dev = self.hub.devices.get(ent["device"])
        if dev:
            props = {f["property"] for f in ent["feature"]}
            dev["features"] = [f for f in dev["features"] if f["property"] not in props]
            if not self._of(ent["device"]):
                self.hub.devices.pop(ent["device"], None)
        if emit:
            await self.hub.emit({"type": "devices"})

    async def _state(self, ent: dict, text: str, topic: str) -> None:
        cfg, comp, prop = ent["cfg"], ent["component"], ent["property"]
        data: dict[str, Any] = {}
        if comp == "light" and cfg.get("schema") == "json":
            try:
                obj = json.loads(text)
            except ValueError:
                return
            if obj.get("state") in ("ON", "OFF"):
                data[prop] = obj["state"]
            if to_number(obj.get("brightness")) is not None:
                data["brightness"] = to_number(obj["brightness"])
        elif comp == "light" and topic == cfg.get("brightness_state_topic") and topic != cfg.get("state_topic"):
            n = to_number(render(cfg.get("brightness_value_template"), text))
            if n is not None:
                data["brightness"] = n
        elif comp in ("switch", "light"):
            value = render(cfg.get("state_value_template") or cfg.get("value_template"), text)
            on, off = cfg.get("state_on", cfg.get("payload_on", "ON")), cfg.get("state_off", cfg.get("payload_off", "OFF"))
            if value == on:
                data[prop] = "ON"
            elif value == off:
                data[prop] = "OFF"
        elif comp == "binary_sensor":
            value = render(cfg.get("value_template"), text)
            on = value == cfg.get("payload_on", "ON")
            if value in (cfg.get("payload_on", "ON"), cfg.get("payload_off", "OFF")):
                data[prop] = (not on) if prop.split("_")[0] in INVERTED else on
        else:
            n = to_number(render(cfg.get("value_template"), text))
            if n is not None:
                data[prop] = n
        if data:
            await self.hub.update_state(ent["device"], data)

    # ---------- Comandos ----------
    async def command(self, name: str, payload: dict) -> None:
        """Publica un comando ya validado en los temas que declaró el dispositivo."""
        ents = self._of(name)
        for ent in ents:
            cfg, prop = ent["cfg"], ent["property"]
            if ent["component"] == "light" and cfg.get("schema") == "json":
                msg = {}
                if prop in payload:
                    msg["state"] = payload[prop] if payload[prop] != "TOGGLE" else self._toggled(name, prop)
                if "brightness" in payload:
                    msg["brightness"] = payload["brightness"]
                if msg:
                    await self.hub.publish(cfg["command_topic"], msg)
                continue
            if prop in payload and cfg.get("command_topic"):
                state = payload[prop] if payload[prop] != "TOGGLE" else self._toggled(name, prop)
                await self.hub.publish_raw(cfg["command_topic"], cfg.get("payload_on", "ON") if state == "ON" else cfg.get("payload_off", "OFF"))
            if ent["component"] == "light" and "brightness" in payload and cfg.get("brightness_command_topic"):
                await self.hub.publish_raw(cfg["brightness_command_topic"], str(payload["brightness"]))

    def _toggled(self, name: str, prop: str) -> str:
        return "OFF" if self.hub.states.get(name, {}).get(prop) == "ON" else "ON"

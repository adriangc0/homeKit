"""Motor de automatizaciones y escenas definido en YAML (ver config/automations.yaml)."""
import asyncio
import datetime as dt
import logging
import os
import re
import shutil
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .modes import MODES
from .mqtt import validate_command
from .sun import is_night, sun_times

log = logging.getLogger("homekit.automations")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$|^24:00$")
ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
CMP = ("to", "above", "below")
HEADER = """# Automatizaciones y escenas. Se pueden editar desde el panel (admin) o a mano.
# Tras editar a mano: botón "Recargar archivo". Pon entre comillas horas ("07:30") y ON/OFF ("ON").
#
# trigger (opcional; sin trigger = ESCENA que se ejecuta a mano):
#   {time: "HH:MM"} | {sun: sunrise|sunset, offset: minutos} | {mode: casa|fuera|noche|vacaciones}
#   {device, property, [to | above | below], [for: segundos]}
# conditions: {time_after, time_before} | {weekdays: [mon..sun]} | {mode: [..]} | {sun: day|night}
#             {device, property, is|above|below}
# actions:    {device, set: {...}}  |  {delay: segundos}  |  {notify: "texto", level: info|warning|alert}
# enabled: false  desactiva una regla. Una nueva ejecución cancela la anterior en curso.

"""


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _eq(a, b) -> bool:
    """Igualdad tolerante a que YAML convierta ON/OFF en True/False."""
    if isinstance(b, bool) and isinstance(a, str):
        return a.upper() == ("ON" if b else "OFF")
    if isinstance(a, bool) and isinstance(b, str):
        return _eq(b, a)
    return a == b


def satisfies(c: dict, v) -> bool:
    for k in ("to", "is"):
        if k in c and not _eq(v, c[k]):
            return False
    if "above" in c and not (_num(v) and v > c["above"]):
        return False
    if "below" in c and not (_num(v) and v < c["below"]):
        return False
    return True


def in_window(hm: str, after: str, before: str) -> bool:
    return after <= hm < before if after <= before else (hm >= after or hm < before)


def _check_hm(v, rid: str) -> None:
    if not isinstance(v, str) or not HM.match(v):
        raise ValueError(f'{rid}: hora inválida {v!r} (ponla entre comillas, p.ej. "07:30")')


def _modes(v) -> list:
    return v if isinstance(v, list) else [v]


def validate_rules(data) -> list[dict]:
    if not isinstance(data, list):
        raise ValueError("el archivo debe ser una lista de automatizaciones")
    seen = set()
    for r in data:
        rid = r.get("id") if isinstance(r, dict) else None
        if not isinstance(rid, str) or not ID.match(rid) or rid in seen:
            raise ValueError(f"id ausente, inválido (letras, números, _ o -) o duplicado: {rid!r}")
        seen.add(rid)
        if not isinstance(r.get("name", ""), str) or len(r.get("name", "")) > 80:
            raise ValueError(f"{rid}: 'name' debe ser texto de 80 caracteres como máximo")
        t = r.get("trigger")
        if t is None:
            pass  # escena
        elif not isinstance(t, dict):
            raise ValueError(f"{rid}: 'trigger' inválido")
        elif "time" in t:
            _check_hm(t["time"], rid)
        elif "sun" in t:
            if t["sun"] not in ("sunrise", "sunset") or not _num(t.get("offset", 0)):
                raise ValueError(f"{rid}: sun debe ser sunrise o sunset y offset un número de minutos")
        elif "mode" in t:
            if t["mode"] not in MODES:
                raise ValueError(f"{rid}: modo desconocido {t['mode']!r}")
        elif not (t.get("device") and t.get("property")):
            raise ValueError(f"{rid}: el trigger necesita time, sun, mode o device + property")
        conds = r.get("conditions") or []
        if not isinstance(conds, list) or not all(isinstance(c, dict) for c in conds):
            raise ValueError(f"{rid}: 'conditions' debe ser una lista")
        for c in conds:
            for k in ("time_after", "time_before"):
                if k in c:
                    _check_hm(c[k], rid)
            if "weekdays" in c and not (isinstance(c["weekdays"], list) and set(c["weekdays"]) <= set(DAYS)):
                raise ValueError(f"{rid}: weekdays debe usar {DAYS}")
            if "mode" in c and not set(_modes(c["mode"])) <= set(MODES):
                raise ValueError(f"{rid}: modo desconocido en condición")
            if "sun" in c and c["sun"] not in ("day", "night"):
                raise ValueError(f"{rid}: la condición sun debe ser day o night")
        acts = r.get("actions")
        if not isinstance(acts, list) or not acts:
            raise ValueError(f"{rid}: faltan 'actions'")
        for a in acts:
            ok_delay = isinstance(a, dict) and "delay" in a and _num(a["delay"]) and 0 <= a["delay"] <= 86400
            ok_dev = isinstance(a, dict) and a.get("device") and isinstance(a.get("set"), dict) and a["set"]
            ok_notify = (isinstance(a, dict) and isinstance(a.get("notify"), str) and 0 < len(a["notify"]) <= 300
                         and a.get("level", "info") in ("info", "warning", "alert"))
            if not (ok_delay or ok_dev or ok_notify):
                raise ValueError(f"{rid}: acción inválida {a}")
    return data


class Engine:
    def __init__(self, hub, path: str, tz: str, lat: float = 40.4168, lon: float = -3.7038) -> None:
        self.hub, self.path, self.tz, self.lat, self.lon = hub, path, ZoneInfo(tz), lat, lon
        self.rules: list[dict] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self.pending: dict[str, asyncio.Task] = {}
        self._fired: dict[str, str] = {}
        self.notifier = None  # lo asigna main (acciones "notify")
        hub.listeners.append(self.on_event)

    def load(self) -> None:
        with open(self.path, encoding="utf-8") as f:
            rules = validate_rules(yaml.safe_load(f) or [])
        self._cancel_all()
        self.rules = rules
        log.info("%d automatizaciones cargadas", len(rules))

    def _cancel_all(self) -> None:
        for t in [*self.tasks.values(), *self.pending.values()]:
            t.cancel()
        self.tasks.clear()
        self.pending.clear()

    def save(self, rules) -> None:
        """Valida (también contra los dispositivos conocidos), guarda el YAML con copia .bak y recarga."""
        rules = validate_rules(rules)
        devices = getattr(self.hub, "devices", {})
        for r in rules:
            for a in r["actions"]:
                if "device" in a and devices:
                    dev = devices.get(a["device"])
                    if not dev:
                        raise ValueError(f"{r['id']}: dispositivo desconocido '{a['device']}'")
                    try:
                        a["set"] = validate_command(dev["features"], a["set"])
                    except ValueError as e:
                        raise ValueError(f"{r['id']} ({a['device']}): {e}") from None
        path = Path(self.path)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(HEADER + yaml.safe_dump(rules, allow_unicode=True, sort_keys=False, default_flow_style=None),
                       encoding="utf-8", newline="\n")  # LF también en Windows
        if path.exists():
            shutil.copyfile(path, path.with_suffix(".yaml.bak"))
        os.replace(tmp, path)
        self._cancel_all()
        self.rules = rules

    def now(self) -> dt.datetime:
        return dt.datetime.now(self.tz)

    def sun_hm(self, event: str, offset: float = 0, now: dt.datetime | None = None) -> str | None:
        now = now or self.now()
        times = sun_times(now.date(), self.lat, self.lon, self.tz)
        if times is None:
            return None
        return (times[0 if event == "sunrise" else 1] + dt.timedelta(minutes=offset)).strftime("%H:%M")

    def conditions_ok(self, conds) -> bool:
        now = self.now()
        hm = now.strftime("%H:%M")
        for c in conds or []:
            if ("time_after" in c or "time_before" in c) and not in_window(
                    hm, c.get("time_after", "00:00"), c.get("time_before", "24:00")):
                return False
            if "weekdays" in c and DAYS[now.weekday()] not in c["weekdays"]:
                return False
            if "mode" in c and getattr(self.hub, "mode", "casa") not in _modes(c["mode"]):
                return False
            if "sun" in c and is_night(now, self.lat, self.lon) != (c["sun"] == "night"):
                return False
            if "device" in c and not satisfies(c, self.hub.states.get(c["device"], {}).get(c.get("property"))):
                return False
        return True

    def fire(self, rule: dict, reason: str, force: bool = False) -> bool:
        if not force and (rule.get("enabled", True) is False or not self.conditions_ok(rule.get("conditions"))):
            return False
        rid = rule["id"]
        if (old := self.tasks.get(rid)) and not old.done():
            old.cancel()  # modo "restart": una nueva ejecución reemplaza a la anterior
        self.tasks[rid] = asyncio.create_task(self._run(rule, reason))
        return True

    async def _run(self, rule: dict, reason: str) -> None:
        log.info("Automatización '%s' (%s)", rule["id"], reason)
        for a in rule["actions"]:
            if "delay" in a:
                await asyncio.sleep(a["delay"])
                continue
            if "notify" in a:
                if self.notifier:
                    await self.notifier.send("automation", rule.get("name", rule["id"]), a["notify"], a.get("level", "info"))
                continue
            try:
                await self.hub.set_device(a["device"], a["set"])
            except Exception as e:
                log.error("'%s': acción %s falló: %s", rule["id"], a, e)

    def run_manual(self, rid: str) -> bool:
        rule = next((r for r in self.rules if r["id"] == rid), None)
        if rule:
            self.fire(rule, "manual", force=True)
        return rule is not None

    async def on_event(self, ev: dict) -> None:
        if ev["type"] == "mode":
            for r in self.rules:
                if (r.get("trigger") or {}).get("mode") == ev["mode"]:
                    self.fire(r, f"modo {ev['mode']}")
            return
        if ev["type"] != "state":
            return
        for r in self.rules:
            t, rid = r.get("trigger") or {}, r["id"]
            p = t.get("property")
            # Ignora el primer valor tras arrancar: sin valor anterior no hay "cambio"
            if t.get("device") != ev["device"] or p not in ev["data"] or p not in ev["old"]:
                continue
            new, old = ev["state"][p], ev["old"][p]
            if not satisfies(t, new):
                if pt := self.pending.pop(rid, None):
                    pt.cancel()  # la condición dejó de cumplirse antes de 'for'
                continue
            if _eq(new, old) or (any(k in t for k in CMP) and satisfies(t, old)):
                continue
            if t.get("for"):
                if pt := self.pending.pop(rid, None):
                    pt.cancel()
                self.pending[rid] = asyncio.create_task(self._after(r, t["for"]))
            else:
                self.fire(r, f"{ev['device']}.{p}={new}")

    async def _after(self, rule: dict, secs: float) -> None:
        await asyncio.sleep(secs)
        self.pending.pop(rule["id"], None)
        self.fire(rule, f"tras {secs}s")

    def tick(self, now: dt.datetime) -> None:
        """Dispara las reglas por hora o por sol que tocan en este minuto (una sola vez)."""
        hm = now.strftime("%H:%M")
        key = now.date().isoformat() + hm
        for r in self.rules:
            t = r.get("trigger") or {}
            target = t.get("time") or (self.sun_hm(t["sun"], t.get("offset", 0), now) if "sun" in t else None)
            if target == hm and self._fired.get(r["id"]) != key:
                self._fired[r["id"]] = key
                self.fire(r, f"hora {hm}")

    async def clock(self) -> None:
        while True:
            self.tick(self.now())
            await asyncio.sleep(15)

    def summary(self) -> list[dict]:
        return [{"id": r["id"], "name": r.get("name", r["id"]), "enabled": r.get("enabled", True) is not False,
                 "trigger": r.get("trigger"), "running": bool((t := self.tasks.get(r["id"])) and not t.done())}
                for r in self.rules]

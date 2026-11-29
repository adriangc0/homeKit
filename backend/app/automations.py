"""Motor de automatizaciones definido en YAML (ver config/automations.yaml)."""
import asyncio
import datetime as dt
import logging
import re
from zoneinfo import ZoneInfo

import yaml

log = logging.getLogger("homekit.automations")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
HM = re.compile(r"^([01]\d|2[0-4]):[0-5]\d$")
CMP = ("to", "above", "below")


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


def validate_rules(data) -> list[dict]:
    if not isinstance(data, list):
        raise ValueError("el archivo debe ser una lista de automatizaciones")
    seen = set()
    for r in data:
        rid = r.get("id") if isinstance(r, dict) else None
        if not isinstance(rid, str) or rid in seen:
            raise ValueError(f"id ausente, no es texto o duplicado: {rid!r}")
        seen.add(rid)
        t = r.get("trigger")
        if not isinstance(t, dict):
            raise ValueError(f"{rid}: falta 'trigger'")
        if "time" in t:
            _check_hm(t["time"], rid)
        elif not (t.get("device") and t.get("property")):
            raise ValueError(f"{rid}: el trigger necesita 'time' o 'device' + 'property'")
        for c in r.get("conditions") or []:
            for k in ("time_after", "time_before"):
                if k in c:
                    _check_hm(c[k], rid)
            if "weekdays" in c and not set(c["weekdays"]) <= set(DAYS):
                raise ValueError(f"{rid}: weekdays debe usar {DAYS}")
        acts = r.get("actions")
        if not isinstance(acts, list) or not acts:
            raise ValueError(f"{rid}: faltan 'actions'")
        for a in acts:
            if not (("delay" in a and _num(a["delay"])) or (a.get("device") and isinstance(a.get("set"), dict))):
                raise ValueError(f"{rid}: acción inválida {a}")
    return data


class Engine:
    def __init__(self, hub, path: str, tz: str) -> None:
        self.hub, self.path, self.tz = hub, path, ZoneInfo(tz)
        self.rules: list[dict] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self.pending: dict[str, asyncio.Task] = {}
        self._fired: dict[str, str] = {}
        hub.listeners.append(self.on_event)

    def load(self) -> None:
        with open(self.path, encoding="utf-8") as f:
            rules = validate_rules(yaml.safe_load(f) or [])
        for t in [*self.tasks.values(), *self.pending.values()]:
            t.cancel()
        self.tasks.clear()
        self.pending.clear()
        self.rules = rules
        log.info("%d automatizaciones cargadas", len(rules))

    def now(self) -> dt.datetime:
        return dt.datetime.now(self.tz)

    def conditions_ok(self, conds) -> bool:
        now = self.now()
        hm = now.strftime("%H:%M")
        for c in conds or []:
            if ("time_after" in c or "time_before" in c) and not in_window(
                    hm, c.get("time_after", "00:00"), c.get("time_before", "24:00")):
                return False
            if "weekdays" in c and DAYS[now.weekday()] not in c["weekdays"]:
                return False
            if "device" in c and not satisfies(c, self.hub.states.get(c["device"], {}).get(c.get("property"))):
                return False
        return True

    def fire(self, rule: dict, reason: str, force: bool = False) -> None:
        if not force and (rule.get("enabled", True) is False or not self.conditions_ok(rule.get("conditions"))):
            return
        rid = rule["id"]
        if (old := self.tasks.get(rid)) and not old.done():
            old.cancel()  # modo "restart": una nueva ejecución reemplaza a la anterior
        self.tasks[rid] = asyncio.create_task(self._run(rule, reason))

    async def _run(self, rule: dict, reason: str) -> None:
        log.info("Automatización '%s' (%s)", rule["id"], reason)
        for a in rule["actions"]:
            if "delay" in a:
                await asyncio.sleep(a["delay"])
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
        if ev["type"] != "state":
            return
        for r in self.rules:
            t, rid = r["trigger"], r["id"]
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

    async def clock(self) -> None:
        while True:
            now = self.now()
            hm = now.strftime("%H:%M")
            key = now.date().isoformat() + hm
            for r in self.rules:
                if r["trigger"].get("time") == hm and self._fired.get(r["id"]) != key:
                    self._fired[r["id"]] = key
                    self.fire(r, f"hora {hm}")
            await asyncio.sleep(15)

    def summary(self) -> list[dict]:
        return [{"id": r["id"], "name": r.get("name", r["id"]), "enabled": r.get("enabled", True) is not False,
                 "trigger": r["trigger"], "running": bool((t := self.tasks.get(r["id"])) and not t.done())}
                for r in self.rules]

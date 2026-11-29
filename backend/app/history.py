"""Histórico de valores numéricos y binarios (temperatura, consumo, encendido…) en SQLite."""
import asyncio
import time

from . import db

HEARTBEAT = 300      # si el valor no cambia, guarda como mucho un punto cada 5 min
MAX_GAP = 3600       # tramo máximo al integrar energía (dispositivo sin datos)
MAX_POINTS = 300     # puntos máximos devueltos por consulta (se agregan por intervalos)


def chartable(f: dict) -> bool:
    return f.get("type") in ("numeric", "binary")


def to_number(f: dict, v) -> float | None:
    if f.get("type") == "binary":
        return 1.0 if v == f.get("value_on") else 0.0 if v == f.get("value_off") else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class History:
    def __init__(self, hub, days: int) -> None:
        self.hub, self.days = hub, days
        self._last: dict[tuple[str, str], tuple[float, float]] = {}
        hub.listeners.append(self.on_event)

    async def on_event(self, ev: dict) -> None:
        if ev["type"] != "state" or not (dev := self.hub.devices.get(ev["device"])):
            return
        now, rows = time.time(), []
        for f in dev["features"]:
            p = f["property"]
            if p not in ev["data"] or not chartable(f) or (v := to_number(f, ev["data"][p])) is None:
                continue
            key = (ev["device"], p)
            last = self._last.get(key)
            if last and last[1] == v and now - last[0] < HEARTBEAT:
                continue
            self._last[key] = (now, v)
            rows.append((ev["device"], p, now, v))
        if rows:
            db.many("INSERT INTO history(device,property,ts,value) VALUES(?,?,?,?)", rows)

    def query(self, device: str, prop: str, hours: int) -> list[list[float]]:
        """Devuelve [[ts, valor]] agregando por intervalos (media) para no pasar de MAX_POINTS."""
        now = time.time()
        since = now - hours * 3600
        bucket = hours * 3600 / MAX_POINTS
        rows = db.q("SELECT AVG(ts) t, AVG(value) v FROM history WHERE device=? AND property=? AND ts>=? "
                    "GROUP BY CAST((ts-?)/? AS INTEGER) ORDER BY t", (device, prop, since, since, bucket))
        return [[round(r["t"], 1), round(r["v"], 3)] for r in rows]

    def energy_kwh(self, device: str, prop: str, since: float, now: float | None = None) -> float:
        """Integra la potencia (W) en el tiempo: cada valor se mantiene hasta el siguiente (máx. 1 h por tramo)."""
        now = now or time.time()
        rows = db.q("SELECT ts, value FROM history WHERE device=? AND property=? AND ts<? ORDER BY ts DESC LIMIT 1",
                    (device, prop, since))
        rows = [(since, rows[0]["value"])] if rows else []
        rows += [(r["ts"], r["value"]) for r in db.q(
            "SELECT ts, value FROM history WHERE device=? AND property=? AND ts>=? AND ts<? ORDER BY ts",
            (device, prop, since, now))]
        wh = 0.0
        for (t, v), nxt in zip(rows, [r[0] for r in rows[1:]] + [now]):
            wh += max(v, 0) * min(nxt - t, MAX_GAP) / 3600
        return round(wh / 1000, 3)

    def prune(self) -> None:
        db.q("DELETE FROM history WHERE ts<?", (time.time() - self.days * 86400,))

    async def janitor(self) -> None:
        while True:
            self.prune()
            await asyncio.sleep(3600)

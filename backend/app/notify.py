"""Avisos: bandeja en el panel (siempre, local) y envío opcional al móvil vía ntfy (propio o ntfy.sh).

Los eventos se detectan escuchando el Hub; cada tipo se activa/desactiva desde el panel.
Un mismo aviso no se repite dentro de su tiempo de espera, para no saturar el móvil."""
import asyncio
import logging
import re
import time
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from . import db
from .modes import MODES

log = logging.getLogger("homekit.notify")

EVENTS = {
    "intrusion": "Movimiento, puerta o ventana con la casa en modo Fuera o Vacaciones",
    "hazard": "Fuga de agua o humo",
    "offline": "Un dispositivo o Zigbee se desconecta",
    "battery": "Batería baja (menos del 15 %)",
    "login": "Inicio de sesión desde una IP nueva",
    "automation": "Avisos enviados por rutinas",
}
LEVELS = {"info": 3, "warning": 4, "alert": 5}          # prioridad ntfy
TAGS = {"info": "house", "warning": "warning", "alert": "rotating_light"}
COOLDOWN = {"intrusion": 300, "hazard": 60, "offline": 1800, "battery": 86400, "login": 0, "automation": 0}
AWAY = ("fuera", "vacaciones")
TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RETENTION_DAYS = 30


def _defaults() -> dict:
    # token vacío = sin token (no es una credencial escrita en el código)
    return {"events": {k: True for k in EVENTS}, "ntfy": {"url": "", "topic": "", "token": ""}}  # nosec B105


class Notifier:
    def __init__(self, hub, client_factory: Callable[..., Any] = httpx.AsyncClient) -> None:
        self.hub, self.client_factory = hub, client_factory
        self._last: dict[str, float] = {}
        hub.listeners.append(self.on_event)

    # ---------- Ajustes ----------
    def settings(self) -> dict:
        cfg, saved = _defaults(), db.kv_get("notify", {}) or {}
        cfg["events"].update({k: bool(v) for k, v in (saved.get("events") or {}).items() if k in EVENTS})
        cfg["ntfy"].update({k: str(v) for k, v in (saved.get("ntfy") or {}).items() if k in cfg["ntfy"]})
        return cfg

    def public_settings(self) -> dict:
        cfg = self.settings()
        return {"events": [{"id": k, "label": v, "enabled": cfg["events"][k]} for k, v in EVENTS.items()],
                "ntfy": {"url": cfg["ntfy"]["url"], "topic": cfg["ntfy"]["topic"], "token_set": bool(cfg["ntfy"]["token"])}}

    def save_settings(self, events: dict[str, bool] | None, url: str | None, topic: str | None, token: str | None) -> None:
        """token=None conserva el actual; token="" lo borra."""
        cfg = self.settings()
        if events:
            unknown = set(events) - set(EVENTS)
            if unknown:
                raise ValueError(f"Eventos desconocidos: {', '.join(sorted(unknown))}")
            cfg["events"].update({k: bool(v) for k, v in events.items()})
        if url is not None:
            url = url.strip().rstrip("/")
            p = urlparse(url)
            if url and (p.scheme not in ("http", "https") or not p.netloc):
                raise ValueError("La URL de ntfy debe empezar por http:// o https://")
            cfg["ntfy"]["url"] = url
        if topic is not None:
            topic = topic.strip()
            if topic and not TOPIC.match(topic):
                raise ValueError("El tema solo puede tener letras, números, _ o - (máx. 64)")
            cfg["ntfy"]["topic"] = topic
        if token is not None:
            cfg["ntfy"]["token"] = token.strip()
        db.kv_set("notify", cfg)

    # ---------- Envío ----------
    async def send(self, kind: str, title: str, body: str, level: str = "info",
                   key: str | None = None, force: bool = False) -> dict:
        """Guarda el aviso, lo emite al panel y lo manda a ntfy si está configurado."""
        cfg = self.settings()
        if not force and not cfg["events"].get(kind, False):
            return {"sent": False, "reason": "desactivado"}
        key = key or f"{kind}:{title}"
        now = time.time()
        if not force and now - self._last.get(key, 0) < COOLDOWN.get(kind, 0):
            return {"sent": False, "reason": "repetido"}
        self._last[key] = now
        level = level if level in LEVELS else "info"
        row = db.q("INSERT INTO notifications(ts,kind,level,title,body) VALUES(?,?,?,?,?) RETURNING id",
                   (now, kind, level, title[:120], body[:500]))
        await self.hub.emit({"type": "notification", "id": row[0]["id"], "ts": now, "kind": kind, "level": level,
                             "title": title[:120], "body": body[:500]})
        return {"sent": True, "ntfy": await self._ntfy(cfg["ntfy"], title, body, level)}

    async def _ntfy(self, n: dict, title: str, body: str, level: str) -> str:
        if not (n["url"] and n["topic"]):
            return "sin configurar"
        headers = {"Authorization": f"Bearer {n['token']}"} if n["token"] else {}
        payload = {"topic": n["topic"], "title": title, "message": body, "priority": LEVELS[level], "tags": [TAGS[level]]}
        try:
            async with self.client_factory(timeout=10) as client:
                r = await client.post(n["url"], json=payload, headers=headers)
                r.raise_for_status()
            return "ok"
        except Exception as e:  # el aviso queda en el panel aunque falle el móvil
            log.warning("ntfy: no se pudo enviar el aviso: %s", e)
            return f"error: {e}"

    # ---------- Detección de eventos ----------
    def _title(self, name: str) -> str:
        d = self.hub.devices.get(name) or {}
        return (self.hub.meta.get(d.get("ieee") or "", {}) or {}).get("label") or name

    async def on_event(self, ev: dict) -> None:
        t = ev["type"]
        if t == "availability" and ev["available"] is False:
            await self.send("offline", f"{self._title(ev['device'])} se ha desconectado",
                            "Revisa que tenga corriente o batería y que esté cerca de otro dispositivo Zigbee.",
                            "warning", key=f"offline:{ev['device']}")
        elif t == "bridge" and ev["online"] is False:
            await self.send("offline", "Zigbee2MQTT se ha desconectado",
                            "Ningún dispositivo Zigbee responderá hasta que vuelva.", "warning", key="offline:bridge")
        elif t == "state":
            await self._check_state(ev)

    async def _check_state(self, ev: dict) -> None:
        name, data, old = ev["device"], ev["data"], ev["old"]
        title = self._title(name)

        def changed_to(prop: str, value) -> bool:
            return prop in data and data[prop] == value and old.get(prop) != value

        battery = data.get("battery")
        if isinstance(battery, (int, float)) and not isinstance(battery, bool) and battery < 15:
            await self.send("battery", f"Batería baja en {title}", f"Le queda un {battery:g} %. Cámbiala pronto.",
                            "info", key=f"battery:{name}")
        for prop, what in (("water_leak", "fuga de agua"), ("smoke", "humo")):
            if changed_to(prop, True):
                await self.send("hazard", f"Detectado {what}: {title}", "Compruébalo cuanto antes.", "alert",
                                key=f"hazard:{name}:{prop}")
        if getattr(self.hub, "mode", "casa") in AWAY:
            what = ("movimiento" if changed_to("occupancy", True) or changed_to("presence", True)
                    else "apertura" if changed_to("contact", False) else None)
            if what:
                await self.send("intrusion", f"Detectado {what}: {title}",
                                f"La casa está en modo {MODES.get(self.hub.mode, self.hub.mode)} y {title} ha detectado {what}.", "alert",
                                key=f"intrusion:{name}")

    # ---------- Bandeja ----------
    @staticmethod
    def inbox(limit: int = 50) -> dict:
        rows = [dict(r) for r in db.q("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,))]
        unread = db.q("SELECT COUNT(*) n FROM notifications WHERE read=0")[0]["n"]
        return {"items": rows, "unread": unread}

    @staticmethod
    def mark_all_read() -> None:
        db.q("UPDATE notifications SET read=1 WHERE read=0")

    async def janitor(self) -> None:
        while True:
            db.q("DELETE FROM notifications WHERE ts<?", (time.time() - RETENTION_DAYS * 86400,))
            await asyncio.sleep(3600)

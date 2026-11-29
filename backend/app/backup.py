"""Copias de seguridad.

- Automáticas: una instantánea diaria de la base de datos completa (+ automations.yaml) en el
  servidor, conservando las últimas N. Incluye usuarios y secretos, así que NO sale del servidor.
- Exportar/restaurar configuración desde el panel (JSON): rutinas, habitaciones/nombres, modo y
  ajustes de avisos. No incluye usuarios, contraseñas ni el token de ntfy.
"""
import asyncio
import datetime as dt
import logging
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import db
from .automations import validate_rules
from .modes import MODES

log = logging.getLogger("homekit.backup")
FORMAT = 1


class Backups:
    def __init__(self, engine, hub, modes, notifier, directory: str, keep: int = 7) -> None:
        self.engine, self.hub, self.modes, self.notifier = engine, hub, modes, notifier
        self.dir, self.keep = Path(directory), keep

    # ---------- Exportar / restaurar configuración ----------
    def export(self) -> dict:
        cfg = self.notifier.settings()
        return {
            "app": "homekit", "format": FORMAT, "created": time.time(),
            "automations": self.engine.rules,
            "devices": [{"ieee": r["ieee"], "room": r["room"], "label": r["label"]}
                        for r in db.q("SELECT * FROM device_meta ORDER BY ieee")],
            "mode": self.hub.mode,
            "notify": {"events": cfg["events"], "url": cfg["ntfy"]["url"], "topic": cfg["ntfy"]["topic"]},
        }

    @staticmethod
    def _validate(data) -> None:
        """Valida todo ANTES de aplicar nada, para no dejar una restauración a medias."""
        if not isinstance(data, dict) or data.get("app") != "homekit":
            raise ValueError("El archivo no es una copia de HomeKit")
        if data.get("format") != FORMAT:
            raise ValueError(f"Formato de copia no compatible: {data.get('format')!r}")
        if "automations" in data:
            validate_rules(data["automations"])
        devices = data.get("devices", [])
        if not isinstance(devices, list):
            raise ValueError("'devices' debe ser una lista")
        for d in devices:
            ok = (isinstance(d, dict) and isinstance(d.get("ieee"), str) and 0 < len(d["ieee"]) <= 64
                  and all(d.get(k) is None or (isinstance(d[k], str) and len(d[k]) <= n) for k, n in (("room", 40), ("label", 60))))
            if not ok:
                raise ValueError(f"Dispositivo inválido en la copia: {d!r}")
        if "mode" in data and data["mode"] not in MODES:
            raise ValueError(f"Modo desconocido: {data['mode']!r}")
        if "notify" in data and not isinstance(data["notify"], dict):
            raise ValueError("'notify' debe ser un objeto")

    async def restore(self, data) -> dict:
        self._validate(data)
        previous = self.notifier.settings()
        if n := data.get("notify"):  # valida y guarda URL/tema/eventos (lanza ValueError si no son válidos)
            self.notifier.save_settings(n.get("events"), n.get("url"), n.get("topic"), None)
        try:
            if "automations" in data:  # valida también contra los dispositivos conocidos
                self.engine.save(data["automations"])
        except Exception:
            db.kv_set("notify", previous)  # deshace los avisos: nada queda a medias
            raise
        devices = data.get("devices", [])
        db.many("INSERT INTO device_meta(ieee,room,label) VALUES(?,?,?) "
                "ON CONFLICT(ieee) DO UPDATE SET room=excluded.room, label=excluded.label",
                [(d["ieee"], d.get("room"), d.get("label")) for d in devices])
        self.hub.meta = {r["ieee"]: {"room": r["room"], "label": r["label"]} for r in db.q("SELECT * FROM device_meta")}
        if "mode" in data:
            await self.modes.set(data["mode"])
        await self.hub.emit({"type": "devices"})
        return {"automations": len(data.get("automations", self.engine.rules)), "devices": len(devices),
                "mode": self.hub.mode}

    # ---------- Instantáneas automáticas en el servidor ----------
    def snapshot(self) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = self.dir / f"homekit-{stamp}.db"
        src = db.conn()
        with db._lock, closing(sqlite3.connect(dest)) as out:  # copia consistente aunque la BD esté en uso
            src.backup(out)
        rules = Path(self.engine.path)
        if rules.exists():
            shutil.copyfile(rules, self.dir / f"homekit-{stamp}.yaml")
        self._prune()
        log.info("Copia de seguridad creada: %s", dest.name)
        return dest

    def _prune(self) -> None:
        for old in sorted(self.dir.glob("homekit-*.db"))[:-self.keep]:
            old.unlink(missing_ok=True)
            old.with_suffix(".yaml").unlink(missing_ok=True)

    def list(self) -> list[dict]:
        if not self.dir.exists():
            return []
        return [{"name": p.name, "size": p.stat().st_size, "created": p.stat().st_mtime}
                for p in sorted(self.dir.glob("homekit-*.db"), reverse=True)]

    async def scheduler(self, interval: float = 3600) -> None:
        """Comprueba cada hora si ya hay copia de hoy; si no, la crea."""
        while True:
            today = dt.date.today().strftime("%Y%m%d")
            if not any(p.name.startswith(f"homekit-{today}") for p in self.dir.glob("homekit-*.db")):
                try:
                    await asyncio.to_thread(self.snapshot)
                except Exception as e:
                    log.error("No se pudo crear la copia de seguridad: %s", e)
            await asyncio.sleep(interval)

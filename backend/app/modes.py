"""Modos de casa (en casa / fuera / noche / vacaciones): estado global que usan automatizaciones y presencia."""
from . import db

MODES = {"casa": "En casa", "fuera": "Fuera", "noche": "Noche", "vacaciones": "Vacaciones"}
DEFAULT = "casa"


class Modes:
    def __init__(self, hub) -> None:
        self.hub = hub

    def load(self) -> None:
        mode = db.kv_get("mode", DEFAULT)
        self.hub.mode = mode if mode in MODES else DEFAULT

    async def set(self, mode: str) -> str:
        if mode not in MODES:
            raise ValueError(f"Modo desconocido: {mode}")
        old = self.hub.mode
        if mode != old:
            self.hub.mode = mode
            db.kv_set("mode", mode)
            await self.hub.emit({"type": "mode", "mode": mode, "old": old})
        return old

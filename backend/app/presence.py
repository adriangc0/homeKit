"""Simulación de presencia: en modo vacaciones enciende y apaga luces al azar por la noche,
para que la casa parezca habitada. Solo actúa entre (atardecer - 30 min) y la hora de fin."""
import asyncio
import datetime as dt
import logging
import random

from .sun import sun_times

log = logging.getLogger("homekit.presence")
MAX_ON = 2           # luces simuladas encendidas a la vez
CHANCE = 0.3         # probabilidad por minuto de encender otra luz
MINUTES = (10, 45)   # duración de cada encendido


class PresenceSimulator:
    def __init__(self, hub, tz: dt.tzinfo, lat: float, lon: float, end: str = "23:30", rng=random) -> None:
        self.hub, self.tz, self.lat, self.lon, self.rng = hub, tz, lat, lon, rng
        self.end = dt.time.fromisoformat(end)
        self.on: dict[str, dt.datetime] = {}
        self._task: asyncio.Task | None = None
        hub.listeners.append(self.on_event)

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def window(self, now: dt.datetime) -> bool:
        times = sun_times(now.date(), self.lat, self.lon, self.tz)
        start = (times[1] if times else now.replace(hour=19, minute=0)) - dt.timedelta(minutes=30)
        return start <= now <= now.replace(hour=self.end.hour, minute=self.end.minute, second=0, microsecond=0)

    async def on_event(self, ev: dict) -> None:
        if ev["type"] == "mode":
            if ev["mode"] == "vacaciones":
                self.start()
            elif ev.get("old") == "vacaciones":
                await self.stop()

    def start(self) -> None:
        if not self.active:
            log.info("Simulación de presencia activada")
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        for name in list(self.on):
            await self._set(name, "OFF")
        self.on.clear()

    async def _loop(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(60)

    async def _set(self, name: str, state: str) -> None:
        try:
            await self.hub.set_device(name, {"state": state})
        except Exception as e:
            log.warning("Presencia: no se pudo poner %s en %s: %s", name, state, e)

    async def tick(self, now: dt.datetime | None = None) -> None:
        now = now or dt.datetime.now(self.tz)
        inside = self.window(now)
        for name, until in list(self.on.items()):
            if now >= until or not inside:
                await self._set(name, "OFF")
                del self.on[name]
        lights = [n for n, d in self.hub.devices.items() if d.get("kind") == "light" and n not in self.on]
        if inside and lights and len(self.on) < MAX_ON and self.rng.random() < CHANCE:
            name = self.rng.choice(lights)
            await self._set(name, "ON")
            self.on[name] = now + dt.timedelta(minutes=self.rng.randint(*MINUTES))

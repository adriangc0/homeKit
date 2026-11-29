"""Arranque de DESARROLLO sin Docker (Windows/Linux/macOS): broker MQTT (amqtt) + backend + simulador.

    cd backend && pip install -r requirements.txt amqtt
    python ../scripts/dev.py            ->  http://localhost:8000

Solo para probar en tu PC: escucha únicamente en 127.0.0.1, sin HTTPS y con MQTT sin contraseña.
"""
import asyncio
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "backend" / "dev-data"
DATA.mkdir(exist_ok=True)
os.environ.update(
    MQTT_HOST="127.0.0.1", MQTT_USER="", MQTT_PASSWORD="", COOKIE_SECURE="false",
    DB_PATH=str(DATA / "homekit.db"), BACKUP_DIR=str(DATA / "backups"), AUTOMATIONS_PATH=str(ROOT / "config" / "automations.yaml"),
)
sys.path.insert(0, str(ROOT / "backend"))
if sys.platform == "win32":  # paho-mqtt necesita el bucle "selector" en Windows
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

PORT = int(os.environ.get("PORT", "8000"))
# SIM=0 desactiva los dispositivos simulados (p. ej. al conectar con un Home Assistant real: HA_URL, HA_TOKEN, READ_ONLY=1)
SIM = os.environ.get("SIM", "1") == "1"
# El token de Home Assistant puede ir en backend/dev-data/ha_token.txt (ignorado por git) en vez de en el entorno
_token_file = DATA / "ha_token.txt"
if not os.environ.get("HA_TOKEN") and _token_file.exists():
    os.environ["HA_TOKEN"] = _token_file.read_text(encoding="utf-8").strip()
if SIM:
    os.environ.setdefault("SIM_WIFI", "1")


async def run_simulator() -> None:
    from app import simulator
    while True:
        try:
            await simulator.main()
        except Exception as e:
            print("Simulador: reintentando…", e)
        await asyncio.sleep(3)


async def main() -> None:
    import uvicorn
    from amqtt.broker import Broker

    from app import auth, db

    broker = Broker({
        "listeners": {"default": {"type": "tcp", "bind": "127.0.0.1:1883"}},
        "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}},
    })
    await broker.start()

    db.conn()
    if not db.q("SELECT 1 FROM users"):
        pw = os.environ.get("DEV_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
        auth.create_user("admin", pw, "admin")
        print(f"\n  Usuario creado ->  admin / {pw}\n")

    sim = asyncio.create_task(run_simulator()) if SIM else None
    if os.environ.get("HA_URL"):
        print(f"  Home Assistant: {os.environ['HA_URL']}  (solo lectura: {os.environ.get('READ_ONLY', '0')})")
    print(f"  Panel: http://localhost:{PORT}\n")
    await uvicorn.Server(uvicorn.Config("app.main:app", host="127.0.0.1", port=PORT, log_level="warning")).serve()
    if sim:
        sim.cancel()
    await broker.shutdown()


if __name__ == "__main__":
    asyncio.run(main())

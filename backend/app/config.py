from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 1883
    mqtt_user: str = "homekit"
    mqtt_password: str = ""
    z2m_base_topic: str = "zigbee2mqtt"
    db_path: str = "/data/homekit.db"
    automations_path: str = "/config/automations.yaml"
    session_hours: int = 24 * 7
    cookie_secure: bool = True
    timezone: str = "Europe/Madrid"
    history_days: int = 30
    latitude: float = 40.4168      # para amanecer/atardecer (por defecto Madrid)
    longitude: float = -3.7038
    energy_price: float = 0.15     # €/kWh para estimar costes
    presence_end: str = "23:30"    # hora a la que termina la simulación de presencia
    backup_dir: str = "/data/backups"   # copias diarias de la BD
    backup_keep: int = 7
    discovery_prefix: str = "homeassistant"   # autodescubrimiento de dispositivos Wi-Fi
    ha_url: str = ""         # p. ej. http://192.168.1.50:8123 (puente con Home Assistant)
    ha_token: str = ""       # token de acceso de larga duración de Home Assistant
    read_only: bool = False  # True: HomeKit no envía ninguna orden (para probar sin riesgo)


settings = Settings()

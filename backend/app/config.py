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


settings = Settings()

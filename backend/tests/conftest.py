"""Configuración común: BD en memoria y copia temporal de automations.yaml (antes de importar la app)."""
import os
import pathlib
import shutil
import tempfile

_tmp = pathlib.Path(tempfile.mkdtemp(prefix="homekit-test-"))
shutil.copy(pathlib.Path(__file__).resolve().parents[2] / "config" / "automations.yaml", _tmp / "automations.yaml")
os.environ.update(DB_PATH=":memory:", AUTOMATIONS_PATH=str(_tmp / "automations.yaml"), COOKIE_SECURE="false",
                  BACKUP_DIR=str(_tmp / "backups"),
                  MQTT_HOST="127.0.0.1")

import pytest  # noqa: E402


class FakeMsg:
    def __init__(self, topic, payload):
        self.topic, self.payload = topic, payload


class FakeClient:
    """Sustituto de aiomqtt.Client: registra publicaciones y entrega mensajes predefinidos."""

    def __init__(self, messages=()):
        self.published, self.subscribed, self._messages = [], [], list(messages)

    def __call__(self, *a, **kw):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def subscribe(self, topic):
        self.subscribed.append(topic)

    async def publish(self, topic, payload=None, retain=False, qos=0):
        self.published.append((topic, payload, retain))

    @property
    def messages(self):
        async def gen():
            for m in self._messages:
                yield m
        return gen()


class FakeHub:
    def __init__(self, devices=None):
        self.listeners, self.states, self.sent, self.mode = [], {}, [], "casa"
        self.devices = devices or {}

    async def set_device(self, name, payload):
        self.sent.append((name, payload))

    async def emit(self, ev):
        for fn in self.listeners:
            await fn(ev)


@pytest.fixture
def tmp_tmp():
    return _tmp

"""Tests de copias de seguridad: exportar/restaurar (atómico), instantáneas diarias, rotación y API."""
import asyncio
import copy
import datetime as dt
import sqlite3

import pytest

from app import db, main
from app.backup import Backups
from test_api import H, client  # noqa: F401  (fixture compartido del cliente admin)


@pytest.fixture
def backups(tmp_path, monkeypatch):
    monkeypatch.setattr(main.backups, "dir", tmp_path / "copias")
    return main.backups


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_export_restore_roundtrip(client, backups):  # noqa: F811
    client.put("/api/devices/luz_pasillo/meta", json={"room": "Pasillo", "label": "Luz entrada"}, headers=H)
    r = client.get("/api/backup")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["app"] == "homekit" and {"ieee": "0x02", "room": "Pasillo", "label": "Luz entrada"} in data["devices"]
    assert "token" not in data["notify"] and "users" not in data   # ni secretos ni usuarios

    mod = copy.deepcopy(data)
    mod["devices"] = [{"ieee": "0x02", "room": "Entrada", "label": None}]
    mod["mode"] = "noche"
    mod["automations"] = [r for r in data["automations"] if r["id"] != "todo_apagado"]
    res = client.post("/api/backup/restore", json=mod, headers=H)
    assert res.status_code == 200 and res.json()["mode"] == "noche"
    devs = {d["name"]: d for d in client.get("/api/devices").json()}
    assert devs["luz_pasillo"]["room"] == "Entrada"
    assert "todo_apagado" not in [a["id"] for a in client.get("/api/automations").json()]
    assert client.post("/api/backup/restore", json=data, headers=H).status_code == 200   # vuelve al original
    client.put("/api/mode", json={"mode": "casa"}, headers=H)


@pytest.mark.parametrize("bad", [
    {"app": "otra"},
    {"app": "homekit", "format": 99},
    {"app": "homekit", "format": 1, "automations": [{"id": "x"}]},
    {"app": "homekit", "format": 1, "devices": "x"},
    {"app": "homekit", "format": 1, "devices": [{"ieee": ""}]},
    {"app": "homekit", "format": 1, "devices": [{"ieee": "0x1", "room": "x" * 41}]},
    {"app": "homekit", "format": 1, "mode": "fiesta"},
    {"app": "homekit", "format": 1, "notify": "x"},
    {"app": "homekit", "format": 1, "notify": {"url": "ftp://x"}},
])
def test_restore_rejects_invalid(client, bad):  # noqa: F811
    assert client.post("/api/backup/restore", json=bad, headers=H).status_code == 400


def test_restore_is_atomic(client):  # noqa: F811
    before = main.notifier.settings()
    bad = {"app": "homekit", "format": 1, "notify": {"topic": "otro_tema"},
           "automations": [{"id": "x", "actions": [{"device": "no-existe", "set": {"state": "ON"}}]}]}
    assert client.post("/api/backup/restore", json=bad, headers=H).status_code == 400
    assert main.notifier.settings() == before   # los avisos se deshacen si fallan las rutinas


def test_snapshots_rotation_and_api(client, backups, monkeypatch):  # noqa: F811
    backups.keep = 2
    assert client.get("/api/backups").json() == []
    names = []
    for i in range(3):
        stamp = dt.datetime(2026, 1, 1, 10, 0, i)
        monkeypatch.setattr("app.backup.dt.datetime", type("D", (dt.datetime,), {"now": staticmethod(lambda s=stamp: s)}))
        names.append(backups.snapshot().name)
    listed = [b["name"] for b in client.get("/api/backups").json()]
    assert listed == names[:0:-1]                      # solo las 2 más recientes, la última primero
    assert not (backups.dir / names[0]).exists() and not (backups.dir / names[0].replace(".db", ".yaml")).exists()
    with sqlite3.connect(backups.dir / names[-1]) as c:   # la copia es una BD válida y completa
        assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 1
    folder = backups.dir
    monkeypatch.undo()
    monkeypatch.setattr(main.backups, "dir", folder)
    assert len(client.post("/api/backups", headers=H).json()) == 2


def test_snapshot_api_error(client, monkeypatch):  # noqa: F811
    def boom():
        raise OSError("disco lleno")
    monkeypatch.setattr(main.backups, "snapshot", boom)
    r = client.post("/api/backups", headers=H)
    assert r.status_code == 500 and "disco lleno" in r.json()["detail"]


def test_list_without_dir(backups):
    assert backups.list() == []


def test_scheduler_creates_daily_copy_once(backups, monkeypatch):
    calls = []
    real = backups.snapshot
    monkeypatch.setattr(backups, "snapshot", lambda: calls.append(1) or real())

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(Backups.scheduler(backups, 0.01), 0.5)

    run(go())
    assert len(calls) == 1  # ya hay copia de hoy: no repite

    def broken():
        raise OSError("sin permiso")
    monkeypatch.setattr(backups, "snapshot", broken)
    for p in backups.dir.glob("*"):
        p.unlink()

    async def go2():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(Backups.scheduler(backups, 0.01), 0.5)   # el error se registra, no rompe el bucle

    run(go2())


def test_non_admin_forbidden(client):  # noqa: F811
    from fastapi.testclient import TestClient
    from app import auth
    auth.create_user("copia_user", "copia-password-1")
    u = TestClient(main.app)
    u.post("/api/auth/login", json={"username": "copia_user", "password": "copia-password-1"}, headers=H)
    for method, path in (("get", "/api/backup"), ("get", "/api/backups"), ("post", "/api/backups"), ("post", "/api/backup/restore")):
        kw = {"headers": H, "json": {}} if method == "post" else {}
        assert getattr(u, method)(path, **kw).status_code == 403
    assert db.q("SELECT 1 FROM users WHERE username='copia_user'")

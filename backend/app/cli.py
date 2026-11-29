"""Uso: python -m app.cli create-user <usuario> [--admin] | set-password <usuario> | reset-2fa <usuario>"""
import argparse
import getpass
import sqlite3
import sys

from . import auth


def main() -> None:
    p = argparse.ArgumentParser(prog="homekit")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("username")
    c.add_argument("--admin", action="store_true")
    sub.add_parser("set-password").add_argument("username")
    sub.add_parser("reset-2fa", help="quita la 2FA de un usuario (si perdió el móvil)").add_argument("username")
    a = p.parse_args()

    if a.cmd == "reset-2fa":
        if not auth.reset_totp_by_name(a.username):
            sys.exit("Usuario no encontrado")
        print("✔ 2FA desactivada")
        return

    pw = getpass.getpass("Contraseña (mín. 10 caracteres): ")
    if pw != getpass.getpass("Repítela: "):
        sys.exit("Las contraseñas no coinciden")
    try:
        if a.cmd == "create-user":
            auth.create_user(a.username, pw, "admin" if a.admin else "user")
        elif not auth.set_password(a.username, pw):
            sys.exit("Usuario no encontrado")
    except (ValueError, sqlite3.IntegrityError) as e:
        sys.exit(f"Error: {e}")
    print("✔ Hecho")


if __name__ == "__main__":  # pragma: no cover
    main()

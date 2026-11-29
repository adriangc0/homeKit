"""Capturas del panel (escritorio, móvil, claro/oscuro) para revisar el diseño.

    HK_PASSWORD=... python scripts/ui_screenshots.py carpeta_salida   (con scripts/dev.py en marcha)
Usa el Edge instalado (channel="msedge"); no descarga navegadores."""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1])
URL = "http://127.0.0.1:8000"
import os
USER, PW = os.environ.get("HK_USER", "admin"), os.environ["HK_PASSWORD"]
errors = []


def login(page):
    page.goto(URL)
    page.fill("input[name=username]", USER)
    page.fill("input[name=password]", PW)
    page.click("#login-form button")
    page.wait_for_selector(".tile")
    page.wait_for_timeout(600)


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    for scheme in ("light", "dark"):
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme=scheme, locale="es-ES")
        page = ctx.new_page()
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(URL)
        page.wait_for_selector("#login-form")
        page.screenshot(path=OUT / f"login-{scheme}.png")
        login(page)
        if scheme == "light":  # enciende una luz para ver el estado "encendido"
            btn = page.locator(".tile:not(.is-on) .power").first
            if btn.count():
                btn.click()
                page.wait_for_timeout(800)
        page.screenshot(path=OUT / f"home-{scheme}.png", full_page=True)
        if scheme == "light":
            page.click("nav.tabs button[data-tab=auto]")
            page.wait_for_timeout(300)
            page.locator(".rules .icon").first.click()
            page.wait_for_timeout(300)
            page.screenshot(path=OUT / "editor.png")
            page.keyboard.press("Escape")
            page.click("nav.tabs button[data-tab=energy]")
            page.wait_for_timeout(500)
            page.screenshot(path=OUT / "energy.png")
        ctx.close()
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, color_scheme="light",
                              locale="es-ES", is_mobile=True, has_touch=True)
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    login(page)
    page.screenshot(path=OUT / "mobile-home.png")
    page.click("nav.tabs button[data-tab=auto]")
    page.wait_for_timeout(300)
    page.screenshot(path=OUT / "mobile-rules.png")
    browser.close()
print("errores JS:", errors or "ninguno")

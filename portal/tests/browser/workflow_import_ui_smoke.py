"""Chromium: imported responsibility is visibly unresolved until locally selected."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

BASE = "http://127.0.0.1:8790"
OUTPUT = Path("browser-artifacts/workflow-import")
OUTPUT.mkdir(parents=True, exist_ok=True)

with tempfile.TemporaryDirectory(prefix="takt-workflow-import-") as root:
    env = {
        **os.environ,
        "DATA_DIR": root + "/data",
        "RECORDINGS_DIR": root + "/recordings",
        "CADDY_CONF_DIR": root + "/caddy",
        "PORTAL_BASE_URL": BASE,
        "MEET_BASE_URL": "http://127.0.0.1:8080",
        "PORTAL_SECRET_KEY": "synthetic-browser-only-workflow-key-1234567",
        "JWT_APP_SECRET": "synthetic-browser-only-workflow-jwt-1234567",
        "PORTAL_ROOMS_FILE": root + "/rooms.json",
        "PORTAL_CHAT_DIR": root + "/chat",
    }
    with open(OUTPUT / "server.log", "w") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "workflow_import_ui_app:app",
             "--app-dir", "tests/browser", "--host", "127.0.0.1", "--port", "8790",
             "--lifespan", "off"],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(80):
                try:
                    if httpx.get(BASE + "/login", timeout=1, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.25)
            else:
                raise AssertionError((OUTPUT / "server.log").read_text())
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                for profile, width in [("Desktop", 1440), ("Mobil", 390)]:
                    context = browser.new_context(viewport={"width": width, "height": 900},
                                                  is_mobile=width == 390, has_touch=width == 390)
                    page = context.new_page()
                    page_errors = []
                    page.on("pageerror", lambda e: page_errors.append(str(e)))
                    page.goto(BASE + "/login")
                    page.get_by_label("E-Mail", exact=True).fill("workflow-browser@example.invalid")
                    page.get_by_label("Passwort", exact=True).fill("browser-test-password")
                    page.get_by_role("button", name="Anmelden", exact=True).click()
                    assert page.goto(BASE + "/processes").status == 200
                    page.get_by_role("link", name=f"Importprüfung {profile}", exact=True).click()
                    box = page.locator("#pe-reference-errors")
                    expect(box).to_be_visible()
                    expect(box).to_contain_text("Zuständigkeit aus Import")
                    expect(page.get_by_text("Importierte Zuständigkeit:", exact=False)).to_be_visible()
                    target = page.get_by_role("combobox", name="Organisationseinheit / Gruppe", exact=True)
                    expect(target).to_have_value("")
                    opener = box.get_by_role("button", name="Schritt öffnen")
                    opener.focus()
                    opener.press("Enter")
                    expect(target).to_be_focused()

                    def save_click(button):
                        with page.expect_response(lambda r: r.request.method == "POST"
                                                  and r.url.endswith("/save")) as response:
                            button.click()
                        assert response.value.status == 200
                        return response.value.json()

                    draft_button = page.locator("#pe-save")
                    publish_button = page.locator("#pe-publish-open")
                    modal = page.locator("#pe-publish")
                    data = save_click(publish_button)
                    assert data["reference_errors"]
                    expect(box.get_by_role("button", name="Schritt öffnen")).to_be_focused()
                    expect(modal).to_be_hidden()

                    target.select_option(label="Zielorganisation")
                    data = save_click(draft_button)
                    assert not data["reference_errors"]
                    assert data["definition"]["steps"][0]["actions"][0]["imported_assignment"]
                    target_id = target.input_value()
                    assert target_id
                    expect(box).to_be_hidden()
                    # Reload the real editor, clear again, and retain the import marker.
                    page.reload()
                    expect(target).to_have_value(target_id)
                    target.select_option("")
                    data = save_click(draft_button)
                    assert data["reference_errors"]
                    expect(box).to_be_visible()
                    page.reload()
                    expect(target).to_have_value("")
                    expect(box).to_be_visible()
                    page.screenshot(path=str(OUTPUT / f"{profile}-blocked.png"), full_page=True)
                    target.select_option(target_id)
                    data = save_click(publish_button)
                    assert not data["reference_errors"]
                    expect(modal).to_be_visible()
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        modal.get_by_role("button", name="Veröffentlichen", exact=True).click()
                    expect(page.get_by_text("Version 1 veröffentlicht.", exact=False)).to_be_visible()
                    expect(page.get_by_text("Version 1 veröffentlicht am", exact=False)).to_be_visible()
                    expect(target).to_have_value(target_id)
                    expect(box).to_be_hidden()
                    assert not page_errors, page_errors
                    page.screenshot(path=str(OUTPUT / f"{profile}-resolved.png"), full_page=True)
                    context.close()
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
print("Workflow import browser smoke passed: blocked, keyboard focus, rebind, persisted marker, clear and publish.")

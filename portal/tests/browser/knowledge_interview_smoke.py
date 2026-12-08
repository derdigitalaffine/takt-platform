"""Walk through a synthetic process interview with the real portal UI."""
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

BASE = "http://127.0.0.1:8782"
with tempfile.TemporaryDirectory(prefix="takt-interview-") as root, open(Path(root) / "server.log", "w") as log:
    env = {**os.environ, "DATA_DIR": root+"/data", "RECORDINGS_DIR": root+"/recordings",
           "CADDY_CONF_DIR": root+"/caddy", "PORTAL_ROOMS_FILE": root+"/rooms.json", "PORTAL_CHAT_DIR": root+"/chat"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "knowledge_interview_app:app",
                               "--app-dir", "tests/browser", "--host", "127.0.0.1", "--port", "8782",
                               "--lifespan", "off"], env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(80):
            try:
                if httpx.get(BASE+"/login", trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.25)
        else:
            raise AssertionError(Path(log.name).read_text())
        with sync_playwright() as pw:
            executable = os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
            browser = pw.chromium.launch(**({"executable_path": executable} if executable else {}))
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto(BASE+"/login")
            page.get_by_label("E-Mail", exact=True).fill("interview@example.org")
            page.get_by_label("Passwort", exact=True).fill("test-browser-passwort")
            with page.expect_navigation(url=BASE+"/", wait_until="load"):
                page.get_by_role("button", name="Anmelden", exact=True).click()
            page.goto(BASE+"/wissen")
            page.get_by_role("link", name="Prozessinterviews", exact=True).click()
            page.get_by_label("Welchen Prozess möchtest du dokumentieren?").fill("Posteingang bearbeiten")
            page.get_by_role("button", name="Interview starten", exact=True).click()
            expect(page.get_by_role("heading", name=re.compile("Wodurch startet"))).to_be_visible()

            def answer(text):
                page.get_by_label("Deine Antwort", exact=True).fill(text)
                page.get_by_role("button", name="Antwort übernehmen", exact=True).click()

            answer("Ein Brief geht ein.")
            expect(page.get_by_role("heading", name=re.compile("Gesamtverantwortung"))).to_be_visible()
            page.get_by_role("button", name="Punkt offenlassen", exact=True).click()
            expect(page.get_by_role("heading", name=re.compile("Was passiert in diesem Schritt"))).to_be_visible()
            answer("Brief mit Eingangsstempel versehen.")
            answer("Poststelle")
            expect(page.get_by_role("heading", name=re.compile("verantwortlich"))).to_be_visible()
            answer("Leitung der Poststelle")
            answer("Keine Freigabe erforderlich")
            expect(page.get_by_role("heading", name=re.compile("übergeben"))).to_be_visible()
            page.reload()
            expect(page.get_by_role("heading", name=re.compile("übergeben"))).to_be_visible()
            page.get_by_text("Entwurf und Lücken anzeigen", exact=True).click()
            expect(page.get_by_role("heading", name="Offene Punkte", exact=True)).to_be_visible()
            expect(page.get_by_text("Leitung der Poststelle", exact=False)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_label("Offene Punkte ausdrücklich als Lücken übernehmen").check()
            page.get_by_role("button", name="Als Prozessentwurf speichern", exact=True).click()
            expect(page).to_have_url(re.compile(r"/wissen/artikel/\d+$"))
            expect(page.get_by_role("heading", name="Posteingang bearbeiten", exact=True)).to_be_visible()
            expect(page.get_by_text("Offene Punkte", exact=True)).to_be_visible()
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
print("Knowledge interview passed: entry, adaptive questions, pause, draft, mobile viewport.")

"""Walk through a synthetic process interview with the real portal UI."""
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree as ET

import httpx
from playwright.sync_api import expect, sync_playwright

BASE = "http://127.0.0.1:8782"
NS = {"bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL",
      "di": "http://www.omg.org/spec/BPMN/20100524/DI"}


def download_bpmn(page, label):
    with page.expect_download() as downloaded:
        page.get_by_role("link", name=label, exact=True).click()
    artifact = downloaded.value
    assert artifact.suggested_filename.endswith(".bpmn")
    content = Path(artifact.path()).read_bytes()
    root = ET.fromstring(content)
    process = root.find("bpmn:process", NS)
    assert process.get("name") == "Posteingang bearbeiten"
    assert process.get("isExecutable") == "false"
    assert process.find("bpmn:task/bpmn:documentation", NS).text.startswith("Tätigkeit: Brief mit Eingangsstempel")
    assert process.find(".//bpmn:lane[@name='Poststelle']", NS) is not None
    assert process.find(".//bpmn:task[@name='Weitere Schritte offen']", NS) is not None
    assert root.find(".//di:BPMNPlane/di:BPMNEdge", NS) is not None
    return content


def login(page, email):
    page.goto(BASE+"/login")
    page.get_by_label("E-Mail", exact=True).fill(email)
    page.get_by_label("Passwort", exact=True).fill("test-browser-passwort")
    with page.expect_navigation(url=BASE+"/", wait_until="load"):
        page.get_by_role("button", name="Anmelden", exact=True).click()
    page.goto(BASE+"/wissen")
    page.get_by_role("link", name="Prozessinterviews", exact=True).click()


def interview(page, title):
    page.get_by_label("Welchen Prozess möchtest du dokumentieren?").fill(title)
    page.get_by_role("button", name="Privates Interview anlegen", exact=True).click()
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
            page = browser.new_page(viewport={"width": 390, "height": 844}, accept_downloads=True)
            login(page, "interview@example.org")
            interview(page, "Posteingang bearbeiten")
            expect(page.get_by_role("heading", name=re.compile("Wodurch startet"))).to_be_visible()
            expect(page.locator('[data-interview-ai-status="ai_chat_missing"]')).to_be_visible()
            assert page.locator(".interview-question .btn-primary:visible").count() == 1
            expect(page.get_by_role("button", name="Unveröffentlichten Entwurf anlegen")).to_have_count(0)
            expect(page.get_by_text("Für dein Konto fehlt die Berechtigung KI-Chat.", exact=False)).to_be_visible()

            def answer(text):
                page.get_by_label("Deine Antwort", exact=True).fill(text)
                page.get_by_role("button", name="Antwort speichern und weiter", exact=True).click()

            answer("Ein Brief geht ein.")
            expect(page.get_by_role("heading", name=re.compile("Gesamtverantwortung"))).to_be_visible()
            page.get_by_role("button", name="Ohne Antwort weiter", exact=True).click()
            expect(page.get_by_role("heading", name=re.compile("Was passiert in diesem Schritt"))).to_be_visible()
            answer("Brief mit Eingangsstempel versehen.")
            answer("Poststelle")
            expect(page.get_by_role("heading", name=re.compile("verantwortlich"))).to_be_visible()
            answer("Leitung der Poststelle")
            answer("Keine Freigabe erforderlich")
            expect(page.get_by_role("heading", name=re.compile("übergeben"))).to_be_visible()
            page.reload()
            expect(page.get_by_role("heading", name=re.compile("übergeben"))).to_be_visible()
            page.get_by_role("link", name=re.compile("Ablauf prüfen und übernehmen")).click()
            expect(page.get_by_role("heading", name="Prozessvorschau prüfen")).to_be_visible()
            expect(page.get_by_role("button", name="Antwort speichern und weiter")).to_have_count(0)
            page.get_by_text("Wege nach einem Schritt einstellen", exact=True).click()
            page.get_by_label("Entscheidungsfrage", exact=True).fill("Ist der Brief erfasst?")
            page.get_by_label("Ausgang A: Bedingung", exact=True).fill("Erfasst")
            page.get_by_label("Ausgang A: Ziel", exact=True).select_option("end")
            page.get_by_label("Ausgang B: Bedingung", exact=True).fill("Erfassung wiederholen")
            page.get_by_label("Ausgang B: Ziel", exact=True).select_option("0")
            page.get_by_role("button", name="Zwei Wege im Diagramm speichern", exact=True).click()
            expect(page.get_by_text("Die bestätigte Entscheidung ist jetzt im BPMN-Modell enthalten.", exact=True)).to_be_visible()
            page.get_by_text("BPMN-Diagramm hier anzeigen", exact=True).click()
            preview_image = page.get_by_role("img", name=re.compile("BPMN-Diagramm"))
            expect(preview_image).to_be_visible()
            assert preview_image.evaluate("(img) => img.complete && img.naturalWidth > 0")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(page.get_by_role("heading", name="Offene Punkte", exact=True)).to_be_visible()
            expect(page.get_by_text("Leitung der Poststelle", exact=False)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            preview = download_bpmn(page, "BPMN-Datei herunterladen")
            model = ET.fromstring(preview)
            assert model.find(".//bpmn:exclusiveGateway[@name='Ist der Brief erfasst?']", NS) is not None
            assert model.find(".//bpmn:sequenceFlow[@name='Erfassung wiederholen'][@targetRef='Task_1']", NS) is not None
            page.get_by_label("Offene Punkte als Lücken in den Entwurf übernehmen").check()
            page.get_by_role("button", name="Unveröffentlichten Entwurf anlegen", exact=True).click()
            expect(page).to_have_url(re.compile(r"/wissen/artikel/\d+$"))
            expect(page.get_by_role("heading", name="Posteingang bearbeiten", exact=True)).to_be_visible()
            expect(page.get_by_text("Offene Punkte", exact=True)).to_be_visible()
            assert download_bpmn(page, "BPMN 2.0 herunterladen") == preview

            ai_page = browser.new_page(viewport={"width": 390, "height": 844})
            login(ai_page, "gemma-interview@example.org")
            interview(ai_page, "Onlineantrag annehmen")
            expect(ai_page.locator('[data-interview-ai-status="ready"]')).to_be_visible()
            expect(ai_page.get_by_role("heading", name="Wie möchtest du das Interview führen?")).to_be_visible()
            expect(ai_page.get_by_role("button", name="Ohne KI beginnen")).to_be_visible()
            expect(ai_page.get_by_label("Deine Antwort", exact=True)).to_have_count(0)
            ai_page.get_by_role("button", name=re.compile("KI-Interview starten|Interviewfrage von der KI stellen lassen")).click()
            expect(ai_page.get_by_role("heading", name="Über welchen Kanal erreicht euch der Antrag?")).to_be_visible()
            expect(ai_page.get_by_text("Das Modell wurde ohne zusätzliche Thinking-Vorgabe angefragt", exact=False)).to_be_visible()
            # Change the assigned destination between the rendered form and the click.
            with sqlite3.connect(Path(root) / "data" / "portal.db") as db:
                db.execute("UPDATE ai_providers SET name = ?, base_url = ? WHERE name = ?",
                           ("Neuer Test-Anbieter", "https://replacement.invalid/v1", "Gemma fixture"))
            ai_page.get_by_label("Deine Antwort", exact=True).fill("Das kommt darauf an.")
            with ai_page.expect_response(lambda response: response.url.endswith("/antwort")) as changed:
                ai_page.get_by_role("button", name="Antwort mit KI auswerten", exact=True).click()
            assert changed.value.status == 409
            expect(ai_page.get_by_role("alert").filter(has_text="Es wurde nichts an die KI gesendet")).to_contain_text("Neuer Test-Anbieter")
            expect(ai_page.get_by_label("Deine Antwort", exact=True)).to_have_value("Das kommt darauf an.")
            ai_page.get_by_role("button", name="KI-Auswertung erneut versuchen", exact=True).click()
            expect(ai_page.get_by_role("heading", name="Kannst du einen konkreten Eingangskanal nennen?")).to_be_visible()
            expect(ai_page.get_by_label("Deine Antwort", exact=True)).to_have_value("Das kommt darauf an.")
            expect(ai_page.get_by_role("alert").filter(has_text="Es wurde keine neue Interviewantwort gespeichert")).to_be_visible()
            assert ai_page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            ai_page.get_by_label("Deine Antwort", exact=True).fill("Der Antrag geht über das Onlineformular ein.")
            ai_page.get_by_role("button", name="KI-Auswertung erneut versuchen", exact=True).click()
            expect(ai_page.get_by_role("heading", name="Wer trägt die Verantwortung für diesen Antragseingang?")).to_be_visible()
            submit = "Antwort mit KI auswerten"
            for rejected in ("Als Beispiel: die Poststelle.",
                             "Die Poststelle, die hier nicht zuständig ist, leitet nur weiter.",
                             "Falls die Leitung fehlt, ist die Poststelle zuständig.",
                             "Früher war die Poststelle zuständig.",
                             "Ab nächster Woche prüft die Poststelle."):
                ai_page.get_by_label("Deine Antwort", exact=True).fill(rejected)
                ai_page.get_by_role("button", name=submit, exact=True).click()
                expect(ai_page.get_by_role("heading", name="Welche Stelle ist tatsächlich zuständig?")).to_be_visible()
                expect(ai_page.get_by_label("Deine Antwort", exact=True)).to_have_value(rejected)
                expect(ai_page.get_by_role("alert").filter(has_text="Es wurde keine neue Interviewantwort gespeichert")).to_be_visible()
                submit = "KI-Auswertung erneut versuchen"
            ai_page.get_by_label("Deine Antwort", exact=True).fill("Tatsächlich geht der Antrag per Post ein. Zuständig ist der Bürgerservice.")
            ai_page.get_by_role("button", name=submit, exact=True).click()
            expect(ai_page.get_by_role("heading", name="Welche Angabe trifft auf den beschriebenen Ablauf zu?")).to_be_visible()
            expect(ai_page.get_by_text("per Post", exact=True)).to_be_visible()
            ai_page.get_by_role("button", name="Erste durch neue Aussage ersetzen", exact=True).click()
            expect(ai_page.get_by_role("heading", name="Woran erkennt ihr, dass der Eingang bearbeitet ist?")).to_be_visible()
            entered = "Dieser Text bleibt nach einer Störung erhalten."
            ai_page.get_by_label("Deine Antwort", exact=True).fill(entered)
            ai_page.get_by_role("button", name="Antwort mit KI auswerten", exact=True).click()
            expect(ai_page.get_by_role("alert").filter(has_text="Das Modell hat nicht rechtzeitig geantwortet")).to_be_visible()
            expect(ai_page.get_by_label("Deine Antwort", exact=True)).to_have_value(entered)
            expect(ai_page.get_by_role("button", name="KI-Auswertung erneut versuchen", exact=True)).to_be_visible()
            ai_page.get_by_role("button", name="Diese Antwort ohne KI speichern", exact=True).click()
            expect(ai_page.get_by_role("button", name="Antwort speichern und weiter", exact=True)).to_be_visible()
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
print("Knowledge interview passed: manual and Gemma-led mobile flows, conflict resolution, draft, preview and saved BPMN.")

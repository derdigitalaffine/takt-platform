"""Create and publish a passive sign through the portal, then check the kiosk in Chromium."""
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep

import httpx
from playwright.sync_api import expect, sync_playwright


BASE = "http://127.0.0.1:8786"



def exercise_passive_rotation(browser):
    for i, design in enumerate(("modern", "vg_classic", "civic")):
        info = browser.new_page(viewport={"width": 1280, "height": 720})
        info.goto(f"{BASE}/signage/view/{120 + i}")
        expect(info.locator("body")).to_have_attribute("data-sg-design", design)
        expect(info.get_by_role("heading", level=1)).to_have_count(1)
        expect(info.get_by_role("heading", level=1)).to_contain_text("Bürgerservice")
        assert info.locator(".sd-stage").evaluate("""el =>
            parseFloat(getComputedStyle(el.querySelector('h1')).fontSize) <
            parseFloat(getComputedStyle(el.querySelector('.sd-message h2')).fontSize)"""), design
        info.close()
        for overlay in (False, True):
            sid = 101 + i * 2 + overlay
            for width, height in ((1920, 1080), (1280, 720), (540, 960), (420, 860)):
                page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
                page.clock.install()
                # Skip periodic re-authorization in this geometry test; it is
                # exercised separately at the actual public endpoint below.
                def geometry_fixture(route):
                    response = route.fetch()
                    route.fulfill(response=response, body=response.text().replace(
                        'data-sg-auto-refresh="30"', 'data-sg-auto-refresh="0"'))
                page.route(f"**/signage/view/{sid}", geometry_fixture)
                page.goto(f"{BASE}/signage/view/{sid}")
                expect(page.locator("body")).to_have_attribute("data-sg-design", design)
                expect(page.locator(".sd-passive-fit")).to_be_visible()
                title = page.get_by_role("heading", level=1)
                expect(title).to_have_count(1)
                expect(title).to_have_text("Standort Otterberg · 3. Obergeschoss · Geschossübersicht")
                assert title.evaluate("""el => {
                    const destination = document.querySelector('.sd-directory-page:not([hidden]) .sd-target-name');
                    return parseFloat(getComputedStyle(el).fontSize) <
                        parseFloat(getComputedStyle(destination).fontSize) &&
                        el.scrollWidth <= el.clientWidth;
                }"""), (design, width, height)
                expect(page.locator("input, button, select, details")).to_have_count(0)
                count = page.locator("[data-sg-target-page]").count()
                assert count > 1, (design, width, height, count)
                seen = []
                counter = page.locator("footer [data-sg-page-count]")
                expect(counter).to_be_visible()
                expect(page.locator("footer")).not_to_contain_text("Anzeige wird automatisch aktualisiert")
                counter_y = counter.bounding_box()["y"]
                first = page.locator("[data-sg-target-page]:visible .sd-target-room").first.inner_text()
                for n in range(count):
                    current = page.locator("[data-sg-target-page]:visible")
                    expect(current).to_have_count(1)
                    expect(counter).to_have_text(f"Seite {n+1} / {count}")
                    assert abs(counter.bounding_box()["y"] - counter_y) <= 1, (design, width, height, n)
                    expect(current.get_by_role("columnheader", name="Raum", exact=True)).to_have_count(1)
                    expect(current.get_by_role("columnheader", name="Ziel / Ansprechpersonen", exact=True)).to_be_visible()
                    expect(current.get_by_role("rowheader").first).to_have_text(re.compile(r"^N-0[1-8]$"))
                    seen += current.locator(".sd-target-room").all_inner_texts()
                    expect(current.locator(".sd-floor-context")).to_have_text("Standort Otterberg")
                    expect(current.locator(".sd-target-location")).to_have_count(0)
                    assert current.evaluate("""page => {
                        const entries = Array.from(page.querySelectorAll('.sd-target'));
                        const x = e => e.getBoundingClientRect().left;
                        const offsets = entries.map(e => x(e.querySelector('.sd-target-room')) - x(e));
                        return offsets.every(offset => Math.abs(offset - offsets[0]) <= 1) &&
                            entries.every(e => {
                                const arrow = e.querySelector('.sd-target-arrow');
                                return !arrow || x(arrow) > x(e.querySelector('.sd-target-room'));
                            });
                    }"""), (design, width, height, n)

                    bounds = page.locator(".sd-stage").bounding_box()
                    assert bounds and bounds["height"] <= height + 1, (design, overlay, width, height, n, bounds)
                    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                    if n == 0:
                        expect(current.get_by_text("Links", exact=True)).to_be_visible()
                    if overlay and n < 3:
                        expect(page.locator(".sd-special")).to_be_visible()
                        expect(page.locator(".sd-special .sd-target-location")).to_contain_text("4. Obergeschoss")
                    # Keep the independent 45-second safety timer from changing
                    # the fixture while checking every page's geometry.
                    if overlay:
                        page.locator(".sd-special").evaluate(
                            "(node) => node.dataset.sgSpecialUntil = new Date(Date.now() + 45000).toISOString()")
                    page.clock.fast_forward(15_000)
                assert seen == [f"N-{n:02d}" for n in range(1, 9)], seen
                expect(page.locator("[data-sg-target-page]:visible .sd-target-room").first).to_have_text(first)
                page.set_viewport_size({"width": 720, "height": 900})
                page.clock.run_for(200)
                expect(page.locator("[data-sg-target-page]:visible .sd-target-room").first).to_have_text(first)
                page.close()

def exercise():
    options = {}
    executable = os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if executable:
        options["executable_path"] = executable
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**options)
        page = browser.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE + "/login")
        page.locator('[name="email"]').fill("signage@example.org")
        page.locator('[name="password"]').fill("browser-test-password")
        page.locator('button[type="submit"]').click()
        main_menu = page.locator("#app-nav")
        operations = main_menu.get_by_role("button", name="Räume & Betrieb", exact=True)
        if operations.get_attribute("aria-expanded") != "true":
            operations.click()
        entry = main_menu.get_by_role("link", name="Anzeigen & Wegweiser", exact=True)
        expect(entry).to_have_attribute("href", "/signage/screens")
        entry.click()
        expect(page).to_have_url(BASE + "/signage/screens")
        navigation = page.get_by_role("navigation", name="Digital-Signage-Bereiche")
        expect(navigation.get_by_role("link")).to_have_text(["Anzeigen", "Standorte", "Sonderanzeigen", "Geräte"])
        expect(navigation.get_by_role("link", name="Anzeigen", exact=True)).to_have_attribute("aria-current", "page")
        with page.expect_popup() as popup:
            page.get_by_role("link", name="Vorschau: Deaktivierte Testanzeige (neuer Tab)").click()
        preview = popup.value
        expect(preview.get_by_role("heading", name="Deaktivierte Testanzeige")).to_be_visible()
        expect(preview.get_by_role("navigation", name="Digital-Signage-Bereiche")).to_have_count(0)
        preview.close()
        assert page.request.get(BASE + "/signage/view/107").status == 404

        # On phones the same four destinations wrap, without a scroll strip.
        # Old deep links remain focusable and mark both navigation levels.
        page.set_viewport_size({"width": 390, "height": 844})
        navigation.get_by_role("link", name="Standorte").click()
        expect(page).to_have_url(re.compile(r"/signage/buildings(?:\?.*)?$"))
        expect(navigation.get_by_role("link", name="Standorte")).to_have_attribute("aria-current", "page")
        locations = page.get_by_role("navigation", name="Standortansichten")
        expect(locations.get_by_role("link")).to_have_text(["Gebäude & Räume", "Raumzuordnung", "Wegenetz"])
        assert navigation.evaluate("(nav) => nav.scrollWidth <= nav.clientWidth")
        assert locations.evaluate("(nav) => nav.scrollWidth <= nav.clientWidth")
        locations.get_by_role("link", name="Wegenetz").click()
        expect(locations.get_by_role("link", name="Wegenetz")).to_have_attribute("aria-current", "page")
        expect(navigation.get_by_role("link", name="Standorte")).to_have_attribute("aria-current", "location")
        locations.get_by_role("link", name="Raumzuordnung").click()
        expect(locations.get_by_role("link", name="Raumzuordnung")).to_have_attribute("aria-current", "page")
        page.set_viewport_size({"width": 1280, "height": 720})
        # Shared person picker: multiple selection, surname sort, org hierarchy.
        page.goto(BASE + "/signage/rooms")
        expect(page.get_by_role("heading", name="Alle Räume & Personen")).to_be_visible()
        picker = page.locator(".sg-room-add .pp-person-control")
        expect(picker).to_be_visible()
        # Exactly one accessible search/picker. The organizational browser
        # belongs to its Tom Select dropdown, not a separate select widget.
        expect(page.locator(".sg-room-add .pp-org-filter select")).to_have_count(0)
        picker.locator("input").click()
        toolbar = page.locator(".sg-room-add .pp-integrated-toolbar")
        expect(toolbar).to_be_visible()
        panel = toolbar.locator(".pp-org-panel")
        picker.locator("input").press("Alt+ArrowDown")
        expect(panel).to_be_visible()
        expect(toolbar.locator(".pp-org-toggle")).to_be_focused()
        toolbar.locator(".pp-org-toggle").press("Escape")
        expect(panel).to_be_hidden()
        toolbar.locator(".pp-org-toggle").click()
        expect(panel).to_be_visible()
        panel.locator(".pp-org-expand").first.click()
        panel.locator(".pp-org-choice").filter(has_text="Service").click()
        expect(toolbar.locator(".pp-org-toggle")).to_contain_text("Service")
        # A blank search must still respect the organization filter.
        picker.locator("input").fill("")
        expect(page.locator(".sg-room-add .ts-dropdown .option").filter(
            has_text="Tina Bereich")).to_have_count(0)
        picker.locator("input").fill("Lars")
        page.locator(".sg-room-add .ts-dropdown .option").filter(
            has_text="Lars Berg").click()
        expect(page.locator(".sg-room-add .pp-picker-count")).to_contain_text("1 Personen ausgewählt")
        # Change the organization WITHOUT dropping the selected Service worker.
        picker.locator("input").fill("")
        picker.locator("input").click()
        toolbar.locator(".pp-org-toggle").click()
        panel.locator(".pp-org-choice").filter(has_text="Finanzen").click()
        picker.locator("input").fill("")
        expect(page.locator(".sg-room-add .ts-dropdown .option").filter(
            has_text="Lars Berg")).to_have_count(0)
        picker.locator("input").fill("Tina")
        page.locator(".sg-room-add .ts-dropdown .option").filter(
            has_text="Tina Bereich").click()
        expect(page.locator(".sg-room-add .pp-picker-count")).to_contain_text("2 Personen ausgewählt")
        selected = page.locator(".sg-room-add select[name=user_ids]").evaluate(
            "(select) => [...select.selectedOptions].map(option => option.textContent)")
        assert any("Lars Berg" in label for label in selected), selected
        assert any("Tina Bereich" in label for label in selected), selected
        page.get_by_role("button", name="Personen zuordnen").click()
        expect(page.locator(".sg-occupant").get_by_text("Lars Berg")).to_be_visible()
        expect(page.locator(".sg-occupant").get_by_text("Tina Bereich")).to_be_visible()

        # The existing explicit directory consent stays in effect. Newly
        # assigned names do not appear until this destination is released.
        directory = browser.new_page()
        directory.goto(f"{BASE}/signage/view/108")
        expect(directory.get_by_text("Anja Zander", exact=True)).to_be_visible()
        expect(directory.get_by_text("Lars Berg", exact=True)).to_have_count(0)
        expect(directory.get_by_text("Tina Bereich", exact=True)).to_have_count(0)

        # Building publication lives in the dedicated hierarchy browser.
        page.goto(BASE + "/signage/buildings")
        page.locator(".sg-tree-room").filter(has_text="Bürgerbüro").click()
        page.get_by_label("Raum für öffentliche Anzeigen freigeben").check()
        page.get_by_role("button", name="Freigabe speichern").click()

        page.goto(BASE + "/signage/screens")
        wizard = page.locator('form[action="/signage/new"]')
        wizard.get_by_label("Name").fill("Wegweiser am Eingang")
        wizard.get_by_label("Vorlage").select_option("sign_corridor")
        wizard.locator("[name=building_id]").select_option(label="Rathaus")
        wizard.locator("[name=floor_id]").select_option(label="Erdgeschoss")
        wizard.locator("[name=node_id]").select_option(label="Eingang · Erdgeschoss")
        wizard.locator("[name=facing]").select_option("north")
        wizard.get_by_role("button", name="Anzeige gestalten").click()
        expect(page.get_by_role("heading", name="Anzeigebereich und Pfeile")).to_be_visible()
        page.get_by_label("Zugriffsart").select_option("public")
        page.get_by_role("button", name="Speichern", exact=True).click()
        screen_id = re.search(r"/signage/(\d+)/edit", page.url)[1]
        expect(navigation.get_by_role("link", name="Anzeigen", exact=True)).to_have_attribute("aria-current", "location")
        page.goto(f"{BASE}/signage/{screen_id}/delete")
        expect(navigation.get_by_role("link", name="Anzeigen", exact=True)).to_have_attribute("aria-current", "location")
        page.get_by_role("link", name="Abbrechen").click()
        assert not errors, errors

        # The room and the passive screen are now both public. Browser-created
        # assignments default to appearing; no admin-faked privacy change.
        visible = browser.new_page()
        visible.goto(f"{BASE}/signage/view/{screen_id}")
        expect(visible.get_by_text("Lars Berg", exact=True)).to_be_visible()
        expect(visible.get_by_text("Tina Bereich", exact=True)).to_be_visible()
        visible.close()

        employee = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
        employee.goto(BASE + "/login")
        employee.locator('[name="email"]').fill("lars-sg@example.org")
        employee.locator('[name="password"]').fill("browser-test-password")
        employee.locator('button[type="submit"]').click()
        employee.goto(BASE + "/profile")
        employee.get_by_role("button", name="Namen überall ausblenden").tap()
        expect(employee.get_by_role("button", name="Namensanzeige wieder zulassen")).to_be_visible()
        employee.close()

        directory.reload()
        expect(directory.get_by_text("Anja Zander", exact=True)).to_be_visible()
        expect(directory.get_by_text("Lars Berg", exact=True)).to_have_count(0)
        expect(directory.get_by_text("Tina Bereich", exact=True)).to_be_visible()
        directory.close()

        for width, height in ((1280, 720), (540, 960)):
            kiosk = browser.new_page(viewport={"width": width, "height": height})
            kiosk.goto(f"{BASE}/signage/view/{screen_id}")
            expect(kiosk.get_by_text("Bürgerbüro", exact=True)).to_be_visible()
            expect(kiosk.get_by_text("Rechts", exact=True)).to_be_visible()
            expect(kiosk.get_by_text("Anja Zander", exact=True)).to_be_visible()
            expect(kiosk.get_by_text("Lars Berg", exact=True)).to_have_count(0)
            expect(kiosk.get_by_text("Tina Bereich", exact=True)).to_be_visible()
            expect(kiosk.get_by_role("columnheader", name="Raum", exact=True)).to_have_count(1)
            expect(kiosk.get_by_role("rowheader", name="01", exact=True)).to_be_visible()
            expect(kiosk.locator("[data-sg-target-page]:visible")).to_have_count(1)
            expect(kiosk.locator("footer.sd-rotation-footer")).to_be_hidden()
            expect(kiosk.locator(".sd-target-people li")).to_have_count(2)
            expect(kiosk.locator("button, input, select, details")).to_have_count(0)
            assert kiosk.evaluate("document.documentElement.scrollWidth === innerWidth")
            assert kiosk.evaluate("document.documentElement.scrollHeight <= innerHeight")
            # A disconnected kiosk must immediately mask stale room and
            # special-event details; no input elements appear on the screen.
            kiosk.evaluate("window.dispatchEvent(new Event('offline'))")
            expect(kiosk.locator("[data-sg-stale]")).to_be_visible()
            expect(kiosk.get_by_text("Informationen momentan nicht verfügbar")).to_be_visible()
            kiosk.close()

        page.goto(f"{BASE}/signage/{screen_id}/preview")
        expect(page.locator("footer.sd-rotation-footer")).to_contain_text("Vorschau")
        expect(page.locator("footer [data-sg-page-count]")).to_be_hidden()

        # Central building action is configured once and picked up by the
        # existing passive corridor without editing its individual settings.
        page.goto(BASE + "/signage/campaigns")
        campaign = page.locator("#sg-central-form")
        campaign.locator("[name=preset]").select_option("postal")
        campaign.locator("[name=building_id]").select_option(label="Rathaus")
        building_id = campaign.locator("[name=building_id]").input_value()
        expect(campaign.locator("[name=room_id]")).not_to_have_value("")
        campaign.locator("[name=title]").fill("Briefwahlstelle heute")
        local_now = datetime.now(ZoneInfo("Europe/Berlin"))
        # Portal's accessible German date widget wraps the canonical native
        # datetime-local input. Exercise its *visible* text proxy.
        campaign.locator("[name=starts_at]").locator("xpath=..").locator(
            "input[type=text]").fill(
            (local_now - timedelta(minutes=5)).strftime("%d.%m.%Y, %H:%M"))
        campaign.locator("[name=ends_at]").locator("xpath=..").locator(
            "input[type=text]").fill(
            (local_now + timedelta(minutes=45)).strftime("%d.%m.%Y, %H:%M"))
        campaign.locator("[name=published]").check()
        campaign.get_by_role("button", name="Sonderanzeige anlegen").click()
        expect(page.get_by_text("Briefwahlstelle heute", exact=True)).to_be_visible()

        display = browser.new_page(viewport={"width": 1280, "height": 720})
        display.goto(f"{BASE}/signage/view/{screen_id}")
        expect(display.locator(".sd-special").get_by_text("Briefwahlstelle heute")).to_be_visible()
        expect(display.locator("input, button, select, details")).to_have_count(0)
        assert not errors, errors
        display.close()

        simulation_at = local_now.strftime("%Y-%m-%dT%H:%M")
        page.goto(f"{BASE}/signage/campaigns/simulate?building_id={building_id}&at={simulation_at}")
        expect(page.get_by_text("Briefwahlstelle heute")).to_be_visible()

        # Pair a real API player and verify the operations dashboard.
        page.goto(f"{BASE}/signage/{screen_id}/edit")
        registration = page.locator(f'form[action="/signage/{screen_id}/device"]')
        registration.locator('[name=name]').fill("Empfangsmonitor Probelauf")
        registration.get_by_role("button", name="Geräteschlüssel erstellen").click()
        secret_text = page.locator("#sg-secret").inner_text()
        found = re.search(r"Gerät-ID: (\d+)\s+Bearer: ([\w-]+)", secret_text)
        assert found, "One-time pairing secret must be visible"
        device_id, device_token = found.group(1), found.group(2)
        pulse = httpx.post(
            f"{BASE}/signage/api/device/{device_id}/heartbeat",
            headers={"Authorization": f"Bearer {device_token}"},
            json={"platform": "browser", "client_version": "1.0.0",
                  "screen_width": 1280, "screen_height": 720,
                  "diagnostic_code": "ok"}, trust_env=False)
        assert pulse.status_code == 200, pulse.text
        page.goto(BASE + "/signage/fleet")
        expect(page.get_by_role("heading", name="Geräte & Betriebszustand")).to_be_visible()
        device = page.locator(f'[data-device-id="{device_id}"]')
        expect(device.get_by_text("Empfangsmonitor Probelauf")).to_be_visible()
        expect(device.locator("[data-fleet-health]")).to_contain_text("Online")
        assert device_token not in page.content()
        # A stable projection must not reload the kiosk and interrupt a search.
        search_page = browser.new_page()
        state = {"name": "Müller Bürgerbüro", "requests": 0}
        def serve_projection(route):
            state["requests"] += 1
            route.fulfill(status=200, headers={"X-TAKT-Signage": "display", "Content-Type": "text/html; charset=utf-8"},
                body='<html lang="de"><head><title>Test</title></head>'
                     '<body data-sg-auto-refresh="60"><main class="sd-stage"><section>'
                     '<label>Suche<input type="search" data-sg-search></label>'
                     f'<article data-sg-entry>{state["name"]}</article>'
                     '<article data-sg-entry>Finanzen</article></section></main>'
                     '<section data-sg-stale hidden>Offline</section>'
                     '<script src="/static/signage-display.js" defer></script></body></html>')
        search_page.route("**/signage-client-test", serve_projection)
        search_page.goto(BASE + "/signage-client-test")
        field = search_page.locator("[data-sg-search]")
        field.fill("buergerbuero mueller")
        expect(search_page.locator("[data-sg-entry]").first).to_be_visible()
        expect(search_page.locator("[data-sg-entry]").last).to_be_hidden()
        with search_page.expect_response("**/signage-client-test"):
            search_page.evaluate("window.dispatchEvent(new Event('online'))")
        # Allow the fetch body and DOM comparison to complete.
        search_page.wait_for_timeout(300)
        assert state["requests"] == 2, state
        expect(field).to_have_value("buergerbuero mueller")
        field.press("Escape")
        expect(field).to_have_value("")
        state["name"] = "Neues Bürgerbüro"
        search_page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(search_page.get_by_text("Neues Bürgerbüro", exact=True)).to_be_visible()
        search_page.close()
        exercise_passive_rotation(browser)
        floor_display = browser.new_page(viewport={"width": 540, "height": 960})
        floor_display.goto(BASE + "/signage/view/130")
        expect(floor_display.locator(".sd-passive-fit")).to_be_visible()
        expect(floor_display.locator(".sd-directory-page:visible .sd-scope-line")).to_have_text(
            "3. Obergeschoss · Standort Otterberg")
        expect(floor_display.locator(".sd-target-location")).to_have_count(0)
        floor_display.close()
        # Re-authorizing an unchanged special extends its safety deadline
        # without restarting the slideshow and starving later pages.
        rotation = browser.new_page(viewport={"width": 540, "height": 960})
        rotation.clock.install()
        rotation.goto(BASE + "/signage/view/102")
        rotation.clock.fast_forward(15_000)
        indicator = rotation.locator("[data-sg-page-count]")
        expect(indicator).to_contain_text("Seite 2 /")
        prior_expiry = rotation.locator(".sd-special").get_attribute("data-sg-special-until")
        with rotation.expect_response("**/signage/view/102"):
            rotation.evaluate("window.dispatchEvent(new Event('online'))")
        expect(rotation.locator(".sd-special")).not_to_have_attribute("data-sg-special-until", prior_expiry)
        expect(indicator).to_contain_text("Seite 2 /")
        rotation.clock.fast_forward(15_000)
        pages_total = rotation.locator("[data-sg-target-page]").count()
        expect(indicator).to_have_text(f"Seite {2 % pages_total + 1} / {pages_total}")
        rotation.close()
        browser.close()


with TemporaryDirectory(prefix="takt-signage-browser-") as temp:
    root = Path(temp)
    env = {
        **os.environ, "DATA_DIR": str(root / "data"), "RECORDINGS_DIR": str(root / "recordings"),
        "CADDY_CONF_DIR": str(root / "caddy"), "PORTAL_BASE_URL": BASE,
        "PORTAL_SECRET_KEY": "signage-browser-only-key-over-32-characters",
        "JWT_APP_SECRET": "signage-browser-jwt-over-32-characters",
    }
    with (root / "server.log").open("w") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "signage_ui_app:app", "--app-dir", "tests/browser",
             "--host", "127.0.0.1", "--port", "8786", "--lifespan", "off"],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(80):
                try:
                    if httpx.get(BASE + "/login", trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                sleep(0.25)
            else:
                raise AssertionError("Signage browser server did not start")
            exercise()
        except Exception:
            print("\n".join((root / "server.log").read_text().splitlines()[-35:]))
            raise
        finally:
            server.terminate()
            server.wait(timeout=10)
print("Signage browser smoke passed.")

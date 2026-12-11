"""Check the native attachment link against real browser layout and test-only data."""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    with TemporaryDirectory(prefix="law-reader-smoke-") as root:
        os.environ.update({
            "PORTAL_SECRET_KEY": "source-reader-test-secret-not-for-production",
            "JWT_APP_SECRET": "fixture-jwt-do-not-deploy",
            "DATA_DIR": str(Path(root) / "data"),
            "RECORDINGS_DIR": str(Path(root) / "recordings"),
            "CADDY_CONF_DIR": str(Path(root) / "caddy"),
            "PORTAL_BASE_URL": "https://portal.example.org",
        })
        from fastapi.testclient import TestClient
        from app import main as portal, laws
        from app.db import LawAttachment, LawText, SessionLocal, init_db, set_setting

        init_db()
        with SessionLocal() as db:
            set_setting(db, "module_laws", "1")
            set_setting(db, "laws_embed", "1")
            body = "# Musterordnung einer fiktiven Gemeinde\n\n## § 1 Entgelt\n\n" + (
                "Im Testtext steht die Dateiliste bewusst nicht direkt unter dem Lesekopf.\n\n" * 14
            )
            law = LawText(slug="quellen-test", title="Musterordnung einer fiktiven Gemeinde", body_md=body, published=True)
            db.add(law)
            db.flush()
            laws.store(db, law)
            db.add(LawAttachment(law_id=law.id, name="Mustertarif.pdf", file="fiktiv.pdf"))
            db.commit()
        client = TestClient(portal.app, base_url="https://portal.example.org", follow_redirects=False)

        def intercept(route):
            if not route.request.url.startswith("https://portal.example.org/"):
                route.abort()
                return
            response = client.get(route.request.url)
            route.fulfill(status=response.status_code, content_type=response.headers.get("content-type", "text/plain"),
                          body=response.content)

        output = Path("browser-artifacts")
        output.mkdir(exist_ok=True)
        with sync_playwright() as pw:
            chromium = os.getenv("TAKT_TEST_CHROMIUM")
            browser = pw.chromium.launch(**({"executable_path": chromium} if chromium else {}))
            for width, touch, prefix in ((390, True, "recht"), (320, False, "recht"), (390, True, "recht-embed")):
                context = browser.new_context(viewport={"width": width, "height": 820}, device_scale_factor=1,
                                              java_script_enabled=False, has_touch=touch, is_mobile=touch)
                context.route("**/*", intercept)
                page = context.new_page()
                page.goto(f"https://portal.example.org/{prefix}/quellen-test")
                page.evaluate("document.documentElement.style.fontSize = '200%'")
                link = page.get_by_role("link", name="Zu den hinterlegten Anlagen")
                link.scroll_into_view_if_needed()
                page.screenshot(path=str(output / f"legal-source-{prefix}-{width}.png"))
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), (
                    f"Leseseite läuft bei {width}px und 200% Textgröße über: /{prefix}"
                )
                if touch:
                    link.tap()
                else:
                    link.focus()
                    page.keyboard.press("Enter")
                assert page.url.endswith("#anlagen")
                expect(page.locator("#anlagen")).to_be_focused()
                if not touch:
                    page.emulate_media(media="print")
                    expect(link).to_be_hidden()
                    expect(page.get_by_text("Amtliche Fundstelle nicht hinterlegt.", exact=False)).to_be_visible()
                context.close()


if __name__ == "__main__":
    main()

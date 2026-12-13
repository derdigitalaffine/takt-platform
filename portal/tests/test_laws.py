"""Rechtstexte: Fassungen, Vergleich, geplante Fassung, außer Kraft, Querverweise, Kurzschreibweise in Formularen,
Rechtsgrundlagen an Anträgen, Suche, Word/PDF-Import, Anlagen, Ex-/Import, Gliederungshinweise."""

import io
import json
import re
import zipfile
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app import laws as lx
from app.db import Form, LawLevel, LawText, LawVersion, SessionLocal

from conftest import client, csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")
HS = """# Hauptsatzung der Ortsgemeinde Musterdorf

## Erster Abschnitt – Allgemeines

### § 1 Name

(1) Die Ortsgemeinde führt den Namen Musterdorf.
(2) Es gilt § 2 GemO entsprechend; Näheres regelt § 2 Abs. 1. Siehe auch § 4 BauGB und § 2 der Friedhofssatzung.

### § 2 Bekanntmachungen

Öffentliche Bekanntmachungen erfolgen im Amtsblatt.
"""
GEMO = """# Gemeindeordnung

### § 1 Wesen der Gemeinde

Die Gemeinde ist Grundlage des demokratischen Staates.

### § 2 Aufgaben

Die Gemeinden erfüllen ihre Aufgaben.
"""


@pytest.fixture(autouse=True)
def module_on():
    settings(module_laws="1", module_forms="1", module_applications="1")
    lx.invalidate_refs()
    yield


def make_law(slug: str, md: str, short: str = "", **kw) -> int:
    with SessionLocal() as db:
        law = db.scalar(select(LawText).where(LawText.slug == slug))
        if law is not None:
            db.delete(law)
            db.commit()
        law = LawText(slug=slug, title=lx.parse(md).title or slug, short_title=short, body_md=md, published=True, **kw)
        db.add(law)
        db.flush()
        lx.store(db, law)
        db.commit()
        lx.invalidate_refs()
        return law.id


def editor():
    return login(*ADMIN)


def save(c, law_id: int, md: str, **fields):
    page = c.get(f"/laws/{law_id}/edit")
    with SessionLocal() as db:
        law = db.get(LawText, law_id)
        data = {"csrf": csrf_of(page.text), "title": law.title, "short_title": law.short_title, "slug": law.slug,
                "doc_type": law.doc_type, "valid_from": law.valid_from, "valid_until": law.valid_until,
                "published": "1", "body_md": md, **fields}
    return c.post(f"/laws/{law_id}/edit", data=data)


def test_new_version_public_compare_and_date():
    lid = make_law("hauptsatzung-fassung", HS, "HSF", valid_from="2020-01-01")
    c = editor()
    new = HS.replace("im Amtsblatt", "im Amtsblatt und im Internet").replace("### § 2 Bekanntmachungen", "### § 2 Bekanntmachungen\n") \
        + "\n### § 3 Inkrafttreten\n\nDiese Satzung tritt in Kraft.\n"
    r = save(c, lid, new, valid_from="2026-01-01", new_version="1", version_note="1. Änderung")
    assert r.status_code == 303
    with SessionLocal() as db:
        v = db.scalar(select(LawVersion).where(LawVersion.law_id == lid, LawVersion.public.is_(True)))
        assert v.valid_from == "2020-01-01" and v.valid_until == "2026-01-01"
        vid = v.id
    pub = client()
    old = pub.get(f"/recht/hauptsatzung-fassung/fassung/{vid}")
    assert old.status_code == 200 and "Frühere Fassung" in old.text and "und im Internet" not in old.text
    current = pub.get("/recht/hauptsatzung-fassung")
    for page in (current, old):
        panel = re.search(r'<details[^>]+id="fassungen".*?</details>', page.text, re.S).group()
        assert "Fassungen öffnen oder vergleichen" in panel
        assert f'href="/recht/hauptsatzung-fassung/fassung/{vid}"' in panel
        assert 'href="/recht/hauptsatzung-fassung/vergleich"' in panel
        assert "Geltungsbeginn: 01.01.2020" in panel and "Geltungsende ab 01.01.2026" in panel
        assert "data-bs-toggle" not in panel
    assert f'href="/recht/hauptsatzung-fassung/fassung/{vid}" aria-current="true"' in old.text
    assert 'href="/recht/hauptsatzung-fassung" aria-current="true"' in current.text
    r = pub.get("/recht/hauptsatzung-fassung?am=2023-05-01")
    assert r.status_code == 303 and r.headers["location"].endswith(f"/fassung/{vid}")
    assert pub.get("/recht/hauptsatzung-fassung?am=2026-02-01").status_code == 200
    cmp = pub.get(f"/recht/hauptsatzung-fassung/vergleich?a={vid}")
    assert cmp.status_code == 200
    assert re.search(r"<ins>[^<]*Internet[^<]*</ins>", cmp.text) and "§ 3 Inkrafttreten" in cmp.text
    assert ">geändert<" in cmp.text and ">neu<" in cmp.text
    # Korrektur ohne „neue Fassung“: nur interne Sicherung, nicht öffentlich
    save(c, lid, new + "\n", valid_from="2026-01-01")
    with SessionLocal() as db:
        hidden = db.scalars(select(LawVersion).where(LawVersion.law_id == lid, LawVersion.public.is_(False))).all()
        assert hidden
        panel = re.search(r'<details[^>]+id="fassungen".*?</details>', pub.get("/recht/hauptsatzung-fassung").text, re.S).group()
        for entry in hidden:
            assert f'/fassung/{entry.id}"' not in panel
            assert pub.get(f"/recht/hauptsatzung-fassung/fassung/{entry.id}").status_code == 404


def test_planned_version_applied_on_date():
    lid = make_law("satzung-geplant", HS, "SG", valid_from="2021-01-01")
    c = editor()
    page = c.get(f"/laws/{lid}/plan")
    future = (date.today() + timedelta(days=30)).isoformat()
    r = c.post(f"/laws/{lid}/plan", data={"csrf": csrf_of(page.text), "valid_from": future, "version_note": "2. Änderung",
                                          "body_md": HS.replace("Musterdorf", "Neudorf")})
    assert r.status_code == 303
    assert lx.apply_planned() == 0
    with SessionLocal() as db:
        db.get(LawText, lid).planned_valid_from = date.today().isoformat()
        db.commit()
    assert lx.apply_planned() == 1
    with SessionLocal() as db:
        law = db.get(LawText, lid)
        assert "Neudorf" in law.body_md and law.planned_md == "" and law.valid_from == date.today().isoformat()
        assert law.version_note == "2. Änderung"
        v = db.scalar(select(LawVersion).where(LawVersion.law_id == lid, LawVersion.public.is_(True)))
        assert "Musterdorf" in v.body_md and v.valid_until == date.today().isoformat()


def test_expired_archived_and_search_filter():
    make_law("alte-satzung", "# Alte Gebührensatzung\n\n### § 1 Gebühr\n\nDie Gebühr beträgt zehn Taler.\n", "AGS",
             valid_until="2020-01-01")
    pub = client()
    index = pub.get("/recht")
    assert "Außer Kraft getretene Texte" in index.text
    assert "0 Fundstellen" in pub.get("/recht/suche?q=Taler").text      # außer Kraft: nur mit „auch außer Kraft“
    assert "Alte Gebührensatzung" in pub.get("/recht/suche?q=Taler&alle=1").text
    page = pub.get("/recht/alte-satzung")
    assert "außer Kraft" in page.text


def test_cross_references():
    make_law("gemeindeordnung", GEMO, "GemO")
    refs = HS.replace("Es gilt § 2 GemO entsprechend; Näheres regelt § 2 Abs. 1.",
                      "Es gilt [[GemO § 2]] entsprechend; Näheres regelt [[§ 2 Abs. 1]].")
    make_law("hauptsatzung-verweise", refs, "HSV")
    page = client().get("/recht/hauptsatzung-verweise").text
    assert '<a class="law-ref" href="/recht/gemeindeordnung/p2" data-preview="/recht/gemeindeordnung/p2">GemO § 2</a>' in page
    assert '<a class="law-ref" href="/recht/hauptsatzung-verweise/p2" data-preview="/recht/hauptsatzung-verweise/p2">§ 2 Abs. 1</a>' in page
    assert "Siehe auch § 4 BauGB und § 2 der Friedhofssatzung." in page   # Fließtext bleibt unverlinkt
    plain = client().get("/recht/gemeindeordnung").text                    # ohne [[…]] keine Links
    assert "law-ref" not in plain.split('<article', 1)[1].split('</article>', 1)[0]
    preview = client().get("/recht/gemeindeordnung/p2?format=json").json()
    assert preview["label"].startswith("§ 2") and "Aufgaben" in preview["html"]


def test_shortcode_in_form_and_legal_basis():
    make_law("gemeindeordnung", GEMO, "GemO")
    c = editor()
    page = c.get("/forms")
    r = c.post("/forms", data={"csrf": csrf_of(page.text), "title": "Hund anmelden", "kind": "application"})
    fid = int(r.headers["location"].rsplit("/", 1)[1])
    with SessionLocal() as db:
        form = db.get(Form, fid)
        form.description = "Grundlage ist [[GemO § 2]], siehe auch [[Unbekannt § 9]]."
        db.commit()
        gid = db.scalar(select(LawText.id).where(LawText.slug == "gemeindeordnung"))
    page = c.get(f"/forms/{fid}/application")
    assert "Rechtsgrundlage" in page.text
    r = c.post(f"/forms/{fid}/application", data={"csrf": csrf_of(page.text), "is_application": "1", "app_catalog": "1",
                                                  "legal_law": [str(gid), ""], "legal_para": ["§ 2", ""]})
    assert r.status_code == 303
    with SessionLocal() as db:
        form = db.get(Form, fid)
        assert json.loads(form.legal_json) == [{"law_id": gid, "anchor": "p2", "para": "§ 2"}]
        token = form.public_token
        # New forms are closed drafts until explicitly published.
        form.active = True
        db.commit()
    fill = client().get(f"/f/{token}").text
    assert 'href="/recht/gemeindeordnung/p2"' in fill and "Rechtsgrundlage" in fill
    assert "[[" not in fill and "Unbekannt § 9" in fill
    assert "§ 2 GemO" in client().get("/antraege").text
    law_page = client().get("/recht/gemeindeordnung").text
    assert "Zugehörige Online-Anträge" in law_page and "Hund anmelden" in law_page


def test_search_typo_and_suggestions():
    make_law("hundesteuersatzung", "# Hundesteuersatzung\n\n### § 4 Steuermaßstab\n\nDie Hundesteuer beträgt 60 Euro.\n", "HStS")
    pub = client()
    r = pub.get("/recht/suche?q=Hundsteuer")
    assert "gezeigt werden Treffer" in r.text and "Hundesteuersatzung" in r.text
    items = pub.get("/recht/suche.json?q=§ 4 HStS").json()
    assert items and items[0]["url"] == "/recht/hundesteuersatzung/p4"
    assert pub.get("/recht/suche.json?q=Hundest").json()[0]["url"] == "/recht/hundesteuersatzung"


def _docx() -> bytes:
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def p(text, style=""):
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{ppr}<w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p>"
    body = (p("Friedhofssatzung", "Title") + p("Erster Abschnitt", "Heading2") + p("§ 1 Geltungsbereich", "Heading3")
            + p("(1) Diese Satzung gilt für den Friedhof.") + p("§ 2 Ruhezeit", "Heading3") + p("Die Ruhezeit beträgt 20 Jahre."))
    styles = (f'<w:styles {W}><w:style w:styleId="Title"><w:name w:val="Title"/></w:style>'
              '<w:style w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
              '<w:style w:styleId="Heading3"><w:name w:val="heading 3"/></w:style></w:styles>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
        z.writestr("word/styles.xml", styles)
        z.writestr("[Content_Types].xml", "<Types/>")
    return buf.getvalue()


def _pdf() -> bytes:
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    cv = canvas.Canvas(buf)
    y = 800
    for line in ("Benutzungsordnung Bürgerhaus", "", "§ 1 Zweck", "Das Bürgerhaus dient der Gemeinschaft.", "",
                 "§ 2 Benutzung", "(1) Die Benutzung ist zu beantragen.", "1"):
        cv.drawString(50, y, line)
        y -= 18
    cv.save()
    return buf.getvalue()


def test_docx_and_pdf_import():
    md = lx.parse(__import__("app.law_io", fromlist=["x"]).docx_to_markdown(_docx()))
    assert md.title == "Friedhofssatzung" and md.norms == 2
    c = editor()
    page = c.get("/laws/upload")
    r = c.post("/laws/upload", data={"csrf": csrf_of(page.text), "published": "1", "doc_type": "satzung"},
               files=[("files", ("friedhof.docx", _docx())), ("files", ("buergerhaus.pdf", _pdf()))])
    assert r.status_code == 303
    with SessionLocal() as db:
        fried = db.scalar(select(LawText).where(LawText.title == "Friedhofssatzung"))
        haus = db.scalar(select(LawText).where(LawText.title.like("Benutzungsordnung%")))
        assert fried is not None and sum(1 for s in fried.sections if s.kind == "norm") == 2
        assert haus is not None and sum(1 for s in haus.sections if s.kind == "norm") == 2
        assert "\n1\n" not in haus.body_md                       # Seitenzahl entfernt


def test_attachments_export_import_and_preview_warnings():
    lid = make_law("satzung-anlagen", HS, "SAN")
    with SessionLocal() as db:
        lvl = db.scalar(select(LawLevel).where(LawLevel.name == "Testgemeinde")) or LawLevel(name="Testgemeinde", kind="og")
        db.add(lvl)
        db.flush()
        db.get(LawText, lid).level_id = lvl.id
        db.commit()
    c = editor()
    page = c.get(f"/laws/{lid}/edit")
    assert "Anlagen (PDF)" in page.text and "Neue Fassung vorbereiten" in page.text
    token = csrf_of(page.text)
    c.post(f"/laws/{lid}/attachments", data={"csrf": token}, files={"files": ("plan.pdf", _pdf(), "application/pdf")})
    with SessionLocal() as db:
        att = db.get(LawText, lid).attachments[0]
    r = client().get(f"/recht/satzung-anlagen/anlage/{att.id}")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    exported = c.get("/laws/export")
    data = json.loads(exported.content)
    item = next(x for x in data["laws"] if x["slug"] == "satzung-anlagen")
    assert item["level_path"][-1]["name"] == "Testgemeinde" and item["attachments"]
    # Import: vorhandenen Text aktualisieren (frühere Fassung bleibt), neuen Text samt Ebene anlegen
    item["body_md"] = HS.replace("Musterdorf", "Importdorf")
    item["valid_from"] = "2027-01-01"
    data["laws"] = [item, {**item, "slug": "ganz-neu", "title": "Ganz neue Satzung",
                           "level_path": [{"name": "Neue Ebene", "kind": "vg"}]}]
    r = c.post("/laws/import", data={"csrf": token, "update": "1"}, files={"file": ("x.json", json.dumps(data).encode())})
    assert r.status_code == 303
    with SessionLocal() as db:
        law = db.get(LawText, lid)
        assert "Importdorf" in law.body_md and any(v.public for v in law.versions)
        new = db.scalar(select(LawText).where(LawText.slug == "ganz-neu"))
        assert new.level.name == "Neue Ebene" and new.attachments
    # Gliederungshinweise in der Vorschau
    r = c.post("/laws/preview", data={"csrf": token, "html": "1",
                                      "body_md": "# T\n\n### § 1 A\n\nText\n\n### § 3 B\n\n### § 3 C\n\nx\n"})
    warnings = r.json()["warnings"]
    assert any("Nach 1 folgt § 3" in w for w in warnings) and any("mehrfach" in w for w in warnings)
    assert any("keinen Text" in w for w in warnings) and "html" in r.json()["toc"][0]


def test_link_refs_unit():
    lx.invalidate_refs()
    make_law("gemeindeordnung", GEMO, "GemO")
    # Nur ausdrücklich gesetzte Verweise werden verlinkt – Fließtext nie
    html = ("<p>Nach § 1 GemO und § 1 sowie [[GemO § 1]], [[§ 1|hier]], [[§ 9]], [[BauGB § 4]] und "
            "<a href='x'>[[GemO § 2]]</a>.</p>")
    out = str(lx.link_refs(html, "eigene", {"p1"}))
    assert out.count("law-ref") == 2
    assert '<a class="law-ref" href="/recht/gemeindeordnung/p1" data-preview="/recht/gemeindeordnung/p1">GemO § 1</a>' in out
    assert '<a class="law-ref" href="/recht/eigene/p1" data-preview="/recht/eigene/p1">hier</a>' in out
    assert "Nach § 1 GemO und § 1 sowie" in out                          # kein automatischer Link
    assert ", § 9, BauGB § 4 und" in out                                  # ins Leere: Text ohne Klammern
    assert re.search(r"<a href='x'>\[\[GemO § 2\]\]</a>", out)          # in vorhandenen Links nichts ändern
    assert lx.broken_refs("[[§ 9]] [[§ 1]] [[GemO § 1]] [[Gibtsnicht]]", "eigene", {"p1"}) == ["[[§ 9]]", "[[Gibtsnicht]]"]

def test_reference_and_vocabulary_invalidation_during_early_uptime(monkeypatch):
    """An invalidation must work even before the process has reached the cache TTL."""
    import time
    make_law('frischer-suchwortschatz', '# Neue Hundesteuersatzung\n\n### § 1 Hundesteuer\n\nHundesteuer.\n', 'FrischHS')
    monkeypatch.setattr(time, 'monotonic', lambda: 10.0)
    monkeypatch.setitem(lx._vocab_cache, 'at', 9.0)
    monkeypatch.setitem(lx._vocab_cache, 'words', ['haushalt'])
    monkeypatch.setitem(lx._ref_cache, 'at', 9.0)
    monkeypatch.setitem(lx._ref_cache, 'map', {'veraltet': ('alt', 'Alt', set())})
    lx.invalidate_refs()
    with SessionLocal() as db:
        assert lx.did_you_mean(db, 'Hundsteuer') == 'Hundesteuer'
        assert 'frischer-suchwortschatz' in lx.ref_map(db)
        assert 'veraltet' not in lx.ref_map(db)


def test_stichtag_never_substitutes_current_text_in_a_gap_or_for_invalid_date():
    lid = make_law("belegte-zeitgrenzen", "# Musterregel\n\n### § 1 Regel\n\nNEUER-INHALT",
                   valid_from="2024-01-01", valid_until="2027-01-01")
    with SessionLocal() as db:
        past = LawVersion(law_id=lid, title="Frühere Musterregel", body_md="# Früher\n\n### § 1 Regel\n\nALTER-INHALT",
                          public=True, valid_from="2020-01-01", valid_until="2022-01-01")
        db.add(past)
        db.commit()
        vid = past.id
    pub = client()
    url = "/recht/belegte-zeitgrenzen"
    for day in ("2019-12-31", "2022-01-01", "2023-12-31", "2027-01-01"):
        res = pub.get(url, params={"am": day})
        assert res.status_code == 404 and "Keine Fassung für diesen Stichtag im Bestand" in res.text
        assert "NEUER-INHALT" not in res.text and "ALTER-INHALT" not in res.text
        assert f'value="{day}"' in res.text and res.headers["cache-control"] == "private, no-store"
    for day in ("2026-02-31", "20240101", "2026-02-01\n", ""):
        res = pub.get(url, params={"am": day})
        assert res.status_code == 400
        assert "Gültiges Datum eingeben" in res.text and "NEUER-INHALT" not in res.text
    result = pub.get(url + "/p1", params={"am": "2023-01-01", "format": "json"})
    assert result.status_code == 404 and result.json()["status"] == "missing"
    assert result.headers["cache-control"] == "private, no-store"
    res = pub.get(url + "/p1", params={"am": "2021-12-31"})
    assert res.status_code == 303 and res.headers["location"].endswith(f"/fassung/{vid}#p1")
    assert "NEUER-INHALT" in pub.get(url, params={"am":"2024-01-01"}).text
    assert "NEUER-INHALT" in pub.get(url).text


def test_stichtag_accounts_for_ambiguity_without_disclosing_hidden_editions():
    lid = make_law("datierte-auswahl", "# Öffentliche Regel\n\n### § 1 Regel\n\nÖFFENTLICHER-TEXT",
                   valid_from="2024-01-01")
    with SessionLocal() as db:
        db.add_all([
            LawVersion(law_id=lid,title="Internes Stichwort",body_md="GEHEIMER-TEXT",public=True,internal=True,
                       valid_from="2024-01-01",valid_until="2027-01-01"),
            LawVersion(law_id=lid,title="Entwurf",body_md="UNVERÖFFENTLICHT",public=False,
                       valid_from="2024-01-01",valid_until="2027-01-01"),
        ])
        db.commit()
    url="/recht/datierte-auswahl"
    pub=client()
    assert "ÖFFENTLICHER-TEXT" in pub.get(url,params={"am":"2025-01-01"}).text
    signed_reader=editor()
    signed=signed_reader.get(url,params={"am":"2025-01-01"})
    assert signed.status_code==409 and "Fassung nicht eindeutig belegbar" in signed.text
    assert "GEHEIMER-TEXT" not in signed.text and "UNVERÖFFENTLICHT" not in signed.text
    settings(laws_embed="1")
    embedded=signed_reader.get("/recht-embed/datierte-auswahl",params={"am":"2025-01-01"})
    assert embedded.status_code==200 and "ÖFFENTLICHER-TEXT" in embedded.text
    assert "GEHEIMER-TEXT" not in embedded.text and "UNVERÖFFENTLICHT" not in embedded.text
    with SessionLocal() as db:
        db.get(LawText,lid).valid_from = ""
        db.commit()
    res=pub.get(url,params={"am":"2025-01-01"})
    assert res.status_code==409 and "ÖFFENTLICHER-TEXT" not in res.text


def test_archive_reading_sharing_and_exports_use_the_same_frozen_edition():
    settings(laws_embed="1")
    slug = "historischer-lesestand"
    newer = "# Heutiger Eindeutiger Titel\n\n### § 1 Neuer Inhalt\n\nNUR-HEUTIG"
    old_body = ("### § 1 Geltungsbereich\n\nNUR-HISTORISCH, siehe § 1.\n\n### § 2 Gebühr\n\nAlte Gebühr.\n"
                "\n### Abschnitt 3 Ausblick\n\nHistorische Erläuterung.\n")
    lid = make_law(slug, newer, "HEUTIGKURZ", valid_from="2031-02-01",
                   issued_on="2031-01-15", outline="abschnitt", version_note="HEUTIGE-NOTIZ")
    with SessionLocal() as db:
        past = LawVersion(law_id=lid, title="Historische Ordnung", body_md=old_body,
                          public=True, valid_from="2012-01-01", valid_until="2031-02-01")
        db.add(past)
        db.commit()
        vid = past.id
    pub = client()
    for prefix in ("/recht", "/recht-embed"):
        current = f"{prefix}/{slug}"
        edition = current + f"/fassung/{vid}"
        section = edition + "/p1"
        html = pub.get(section)
        assert html.status_code == 200 and "<h1" in html.text and "Historische Ordnung" in html.text
        for current_value in ("Heutiger Eindeutiger Titel", "HEUTIGKURZ", "HEUTIGE-NOTIZ", "15.01.2031", "NUR-HEUTIG"):
            assert current_value not in html.text
        assert "Geltungsbeginn: 01.01.2012" in html.text and "Geltungsende ab 01.02.2031" in html.text
        assert f'href="{section}">Link zu dieser Fassung' in html.text
        assert f'data-copy-text="https://portal.example.org{section}"' in html.text
        assert f'href="{edition}/p2"' in html.text and f'href="{edition}#p1"' in html.text
        assert pub.get(section, params={"nr":"§ 2"}).headers["location"] == edition + "/p2"
        # Current outline would mark "Abschnitt 3" as a norm; the archived outline must not.
        no_target = pub.get(section, params={"nr":"Abschnitt 3"})
        assert no_target.status_code == 200 and "Keine passende Einzelvorschrift" in no_target.text
        assert f'href="{edition}.md"' in html.text and f'href="{current}.md"' not in html.text
        assert f'action="{prefix}/suche"' not in html.text
        assert "Volltextsuche ist für Archivfassungen nicht verfügbar" in html.text
        assert f'href="{current}">Aktuelle Fassung öffnen' in html.text
        preview = pub.get(section, params={"format": "json"})
        assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
        assert preview.json()["title"] == "Historische Ordnung" and preview.json()["short_title"] == ""
        assert preview.json()["url"] == section
        assert "NUR-HISTORISCH" in preview.json()["html"] and 'href=' not in preview.json()["html"]
        assert pub.get(current + "/p1", params={"am":"2018-04-01", "format":"json"}).headers["location"] == section + "?format=json"
        md = pub.get(edition + ".md")
        assert md.status_code == 200 and md.text == "# Historische Ordnung\n\n" + old_body
        assert md.headers["cache-control"] == "private, no-store"
        assert f"{slug}-fassung-{vid}.md" in md.headers["content-disposition"]
        assert "Heutiger Eindeutiger Titel" in pub.get(current + ".md").text


def test_archive_never_fills_missing_title_or_shows_current_links_or_private_exports(monkeypatch):
    from app import routes_laws
    from types import SimpleNamespace
    settings(laws_embed="1")
    slug = "archiv-ohne-stammdaten"
    lid = make_law(slug, "# AKTUELLER TITEL FÜR TEST\n\n### § 1 Inhalt\n\nAktuell", "AKTUELLKURZ")
    other = make_law("anderes-archiv-in-diesem-test", "# Anderes Werk\n\n### § 1 Inhalt\n\nAnderer Inhalt")
    monkeypatch.setattr(routes_laws, "related_forms", lambda *_: [SimpleNamespace(title="Neu verknüpfter Antrag", public_token="new-form")])
    monkeypatch.setattr(routes_laws, "related_resources", lambda *_: [SimpleNamespace(name="Neu verknüpfter Platz", slug="new-place")])
    with SessionLocal() as db:
        past, hidden, private = [
            LawVersion(law_id=lid, body_md="### § 1 Archivregel\n\nHistorischer Inhalt.", **flags)
            for flags in ({"public":True}, {"public":False}, {"public":True,"internal":True})
        ]
        db.add_all([past, hidden, private])
        db.commit()
        public_id, hidden_id, private_id = (x.id for x in (past, hidden, private))
        other_slug = db.get(LawText, other).slug
    pub = client()
    for prefix in ("/recht", "/recht-embed"):
        current = f"{prefix}/{slug}"
        page = pub.get(f"{current}/fassung/{public_id}")
        assert "Archivfassung ohne überlieferten Titel" in page.text
        assert "Kein Geltungszeitraum hinterlegt" in page.text
        assert "AKTUELLER TITEL FÜR TEST" not in page.text
        assert "Neu verknüpfter Antrag" not in page.text and "Neu verknüpfter Platz" not in page.text
        for vid in (hidden_id, private_id):
            denied = pub.get(f"{current}/fassung/{vid}.md")
            assert denied.status_code == 404 and "Historischer Inhalt" not in denied.text
            assert pub.get(f"{current}/fassung/{vid}?nr=1").status_code == 404
        assert pub.get(f"{prefix}/{other_slug}/fassung/{public_id}.md").status_code == 404
    assert "Neu verknüpfter Antrag" in pub.get(f"/recht/{slug}").text
    assert "Neu verknüpfter Platz" in pub.get(f"/recht/{slug}").text
    assert editor().get(f"/recht/{slug}/fassung/{hidden_id}.md").status_code == 200
    assert editor().get(f"/recht-embed/{slug}/fassung/{private_id}.md").status_code == 404


def test_explicit_citation_search_uses_provision_not_citation_or_prefix():
    md = """# Testrecht Normsuche

### § 1 Richtige Fundstelle
Eigener Wortlaut.

### § 10 Vergleich
Siehe § 1 für den Wortlaut.

### § 11 Andere Regel
Eine Regel.

### § 3 Zuständigkeit
Eine Regel.

### § 3a Ausnahme
Eine Regel.

### Art. 2 Eigener Artikel
Eine Regel.

### Artikel 20 Verweis
Verweist auf Artikel 2.
"""
    make_law("testrecht-normsuche", md, "Testrecht")
    make_law("testrecht-normsuche-intern", md, "Testrecht", internal=True)
    pub = client()
    for query, anchor in (
        ("§ 1 Testrecht", "p1"),
        ("§1 Testrecht", "p1"),
        ("§ 3 Testrecht", "p3"),
        ("§ 3a Testrecht", "p3a"),
        ("Art. 2 Testrecht", "art2"),
        ("Artikel 20 Testrecht", "art20"),
        ("§ 11. Testrecht", "p11"),
    ):
        page = pub.get("/recht/suche", params={"q": query})
        assert page.status_code == 200
        assert re.findall(r'href="/recht/testrecht-normsuche/([^"?]+)\?q=', page.text) == [anchor]
        assert "testrecht-normsuche-intern" not in page.text

    missing = pub.get("/recht/suche", params={"q": "§ 12 Testrecht"})
    assert "0 Fundstellen" in missing.text
    assert "testrecht-normsuche/" not in missing.text


def test_norm_jump_works_without_javascript_and_preserves_edition():
    slug = "normsprung-muster"
    lid = make_law(slug, HS + "\n### § 10 Gebühren\n\nZehn.\n\n### Art. 2 Aufbau\n\nArtikel.\n",
                   valid_from="2020-01-01")
    path = f"/recht/{slug}"
    pub = client()
    r = pub.get(path, params={"nr": "§ 1"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{path}#p1"
    assert pub.get(path, params={"nr":"1","am":"2026-03-01","q":"Name"}).headers["location"] == f"{path}?am=2026-03-01&q=Name#p1"
    r = pub.get(path + "/p1", params={"nr": "Art 2"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"{path}/art2"
    for nr, message in (("9", "Keine passende Einzelvorschrift"), ("2", "Mehrere passende Einzelvorschriften"),
                        ("§ 1 Abs. 2", "Gib nur die Nummer einer Einzelvorschrift ein")):
        r = pub.get(path, params={"nr": nr}, follow_redirects=False)
        assert r.status_code == 200 and message in r.text and "location" not in r.headers
    current = HS.replace("### § 1 Name", "### § 3 Name")
    assert save(editor(), lid, current, valid_from="2026-01-01", new_version="1").status_code == 303
    with SessionLocal() as db:
        vid = db.scalar(select(LawVersion.id).where(LawVersion.law_id == lid))
    old = f"{path}/fassung/{vid}"
    assert pub.get(old + "?nr=1", follow_redirects=False).headers["location"] == old + "#p1"
    dated = pub.get(path, params={"am":"2024-01-02", "nr":"10"}, follow_redirects=False)
    assert dated.status_code == 303 and dated.headers["location"] == old + "?nr=10"
    assert pub.get(dated.headers["location"], follow_redirects=False).headers["location"] == old + "#p10"
    assert pub.get(path + "?nr=10").status_code == 200
    assert "Keine passende Einzelvorschrift" in pub.get(path + "?nr=10").text
    response = pub.get(old + "/p1", params={"format":"json", "nr":"10"}, follow_redirects=False)
    assert response.status_code == 200 and response.json()["url"] == old + "/p1"


def test_reader_finds_current_attachments_without_confusing_them_with_official_citation():
    settings(laws_embed="1")
    from app.db import LawAttachment

    slug = "quellenkarte-musterordnung"
    lid = make_law(slug, "# Neue Musterordnung\n\n## § 1 Entgelt\n\n| Nutzung | Entgelt |\n| --- | --- |\n| Halle | 234,56 € |",
                   issued_on="2024-01-02", valid_from="2024-02-01")
    with SessionLocal() as db:
        past = LawVersion(law_id=lid, title="Alte Musterordnung", body_md="## § 1 Entgelt\n\n123,45 €.",
                          public=True, valid_from="2020-01-01", valid_until="2024-02-01")
        db.add_all([
            past,
            LawAttachment(law_id=lid, name="Gebuehrentabelle-oeffentlich.pdf", file="public.pdf"),
            LawAttachment(law_id=lid, name="Nur-interne-Quelle.pdf", file="internal.pdf", internal=True),
        ])
        db.commit()
        vid = past.id
    pub = client()
    for prefix in ("/recht", "/recht-embed"):
        for suffix in ("", "/p1"):
            base = f"{prefix}/{slug}"
            current = pub.get(base + suffix)
            assert current.status_code == 200 and '<section class="lex-source' in current.text
            assert "Amtliche Fundstelle nicht hinterlegt" in current.text
            assert "02.01.2024" in current.text and "01.02.2024" in current.text
            assert current.text.count('href="#anlagen"') == 1
            assert 'id="anlagen" tabindex="-1"' in current.text
            assert current.text.index('href="#anlagen"') < current.text.index('<article class="lex')
            assert "Gebuehrentabelle-oeffentlich.pdf" in current.text and "Nur-interne-Quelle.pdf" not in current.text
            assert "<th>" in current.text and "234,56 €" in current.text
            archive = pub.get(base + f"/fassung/{vid}" + suffix)
            assert archive.status_code == 200 and "Amtliche Fundstelle nicht hinterlegt" in archive.text
            for forbidden in ('href="#anlagen"', 'id="anlagen"', "Gebuehrentabelle-oeffentlich.pdf",
                              "Nur-interne-Quelle.pdf", "02.01.2024", "234,56 €"):
                assert forbidden not in archive.text
    make_law("quellenkarte-ohne-anlage", HS)
    empty = pub.get("/recht/quellenkarte-ohne-anlage")
    assert empty.status_code == 200 and 'href="#anlagen"' not in empty.text

def test_qualified_paragraph_search_is_exact_and_labels_the_norm_link():
    md = """# Mustersatzung Strukturtest

### § 3 Zuständigkeit

(1) Erstregel.

(2) Zweitregel.

### § 3a Ausnahme

(1) Nur ein Absatz.

### § 4 Verdoppelung

(1) Satz A.

(20) Zwanzig.

### § 30 Verweis

Zum Vergleich siehe § 3 Abs. 2.

### § 5 Nur ein Verweis

Im Fließtext ist lediglich (2) erwähnt.

### Art. 2 Ablauf

(1) Artikelbeginn.

(2a) Eigener Absatz des Artikels.
"""
    make_law("strukturtest-normsuche", md, "STRUKTURTEST")
    make_law("strukturtest-normsuche-intern", md, "STRUKTURTEST INTERN", internal=True)
    pub = client()
    result = {}
    for prefix in ("/recht","/recht-embed"):
        for q in [
            "§ 3 Strukturtest", "§ 3 Abs. 2 Strukturtest", "§ 3 Absatz 2 Strukturtest",
            "§ 3 Abs. 9 Strukturtest", "§ 4 Abs. 2 Strukturtest", "§ 5 Abs. 2 Strukturtest",
            "§ 30 Strukturtest", "Art. 2 Abs. 2A Strukturtest",
        ]:
            r=pub.get(prefix+"/suche",params={"q":q})
            assert r.status_code == 200 and "strukturtest-normsuche-intern" not in r.text
            routes=re.findall(r'href="'+prefix+r'/strukturtest-normsuche/([^"?]+)\?q=',r.text)
            sr=pub.get(prefix+"/suche.json",params={"q":q})
            assert sr.status_code==200 and "strukturtest-normsuche-intern" not in sr.text
            result[prefix,q]=(routes,[x["url"].rsplit("/",1)[-1] for x in sr.json() if "strukturtest-normsuche" in x["url"]])
            if q in ("§ 3 Abs. 2 Strukturtest","§ 3 Absatz 2 Strukturtest"):
                assert "Absatz 2 gefunden. Der Link öffnet die ganze Vorschrift." in r.text
                assert "<mark>(2)</mark> Zweitregel." in r.text
                assert sr.json()[0]["label"].endswith("(öffnet ganze Vorschrift)")
    for prefix in ("/recht","/recht-embed"):
        assert result[prefix,"§ 3 Strukturtest"]==(["p3"],["p3"])
        assert result[prefix,"§ 3 Abs. 9 Strukturtest"]==([], [])
        assert result[prefix,"§ 4 Abs. 2 Strukturtest"]==([], [])
        assert result[prefix,"§ 5 Abs. 2 Strukturtest"]==([], [])
        assert result[prefix,"§ 3 Abs. 2 Strukturtest"]==(["p3"],["p3"])
        assert result[prefix,"§ 3 Absatz 2 Strukturtest"]==(["p3"],["p3"])
        assert result[prefix,"Art. 2 Abs. 2A Strukturtest"]==(["art2"],["art2"])


def test_dotted_citation_targets_exact_heading_without_changing_legacy_url():
    slug = "beispiel-dach"
    md = ("# Fiktive Regelung\n\n## § 6 Allgemein\n\nVerweis [[§ 6.3]] und [[§ 6.4]].\n\n"
          "### § 6.1 Erste Regel\n\nErster Inhalt.\n\n"
          "### § 6.2 Zweite Regel\n\nZweiter Inhalt.\n\n"
          "### § 6.3 Dritte Regel\n\nDritter Inhalt.\n\n"
          "### § 9 2 Maßnahmen\n\nEin Titel mit führender Zahl.\n\n"
          "### § 9.1 Echte Unterziffer\n\nVerweis [[§ 9.2]].\n")
    law_id = make_law(slug, md, "Beispiel")
    with SessionLocal() as db:
        fields = lx.clean_form_refs(db, [str(law_id)] * 4, ["§ 6.3", "6.3", "§ 9.2", "9.2"])
        assert [f["anchor"] for f in fields] == ["p6-4", "p6-4", "", ""]
    p = client()
    page = p.get(f"/recht/{slug}").text
    assert f'href="/recht/{slug}/p6-4" data-preview="/recht/{slug}/p6-4">§ 6.3</a>' in page
    assert f'href="/recht/{slug}/p6-3" data-preview="/recht/{slug}/p6-3">§ 6.3</a>' not in page
    assert "Dritter Inhalt" in p.get(f"/recht/{slug}/p6-4?format=json").json()["html"]
    assert "Zweiter Inhalt" in p.get(f"/recht/{slug}/p6-3?format=json").json()["html"]
    assert ">§ 6.4</a>" not in page and ">§ 9.2</a>" not in page


def test_repeated_dotted_heading_is_not_silently_disambiguated():
    slug = "beispiel-mehrdeutig"
    make_law(slug, "# Fiktiv\n\n## § 6 Allgemein\n\nVerweis [[§ 6.1]].\n\n"
             "### § 6.1 Erste Regel\n\nText.\n\n"
             "### § 6.1 Andere Regel\n\nAnderer Inhalt.\n")
    page = client().get(f"/recht/{slug}").text
    assert "Verweis § 6.1." in page
    assert ">§ 6.1</a>" not in page


def test_external_dotted_reference_uses_authorized_source_not_raw_permalink():
    md = ("# Fiktive Regelung\n\n## Art. 2 Allgemein\n\nText.\n\n"
          "### Art. 2.1 Erste Regel\n\nErster Inhalt.\n\n"
          "### Art. 2.2 Zweite Regel\n\nZweiter Inhalt.\n")
    make_law("beispiel-extern", md, "BeispielEXT")
    make_law("beispiel-verweis", "# Fiktiv\n\n## § 1 Text\n\nVerweis [[BeispielEXT Art. 2.2]].\n")
    lx.invalidate_refs()
    result = client().get("/recht/beispiel-verweis")
    assert 'href="/recht/beispiel-extern/art2-3" data-preview="/recht/beispiel-extern/art2-3">BeispielEXT Art. 2.2</a>' in result.text
    with SessionLocal() as db:
        law = db.scalar(select(LawText).where(LawText.slug == "beispiel-extern"))
        law.internal = True
        db.commit()
    lx.invalidate_refs()
    result = client().get("/recht/beispiel-verweis")
    assert "Verweis BeispielEXT Art. 2.2." in result.text
    assert 'href="/recht/beispiel-extern' not in result.text


def test_admin_level_filter_accepts_all_after_a_specific_level():
    with SessionLocal() as db:
        parent = LawLevel(name="Filter-Mustergemeinde", kind="og")
        peer = LawLevel(name="Andere Mustergemeinde", kind="og")
        db.add_all([parent, peer])
        db.flush()
        child = LawLevel(name="Filter-Musterverband", kind="zv", parent_id=parent.id)
        db.add(child)
        db.commit()
        parent_id, peer_id, child_id = parent.id, peer.id, child.id

    make_law("filter-parent", "# Musterregelung A\n\n## § 1 Text\n\nA", level_id=parent_id)
    make_law("filter-child", "# Musterregelung B\n\n## § 1 Text\n\nB", level_id=child_id)
    make_law("filter-peer", "# Musterregelung C\n\n## § 1 Text\n\nC", level_id=peer_id)
    c = editor()
    filtered = c.get("/laws", params={"level": parent_id})
    assert filtered.status_code == 200
    assert "/recht/filter-parent" in filtered.text and "/recht/filter-child" in filtered.text
    assert "/recht/filter-peer" not in filtered.text
    assert c.get("/laws?level=").status_code == 200
    assert '<a class="btn btn-sm btn-outline-secondary" href="/laws">Alle Ebenen anzeigen</a>' in filtered.text
    for url in ("/laws", "/laws?level="):
        unfiltered = c.get(url)
        assert unfiltered.status_code == 200
        assert 'name="level"' in unfiltered.text and 'type="submit">Filtern' in unfiltered.text
        assert "Alle Ebenen anzeigen</a>" not in unfiltered.text
        assert all(f"/recht/filter-{suffix}" in unfiltered.text for suffix in ("parent", "child", "peer"))
    assert c.get("/laws?level=keine-ebene").status_code == 422
    assert client().get("/laws?level=").status_code in (303, 401, 403)

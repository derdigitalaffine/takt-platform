"""Ortsrecht OCR queue integration: worker has no DB, web only accepts reviewed drafts."""
import hashlib
import json
import re

from app import routes_law_ai
from app.db import LawText, SessionLocal
from app.law_ai_models import LawAiDraft
from conftest import csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")
SCAN = b"%PDF-1.7\nqueued but never parsed in portal"


def _upload(client):
    csrf = csrf_of(client.get("/laws-assistant").text)
    response = client.post(
        "/laws-assistant/import", data={"csrf": csrf},
        files={"file": ("staged.pdf", SCAN, "application/pdf")},
    )
    assert response.status_code == 303, response.text
    return int(re.search(r"/laws-assistant/(\d+)", response.headers["location"]).group(1))


def _enqueue(client, draft_id):
    csrf = csrf_of(client.get("/laws-assistant").text)
    res = client.post(f"/laws-assistant/{draft_id}/ocr", data={
        "csrf": csrf, "language": "deu",
    })
    assert res.status_code == 303, res.text
    with SessionLocal() as db:
        draft = db.get(LawAiDraft, draft_id)
        assert draft.status == "ocr_queued"
        return draft.ocr_job_key, draft.original_storage_key


def test_ocr_job_to_review_without_automatic_publication(monkeypatch, tmp_path):
    settings(module_laws="1", module_ai="0")
    queue = tmp_path / "queue"
    results = tmp_path / "results"
    monkeypatch.setattr(routes_law_ai, "OCR_QUEUE", queue)
    monkeypatch.setattr(routes_law_ai, "OCR_RESULTS", results)
    admin = login(*ADMIN)
    draft_id = _upload(admin)
    job_key, source_key = _enqueue(admin, draft_id)
    job = json.loads((queue / (job_key + ".job.json")).read_text())
    assert job["storage_key"] == source_key
    assert job["sha256"] == hashlib.sha256(SCAN).hexdigest()
    assert job["language"] == "deu"
    pending = admin.get(f"/laws-assistant/{draft_id}?bereich=import")
    assert pending.text.count('src="/static/law-ai-ocr-progress.js"') == 1
    # An OCR worker cannot publish, even with a valid result.
    csrf = csrf_of(admin.get("/laws-assistant").text)
    waiting = admin.post(f"/laws-assistant/{draft_id}/accept", data={
        "csrf": csrf, "title": "Premature law",
        "body_md": "§ 1 Fake", "confirmed": "1",
    })
    assert waiting.status_code == 409
    results.mkdir()
    extraction = {
        "schema": 1, "job_key": job_key, "sha256": job["sha256"],
        "status": "done",
        "markdown": "# Hausordnung\n\n§ 1 Originalbetrag 15 €",
        "pages": [{"page": 1, "engine": "tesseract",
                   "text": "§ 1 Originalbetrag 15 €", "confidence": 62.4,
                   "words": [{"text": "15", "x": 17, "y": 23, "w": 10, "h": 8,
                              "confidence": 62.4}]}],
        "warnings": ["Seite 1: OCR unsicher"],
    }
    (results / (job_key + ".result.json")).write_text(
        json.dumps(extraction, ensure_ascii=False), encoding="utf-8",
    )
    refreshed = admin.get(f"/laws-assistant/{draft_id}/ocr/status")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["ready"] is True
    assert refreshed.json()["status"] == "ocr_review"
    edit = refreshed.json()["review_url"]
    assert edit == f"/laws-assistant/{draft_id}?bereich=editor#law-editor"
    editor = admin.get(edit)
    assert 'data-view="editor"' in editor.text
    assert 'id="law-ai-body"' in editor.text and "Originalbetrag 15 €" in editor.text
    importer = admin.get(f"/laws-assistant/{draft_id}?bereich=import")
    assert 'aria-label="Erkannter OCR-Text, unverändert"' in importer.text
    assert 'OCR-Text bearbeiten und gliedern' in importer.text
    assert 'Originalbetrag 15 €' in importer.text

    assert not (results / (job_key + ".result.json")).exists()
    with SessionLocal() as db:
        row = db.get(LawAiDraft, draft_id)
        assert row.proposed_md == extraction["markdown"]
        assert row.accepted_law_id is None
        assert json.loads(row.ocr_pages_json)[0]["page"] == 1
    page = admin.get(f"/laws-assistant/{draft_id}")
    assert page.status_code == 200
    assert "MarkItDown" in page.text and "Tesseract" in page.text
    assert "OCR unsicher" in page.text
    assert 'data-law-ocr-pending' not in page.text

    # Human reviewer corrects the draft, explicitly confirms, then the
    # established law system receives an *unpublished* new record.
    csrf = csrf_of(page.text)
    created = admin.post(f"/laws-assistant/{draft_id}/accept", data={
        "csrf": csrf, "title": "Manuell geprüfte Satzung",
        "body_md": "# Satzung\n\n§ 1 Originalbetrag 16 €",
        "doc_type": "satzung", "confirmed": "1",
    })
    assert created.status_code == 303, created.text
    with SessionLocal() as db:
        row = db.get(LawAiDraft, draft_id)
        law = db.get(LawText, row.accepted_law_id)
        assert row.status == "accepted"
        assert law is not None
        assert law.published is False
        assert law.planned_md == ""
        assert "16 €" in law.body_md
    original = admin.get(f"/laws-assistant/{draft_id}/original")
    assert original.content == SCAN


def test_ocr_result_requires_matching_original_checksum(monkeypatch, tmp_path):
    settings(module_laws="1")
    queue, results = tmp_path / "queue", tmp_path / "results"
    monkeypatch.setattr(routes_law_ai, "OCR_QUEUE", queue)
    monkeypatch.setattr(routes_law_ai, "OCR_RESULTS", results)
    admin = login(*ADMIN)
    did = _upload(admin)
    key, _ = _enqueue(admin, did)
    results.mkdir()
    (results / (key + ".result.json")).write_text(json.dumps({
        "schema": 1, "job_key": key, "sha256": "0" * 64,
        "status": "done", "markdown": "# Falsche Fassung",
        "pages": [], "warnings": [],
    }))
    check = admin.get(f"/laws-assistant/{did}/ocr/status")
    assert check.status_code == 200 and check.headers["cache-control"] == "private, no-store"
    assert check.json()["status"] == "ocr_failed" and check.json()["ready"] is True
    assert "stimmt nicht mit dem Original überein" in check.json()["failure"]
    assert "Falsche Fassung" not in check.text
    with SessionLocal() as db:
        row = db.get(LawAiDraft, did)
        assert row.status == "ocr_failed"
        assert row.proposed_md == ""
        assert row.accepted_law_id is None


def test_unreadable_ocr_output_leaves_editor_and_new_attempt_available(monkeypatch, tmp_path):
    settings(module_laws="1", module_ai="0")
    queue, results = tmp_path / "queue", tmp_path / "results"
    monkeypatch.setattr(routes_law_ai, "OCR_QUEUE", queue)
    monkeypatch.setattr(routes_law_ai, "OCR_RESULTS", results)
    admin = login(*ADMIN)
    did = _upload(admin)
    first, source = _enqueue(admin, did)
    url = f"/laws-assistant/{did}"
    results.mkdir()
    with SessionLocal() as db:
        row = db.get(LawAiDraft, did)
        row.proposed_md = "Bisheriger lokaler Entwurf"
        db.commit()
    broken = results / (first + ".result.json")
    broken.write_bytes(b'{"unfertig": "UNGEPRUEFTER_INHALT')
    editor = admin.get(url + "?bereich=editor")
    assert editor.status_code == 200 and 'id="law-ai-body"' in editor.text
    assert "Bisheriger lokaler Entwurf" in editor.text
    assert "UNGEPRUEFTER_INHALT" not in editor.text
    status = admin.get(url + "/ocr/status").json()
    assert status["ready"] and status["status"] == "ocr_failed"
    assert "beschädigt" in status["failure"] and "UNGEPRUEFTER_INHALT" not in status["failure"]
    importer = admin.get(url + "?bereich=import")
    assert "Letzte OCR fehlgeschlagen" in importer.text
    assert "Lokale Texterkennung starten" in importer.text and "Zum Texteditor" in importer.text
    assert admin.get(url + "/original").content == SCAN
    assert not broken.exists()
    second, same_source = _enqueue(admin, did)
    assert second != first and same_source == source
    (results / (second + ".result.json")).write_text(json.dumps({
        "schema": 1, "job_key": second, "sha256": hashlib.sha256(SCAN).hexdigest(),
        "status": "done", "markdown": "# Geprüfter zweiter OCR-Vorschlag",
        "pages": [], "warnings": [],
    }))
    result = admin.get(url + "/ocr/status")
    assert result.json()["status"] == "ocr_review"
    assert "Geprüfter zweiter OCR-Vorschlag" in admin.get(result.json()["review_url"]).text
    with SessionLocal() as db:
        assert db.get(LawAiDraft, did).accepted_law_id is None


def test_ocr_phases_distinguish_queue_worker_and_missing_job(monkeypatch, tmp_path):
    settings(module_laws="1")
    queue = tmp_path / "queue"
    queue.mkdir()
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(routes_law_ai, "OCR_QUEUE", queue)
    monkeypatch.setattr(routes_law_ai, "OCR_RESULTS", results)
    c = login(*ADMIN)
    did = _upload(c)
    key, _ = _enqueue(c, did)
    url = f"/laws-assistant/{did}/ocr/status"
    queued = c.get(url)
    assert queued.status_code == 200
    assert queued.headers["cache-control"] == "private, no-store"
    assert queued.json()["phase"] == "queued"
    assert queued.json()["ready"] is False
    assert queued.json()["needs_attention"] is False
    assert "job_key" not in queued.text
    jobfile = queue / (key + ".job.json")
    workfile = queue / (key + ".work.json")
    jobfile.rename(workfile)
    working = c.get(url)
    assert working.status_code == 200
    assert working.json()["phase"] == "processing"
    workfile.unlink()
    unknown = c.get(url).json()
    assert unknown["phase"] == "unknown"
    assert unknown["status"] == "ocr_queued"
    with SessionLocal() as db:
        row = db.get(LawAiDraft, did)
        from datetime import timedelta
        from app.db import utcnow
        row.updated_at = utcnow() - timedelta(minutes=12)
        db.commit()
    aged = c.get(url).json()
    assert aged["needs_attention"] is True
    assert aged["elapsed_seconds"] >= 600
    assert c.get(f"/laws-assistant/{did}").status_code == 200
    assert 'data-law-ocr-phase' in c.get(f"/laws-assistant/{did}").text


def test_ocr_status_is_owner_scoped_even_with_known_job_id(monkeypatch, tmp_path):
    settings(module_laws="1")
    monkeypatch.setattr(routes_law_ai, "OCR_QUEUE", tmp_path / "queue")
    monkeypatch.setattr(routes_law_ai, "OCR_RESULTS", tmp_path / "results")
    c = login(*ADMIN)
    did = _upload(c)
    _enqueue(c, did)
    from app.db import User
    from app.security import hash_password
    from sqlalchemy import select
    with SessionLocal() as db:
        other = db.scalar(select(User).where(User.email == "law-ocr-status-other@example.org"))
        if other is None:
            other = User(email="law-ocr-status-other@example.org", name="OCR Reviewer",
                         password_hash=hash_password("secure-review-456"),
                         permissions="laws", active=True, must_change_password=False)
            db.add(other)
        other.permissions = "laws"
        other.active = True
        other.must_change_password = False
        db.commit()
    unauthorised = login("law-ocr-status-other@example.org", "secure-review-456")
    assert unauthorised.get(f"/laws-assistant/{did}/ocr/status").status_code == 404


def test_review_shows_pdf_file_page_only_for_unique_bounded_evidence(monkeypatch, tmp_path):
    from app.law_ai_agents import source_hash
    from app.law_ai_agent_models import LawAiAnalysis

    settings(module_laws="1", module_ai="1")
    queue, results = tmp_path / "queue", tmp_path / "results"
    monkeypatch.setattr(routes_law_ai, "OCR_QUEUE", queue)
    monkeypatch.setattr(routes_law_ai, "OCR_RESULTS", results)
    admin = login(*ADMIN)
    draft_id = _upload(admin)
    key, _ = _enqueue(admin, draft_id)
    page_texts = ["🔎 Seite eins, doppelt. Bruch", "Anfang, doppelt.", "§ 7 Gebühr 15 €"]
    # Document offsets are Unicode code points, not bytes or UTF-16 units.
    source = "\n\n".join(page_texts)
    cursor = 0
    pages = []
    for number, content in enumerate(page_texts, 1):
        end = cursor + len(content)
        pages.append({"page": number, "engine": "tesseract", "text": content,
                      "markdown_range": [cursor, end]})
        cursor = end + 2
    results.mkdir()
    (results / (key + ".result.json")).write_text(json.dumps({
        "schema": 1, "job_key": key, "sha256": hashlib.sha256(SCAN).hexdigest(),
        "status": "done", "markdown": source, "pages": pages, "warnings": [],
    }), encoding="utf-8")
    url = f"/laws-assistant/{draft_id}"
    assert admin.get(url + "/ocr/status").json()["ready"]

    def evidence(quote, count=1):
        pos = source.index(quote)
        return {"source_start": pos, "source_end": pos + len(quote),
                "section": 1, "quote_occurrences": count}

    quote = page_texts[-1]
    with SessionLocal() as db:
        draft = db.get(LawAiDraft, draft_id)
        stored_pages = json.loads(draft.ocr_pages_json)
        assert [p["markdown_range"] for p in stored_pages] == [p["markdown_range"] for p in pages]
        job = LawAiAnalysis(
            draft_id=draft_id, requested_by=draft.owner_id, mode="advanced",
            source_sha256=source_hash(source), source_chars=len(source),
            status="done", step="done", metadata_json=json.dumps({"fields": [
                {"field": "title", "value": "Belegt", "evidence": quote, **evidence(quote)},
                {"field": "title", "value": "Wiederholt", "evidence": "doppelt", **evidence("doppelt")},
            ]}), outline_json=json.dumps({"headings": [
                {"level": 1, "quote": quote, "markdown_suggestion": "# " + quote, **evidence(quote)},
                {"level": 1, "quote": "Bruch\n\nAnfang", "markdown_suggestion": "# Geteilt",
                 **evidence("Bruch\n\nAnfang")},
            ]}), verification_json=json.dumps({"findings": [
                {"severity": "medium", "quote": quote, "reason": "Betrag prüfen", **evidence(quote)},
                {"severity": "high", "quote": "Anderer Text", "reason": "Passt nicht", **evidence(quote)},
            ]}),
        )
        db.add(job)
        db.commit()
        job_id = job.id
    response = admin.get(url + "?bereich=ki")
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    assert re.findall(r'data-law-pdf-page="(\d+)"', response.text) == ["3", "3", "3"]
    assert "Original-PDF · Dateiseite 3" in response.text
    original = admin.get(url + "/original")
    assert original.content == SCAN and original.headers["content-disposition"].startswith("attachment;")

    # A new analysis after any draft change is current, but the OCR mapping is stale.
    with SessionLocal() as db:
        draft = db.get(LawAiDraft, draft_id)
        draft.proposed_md += "\nNachtrag."
        db.get(LawAiAnalysis, job_id).source_sha256 = source_hash(draft.proposed_md)
        db.commit()
    edited = admin.get(url + "?bereich=ki")
    assert "Belegt" in edited.text and 'data-law-pdf-page=' not in edited.text


def test_pdf_page_import_requires_exact_and_complete_worker_mapping():
    function = routes_law_ai._pdf_markdown_ranges
    first = {"page": 1, "engine": "native-pdf", "text": "§", "markdown_range": [0, 1]}
    blank = {"page": 2, "engine": "tesseract", "text": "", "markdown_range": [3, 3]}
    last = {"page": 3, "engine": "tesseract", "text": "🧭", "markdown_range": [5, 6]}
    assert function([first, blank, last], "§\n\n\n\n🧭") == [[0, 1], [3, 3], [5, 6]]
    assert function([first, blank, last], "§\n\n\n\n🧭\n") == []
    assert function([first, blank, {**last, "page": 2}], "§\n\n\n\n🧭") == []
    assert function([first, blank, {**last, "markdown_range": [4, 5]}], "§\n\n\n\n🧭") == []
    assert function([first, blank, {**last, "text": "X"}], "§\n\n\n\n🧭") == []
    assert function([{**first, "markdown_range": [False, True]}], "§") == []
    assert function([{**first, "markdown_range": None}], "§") == []  # old worker

"""Live-Umfragen: anlegen, Fragen (Auswahl, Ja/Nein, Skala, Sterne, Schieberegler), Teilnahme per QR ohne Namen
(je Gerät eine änderbare Antwort), moderierter/freier Ablauf, Ergebnis sofort/nach Freigabe, Präsentationsmodus."""

import json
import re

import pytest
from sqlalchemy import delete, select

from app import live as lv
from app.db import LiveAnswer, LivePoll, LiveUpvote, SessionLocal

from conftest import client, csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


@pytest.fixture(autouse=True)
def module_on():
    settings(module_polls="1")
    with SessionLocal() as db:
        db.execute(delete(LivePoll))
        db.commit()
    yield


def make(c, pacing="moderated") -> tuple[int, str]:
    page = c.get("/votes")
    r = c.post("/votes/live/new", data={"csrf": csrf_of(page.text), "title": "Bürgerversammlung", "pacing": pacing})
    assert r.status_code == 303
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    edit = c.get(f"/votes/live/{pid}")
    token = csrf_of(edit.text)
    for data in ({"kind": "single", "title": "Lieblingsort?", "options": "Weiher\nSpielplatz\nKirche", "chart": "pie"},
                 {"kind": "scale", "title": "Wie zufrieden?", "min": "1", "max": "5", "low": "gar nicht", "high": "sehr",
                  "show_results": "release"},
                 {"kind": "slider", "title": "Budget in Tsd. €", "min": "0", "max": "200", "step": "10", "unit": "T€",
                  "chart": "number"},
                 {"kind": "multi", "title": "Was fehlt?", "options": "Bänke\nLicht\nBäume\nToiletten", "max_choices": "2"}):
        assert c.post(f"/votes/live/{pid}/fragen", data={"csrf": token, **data}).status_code == 303
    with SessionLocal() as db:
        return pid, db.get(LivePoll, pid).public_token


def answer(c, token, device, qid, value, header=True):
    return c.post(f"/l/{token}/answer", json={"question": qid, "value": value},
                  headers={"X-Live-Device": device} if header else {})


def join(token):
    c = client()
    page = c.get(f"/l/{token}")
    assert page.status_code == 200 and "ohne Namen" in page.text.replace("Ohne Namen", "ohne Namen")
    return c, c.cookies.get(lv.DEVICE_COOKIE)


def test_moderated_flow_device_answers_and_release():
    admin = login(*ADMIN)
    pid, token = make(admin)
    with SessionLocal() as db:
        qs = [q.id for q in db.get(LivePoll, pid).questions]
    c, dev = join(token)
    assert len(dev) == 32
    assert c.get(f"/l/{token}/state.json").json()["status"] == "draft"
    assert answer(c, token, dev, qs[0], {"o": "o1"}).status_code == 409          # noch nicht gestartet
    edit = admin.get(f"/votes/live/{pid}")
    admin.post(f"/votes/live/{pid}/status", data={"csrf": csrf_of(edit.text), "action": "open"})
    st = c.get(f"/l/{token}/state.json").json()
    assert st["status"] == "open" and [q["id"] for q in st["questions"]] == [qs[0]]   # moderiert: nur die aktuelle
    assert answer(c, token, dev, qs[0], {"o": "o1"}, header=False).status_code == 403  # fremde Seite ohne Kennung
    assert answer(c, token, dev, qs[1], {"n": 3}).status_code == 409                    # nicht aktiv
    r = answer(c, token, dev, qs[0], {"o": "o1"}).json()
    assert r["ok"] and r["questions"][0]["results"]["rows"][0]["count"] == 1           # Ergebnis sofort
    answer(c, token, dev, qs[0], {"o": "o2"})                                            # Antwort ändern
    c2, dev2 = join(token)
    answer(c2, token, dev2, qs[0], {"o": "o2"})
    with SessionLocal() as db:
        poll = db.get(LivePoll, pid)
        rows = lv.tally(db, poll.questions[0])["rows"]
        assert [r["count"] for r in rows] == [0, 2, 0]
        assert db.scalar(select(LiveAnswer.device).limit(1)) != dev                   # nur Hash gespeichert
    # weiter zur Skala (Ergebnis erst nach Freigabe)
    admin.post(f"/votes/live/{pid}/schritt", data={"csrf": csrf_of(edit.text), "dir": "next"})
    r = answer(c, token, dev, qs[1], {"n": 4}).json()
    assert r["ok"] and "results" not in r["questions"][0] and r["questions"][0]["answered"]
    assert answer(c, token, dev, qs[1], {"n": 9}).status_code == 400                    # außerhalb der Skala
    admin.post(f"/votes/live/{pid}/fragen/{qs[1]}/release", data={"csrf": csrf_of(edit.text)})
    st = c.get(f"/l/{token}/state.json").json()
    assert st["questions"][0]["results"]["stats"]["avg"] == 4
    # Sperren
    admin.post(f"/votes/live/{pid}/fragen/{qs[1]}/lock", data={"csrf": csrf_of(edit.text)})
    assert answer(c2, token, dev2, qs[1], {"n": 2}).status_code == 409


def test_free_pacing_multi_slider_and_presenter():
    admin = login(*ADMIN)
    pid, token = make(admin, pacing="free")
    edit = admin.get(f"/votes/live/{pid}")
    admin.post(f"/votes/live/{pid}/status", data={"csrf": csrf_of(edit.text), "action": "open"})
    c, dev = join(token)
    st = c.get(f"/l/{token}/state.json").json()
    assert len(st["questions"]) == 4                                                   # frei: alle Fragen
    multi, slider = st["questions"][3]["id"], st["questions"][2]["id"]
    assert answer(c, token, dev, multi, {"o": ["o1", "o2", "o3"]}).status_code == 400   # höchstens 2
    assert answer(c, token, dev, multi, {"o": ["o1", "o3"]}).json()["ok"]
    assert answer(c, token, dev, slider, {"n": 120}).json()["ok"]
    with SessionLocal() as db:
        poll = db.get(LivePoll, pid)
        res = lv.tally(db, poll.questions[2])
        assert res["stats"]["avg"] == 120 and res["stats"]["unit"] == "T€"
        assert [r["count"] for r in lv.tally(db, poll.questions[3])["rows"]] == [1, 0, 1, 0]
    present = admin.get(f"/votes/live/{pid}/praesentation")
    assert present.status_code == 200 and "lp-result" in present.text and "/l/" in present.text
    assert admin.get(f"/votes/live/{pid}/qr.svg").headers["content-type"].startswith("image/svg")
    staff = admin.get(f"/votes/live/{pid}/state.json").json()
    assert staff["participants"] == 1 and "results" in staff["questions"][1]          # Beamer sieht alles
    r = admin.post(f"/votes/live/{pid}/fragen/{multi}/chart", data={"csrf": csrf_of(edit.text), "chart": "donut"},
                   headers={"Accept": "application/json"})
    assert r.json()["questions"][3]["chart"] == "donut"
    # Übersicht und evidenzerhaltendes Archivieren
    assert "Live-Umfrage" in admin.get("/votes").text
    # fremde Personen sehen die Umfrage nicht
    assert client().get(f"/votes/live/{pid}", follow_redirects=False).status_code in (303, 404)
    admin.post(f"/votes/live/{pid}/loeschen", data={"csrf": csrf_of(edit.text)})
    with SessionLocal() as db:
        archived = db.get(LivePoll,pid)
        assert archived is not None and archived.archived_at and archived.status == "closed"
        assert db.scalar(select(LiveAnswer.id).where(LiveAnswer.poll_id == pid).limit(1)) is not None
    assert admin.get(f"/votes/live/{pid}").status_code == 200
    assert admin.post(f"/votes/live/{pid}/fragen/{multi}/reset", data={"csrf":csrf_of(edit.text)}).status_code == 409


def test_word_cloud_normalize_filter_moderate_export():
    admin = login(*ADMIN)
    page = admin.get("/votes")
    r = admin.post("/votes/live/new", data={"csrf": csrf_of(page.text), "title": "Ideen", "pacing": "free"})
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    edit = admin.get(f"/votes/live/{pid}")
    tok = csrf_of(edit.text)
    admin.post(f"/votes/live/{pid}/fragen", data={"csrf": tok, "kind": "words", "title": "Was fällt Ihnen ein?",
                                                  "max_words": "3", "filter": "1", "chart": "cloud"})
    admin.post(f"/votes/live/{pid}/status", data={"csrf": tok, "action": "open"})
    with SessionLocal() as db:
        poll = db.get(LivePoll, pid)
        qid, token = poll.questions[0].id, poll.public_token
    c1, d1 = join(token)
    c2, d2 = join(token)
    c3, d3 = join(token)
    assert answer(c1, token, d1, qid, {"w": ["Radweg", "Café", "Spielplatz", "Bank"]}).status_code == 400   # höchstens 3
    assert answer(c1, token, d1, qid, {"w": ["Radweg", " radweg ", "Café!"]}).json()["ok"]
    assert answer(c2, token, d2, qid, {"w": "radweg, Radwege; café"}).json()["ok"]
    assert answer(c3, token, d3, qid, {"w": ["Idiot"]}).json()["error"] == "Bitte einen anderen Begriff wählen."
    assert answer(c3, token, d3, qid, {"w": ["Bänke", "Scheiße"]}).json()["ok"]                   # Schimpfwort fällt weg
    with SessionLocal() as db:
        q = db.get(LivePoll, pid).questions[0]
        rows = lv.tally(db, q)["rows"]
        assert [(r["label"], r["count"]) for r in rows] == [("Café", 2), ("Radweg", 2), ("Bänke", 1), ("Radwege", 1)]
    # Moderation: Radwege → Radweg, Bänke ausblenden
    admin.post(f"/votes/live/{pid}/fragen/{qid}/woerter", data={"csrf": tok, "action": "merge", "key": "radwege", "into": "Radweg"})
    admin.post(f"/votes/live/{pid}/fragen/{qid}/woerter", data={"csrf": tok, "action": "hide", "key": "Bänke"})
    with SessionLocal() as db:
        q = db.get(LivePoll, pid).questions[0]
        assert [(r["label"], r["count"]) for r in lv.tally(db, q)["rows"]] == [("Radweg", 3), ("Café", 2)]
        assert {w["key"]: w["hidden"] for w in lv.raw_words(db, q)}["bänke"] is True
    edit = admin.get(f"/votes/live/{pid}")
    assert "Begriffe moderieren" in edit.text and "→ radweg" in edit.text
    csv = admin.get(f"/votes/live/{pid}/fragen/{qid}/export.csv")
    assert csv.text.startswith("﻿") and "Radweg;3;" in csv.text
    png = admin.get(f"/votes/live/{pid}/fragen/{qid}/wolke.png")
    assert png.headers["content-type"] == "image/png" and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    st = c1.get(f"/l/{token}/state.json").json()
    assert st["questions"][0]["mine"] == {"w": ["Radweg", "Café"]} and st["questions"][0]["results"]["rows"][0]["label"] == "Radweg"


def test_wall_and_qa_with_approval_upvotes_and_moderation():
    admin = login(*ADMIN)
    page = admin.get("/votes")
    r = admin.post("/votes/live/new", data={"csrf": csrf_of(page.text), "title": "Podium", "pacing": "free"})
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    tok = csrf_of(admin.get(f"/votes/live/{pid}").text)
    admin.post(f"/votes/live/{pid}/fragen", data={"csrf": tok, "kind": "open", "title": "Ihre Wünsche", "max_entries": "2",
                                                  "filter": "1"})
    admin.post(f"/votes/live/{pid}/fragen", data={"csrf": tok, "kind": "qa", "title": "Fragen an den Bürgermeister",
                                                  "approve": "1", "filter": "1"})
    admin.post(f"/votes/live/{pid}/status", data={"csrf": tok, "action": "open"})
    with SessionLocal() as db:
        poll = db.get(LivePoll, pid)
        wall, qa, token = poll.questions[0].id, poll.questions[1].id, poll.public_token
    c1, d1 = join(token)
    c2, d2 = join(token)
    # Pinnwand: ohne Freigabe sofort sichtbar, höchstens 2 je Person, keine Dubletten, Filter
    assert answer(c1, token, d1, wall, {"t": "Mehr Bänke am Weiher"}).json()["ok"]
    assert answer(c1, token, d1, wall, {"t": "mehr bänke am weiher"}).json()["error"].startswith("Diesen Beitrag")
    assert "beleidigende" in answer(c1, token, d1, wall, {"t": "Der Rat ist ein Idiot"}).json()["error"]
    assert answer(c1, token, d1, wall, {"t": "Öffentliches WLAN"}).json()["ok"]
    assert "Höchstens 2" in answer(c1, token, d1, wall, {"t": "Noch was"}).json()["error"]
    st = c2.get(f"/l/{token}/state.json").json()
    assert [e["text"] for e in st["questions"][0]["entries"]] == ["Öffentliches WLAN", "Mehr Bänke am Weiher"]
    # Q&A: erst nach Freigabe für andere sichtbar
    r = answer(c1, token, d1, qa, {"t": "Wann kommt der Radweg?"}).json()
    own = r["questions"][1]["entries"]
    assert own[0]["mine"] and not own[0]["approved"]
    assert c2.get(f"/l/{token}/state.json").json()["questions"][1]["entries"] == []
    answer(c2, token, d2, qa, {"t": "Was kostet das neue Bürgerhaus?"})
    with SessionLocal() as db:
        ids = {json.loads(a.value_json)["t"]: a.id for a in db.scalars(select(LiveAnswer).where(LiveAnswer.question_id == qa))}
    edit = admin.get(f"/votes/live/{pid}")
    assert "2 warten auf Freigabe" in edit.text
    for t in ids.values():
        admin.post(f"/votes/live/{pid}/beitraege/{t}/approve", data={"csrf": tok})
    # Upvotes: je Gerät einmal, eigene nicht, Umschalten nimmt zurück
    up = lambda c, d, aid: c.post(f"/l/{token}/upvote", json={"question": qa, "answer": aid}, headers={"X-Live-Device": d})
    assert up(c2, d2, ids["Wann kommt der Radweg?"]).json()["ok"]
    assert up(c2, d2, ids["Was kostet das neue Bürgerhaus?"]).json()["error"].startswith("Eigene")
    c3, d3 = join(token)
    up(c3, d3, ids["Wann kommt der Radweg?"])
    up(c3, d3, ids["Was kostet das neue Bürgerhaus?"])
    up(c3, d3, ids["Was kostet das neue Bürgerhaus?"])                      # zurückgenommen
    entries = c3.get(f"/l/{token}/state.json").json()["questions"][1]["entries"]
    assert [(e["text"], e["upvotes"]) for e in entries] == [("Wann kommt der Radweg?", 2), ("Was kostet das neue Bürgerhaus?", 0)]
    # beantwortet → ans Ende, ausblenden → für alle weg
    admin.post(f"/votes/live/{pid}/beitraege/{ids['Wann kommt der Radweg?']}/answered", data={"csrf": tok})
    admin.post(f"/votes/live/{pid}/beitraege/{ids['Was kostet das neue Bürgerhaus?']}/hide", data={"csrf": tok})
    entries = c3.get(f"/l/{token}/state.json").json()["questions"][1]["entries"]
    assert [(e["text"], e["answered"]) for e in entries] == [("Wann kommt der Radweg?", True)]
    csv = admin.get(f"/votes/live/{pid}/fragen/{qa}/export.csv").text
    assert "Wann kommt der Radweg?;2;beantwortet" in csv and "ausgeblendet" in csv


def test_copy_used_live_poll_and_print_report():
    owner = login(*ADMIN)
    pid, token = make(owner, pacing="free")
    base = f"/votes/live/{pid}"
    csrf = csrf_of(owner.get(base).text)
    for question in (
        {"kind": "words", "title": "Ideensammlung", "max_words": "4", "filter": "1", "chart": "table"},
        {"kind": "qa", "title": "Fragen ans Podium", "max_entries": "7", "approve": "1"},
        {"kind": "quiz", "title": "Quiz zum Schluss", "options": "Rot\nBlau", "correct": "2",
         "points": "5", "nickname": "1", "seconds": "300"},
    ):
        assert owner.post(base + "/fragen", data={"csrf": csrf, **question}).status_code == 303
    assert owner.post(base + "/status", data={"csrf": csrf, "action": "open"}).status_code == 303
    with SessionLocal() as db:
        selection, _, _, _, words, qa, quiz = [q.id for q in db.get(LivePoll, pid).questions]
    visitor, device = join(token)
    assert answer(visitor, token, device, selection, {"o": "o1"}).json()["ok"]
    assert answer(visitor, token, device, words, {"w": ["Spielplatz", "Radweg"]}).json()["ok"]
    assert answer(visitor, token, device, qa, {"t": "<b>Ist das vertraulich?</b>"}).json()["ok"]
    assert visitor.post(f"/l/{token}/answer", json={"question": quiz, "value": {"o": ["o2"]},
                        "nickname": "Nur-in-der-Rangliste"}, headers={"X-Live-Device": device}).json()["ok"]
    assert owner.post(f"{base}/fragen/{words}/woerter",
                      data={"csrf": csrf, "action": "hide", "key": "Radweg"}).status_code == 303
    assert owner.post(f"{base}/fragen/{quiz}/release", data={"csrf": csrf}).status_code == 303
    assert owner.post(base + "/loeschen", data={"csrf": csrf}).status_code == 303

    results = owner.get(base + "?tab=results")
    assert "Gesamtbericht öffnen" in results.text and "Als neuen Entwurf kopieren" in results.text
    report = owner.get(base + "/bericht")
    assert report.status_code == 200 and report.headers["cache-control"] == "private, no-store"
    assert "Archiviert" in report.text and "4 insgesamt" in report.text
    assert "ausgeblendet" in report.text and "wartet auf Freigabe" in report.text
    assert "&lt;b&gt;Ist das vertraulich?&lt;/b&gt;" in report.text
    assert "Spielplatz" in report.text and "Quiz zum Schluss" in report.text
    assert lv.device_hash(device) not in report.text and device not in report.text
    assert "Nur-in-der-Rangliste" not in report.text and token not in report.text
    assert visitor.get(base + "/bericht").status_code != 200
    assert owner.post(base + "/kopieren").status_code in (400, 403)

    copied = owner.post(base + "/kopieren", data={"csrf": csrf})
    assert copied.status_code == 303
    copy_base = copied.headers["location"].split("?")[0]
    assert copy_base != base
    with SessionLocal() as db:
        original = db.get(LivePoll, pid)
        copy = db.get(LivePoll, int(copy_base.rsplit("/", 1)[1]))
        assert copy.title.endswith(" (Kopie)") and copy.public_token != token
        assert copy.status == "draft" and not any((copy.current_id, copy.archived_at, copy.used_at, copy.opened_at))
        assert copy.pacing == original.pacing and copy.description == original.description
        assert [(q.kind, q.title, q.position, q.chart, q.show_results, q.options_json) for q in copy.questions] == [
            (q.kind, q.title, q.position, q.chart, q.show_results, q.options_json) for q in original.questions
        ]
        assert all(not q.released and not q.locked for q in copy.questions)
        assert lv.settings(copy.questions[4])["max_words"] == 4 and lv.settings(copy.questions[4])["hidden"] == []
        assert lv.settings(copy.questions[5])["approve"] and lv.settings(copy.questions[5])["max_entries"] == 7
        assert lv.settings(copy.questions[6])["points"] == 5 and not lv.settings(copy.questions[6]).get("started")
        assert not db.scalars(select(LiveAnswer).where(LiveAnswer.poll_id == copy.id)).all()
        assert len(db.scalars(select(LiveAnswer).where(LiveAnswer.poll_id == original.id)).all()) == 4
        copy_token = copy.public_token
    assert owner.post(copy_base + "/status", data={"csrf": csrf, "action": "open"}).status_code == 303
    assert visitor.get(f"/l/{copy_token}/state.json").json()["status"] == "open"
    assert visitor.get(f"/l/{token}/state.json").json()["status"] != "open"


def test_reset_closed_round_preserves_definition_and_blocks_old_participant_writes():
    admin = login(*ADMIN)
    pid, token = make(admin, pacing="free")
    path = f"/votes/live/{pid}"
    csrf = csrf_of(admin.get(path).text)
    for question in (
        {"kind": "words", "title": "Ideensammlung", "max_words": "4", "filter": "1"},
        {"kind": "qa", "title": "Fragen ans Podium", "max_entries": "7", "approve": "1"},
        {"kind": "quiz", "title": "Wissen", "options": "Rot\nBlau", "correct": "2", "seconds": "300"},
    ):
        assert admin.post(path + "/fragen", data={"csrf": csrf, **question}).status_code == 303
    with SessionLocal() as db:
        qs = db.get(LivePoll, pid).questions
        first, words, qa, quiz = qs[0].id, qs[-3].id, qs[-2].id, qs[-1].id
    act = lambda action: admin.post(path + "/status", data={"csrf": csrf, "action": action})
    assert act("open").status_code == 303
    reset = path + "/neue-runde"
    assert admin.get(reset).status_code == 409
    c, device = join(token)
    supporter, supporter_id = join(token)
    assert answer(c, token, device, first, {"o": "o1"}).json()["ok"]
    assert answer(c, token, device, words, {"w": ["Spielplatz"]}).json()["ok"]
    assert answer(c, token, device, qa, {"t": "Was kostet die Sanierung?"}).json()["ok"]
    assert answer(c, token, device, quiz, {"o": ["o2"]}).json()["ok"]
    assert admin.post(f"{path}/fragen/{words}/woerter",
                      data={"csrf": csrf, "action": "hide", "key": "Spielplatz"}).status_code == 303
    assert admin.post(f"{path}/fragen/{quiz}/release", data={"csrf": csrf}).status_code == 303
    with SessionLocal() as db:
        aid = db.scalar(select(LiveAnswer.id).where(LiveAnswer.question_id == qa))
    assert admin.post(f"{path}/beitraege/{aid}/approve", data={"csrf": csrf}).status_code == 303
    assert supporter.post(f"/l/{token}/upvote", json={"question": qa, "answer": aid},
                          headers={"X-Live-Device": supporter_id}).json()["ok"]
    assert act("close").status_code == 303
    assert "Beendet" in admin.get(path + "/bericht").text
    assert c.get(reset).status_code != 200

    preview = admin.get(reset)
    assert preview.status_code == 200 and ">4</dd>" in preview.text and ">1</dd>" in preview.text
    confirm_of = lambda page: re.search(r'name="confirmation" value="([^"]+)"', page.text)[1]
    form = {"csrf": csrf, "confirmation": confirm_of(preview)}
    assert admin.post(reset, data=form).status_code == 422
    assert admin.post(reset, data={"confirmation": form["confirmation"], "confirm": "1"}).status_code in (400, 403)

    # Reopen and close invalidates a preview even if the answer count is still the same.
    assert act("open").status_code == 303
    assert act("close").status_code == 303
    stale = admin.post(reset, data={**form, "confirm": "1"})
    assert stale.status_code == 409 and ">4</dd>" in stale.text
    done = admin.post(reset, data={"csrf": csrf, "confirmation": confirm_of(stale), "confirm": "1"})
    assert done.status_code == 303 and done.headers["location"].endswith("?tab=moderate")
    with SessionLocal() as db:
        poll = db.get(LivePoll, pid)
        assert poll.public_token == token and poll.status == "draft" and poll.round_number == 2
        assert poll.current_id == first and not poll.opened_at and not poll.closed_at and poll.used_at
        assert all(not q.locked and not q.released for q in poll.questions)
        qs = {q.id: q for q in poll.questions}
        assert lv.settings(qs[words])["max_words"] == 4 and lv.settings(qs[words])["hidden"] == []
        assert lv.settings(qs[qa])["approve"] and lv.settings(qs[qa])["max_entries"] == 7
        assert lv.settings(qs[quiz])["correct"] and not lv.settings(qs[quiz]).get("started")
        assert not db.scalars(select(LiveAnswer).where(LiveAnswer.poll_id == pid)).all()
        assert not db.scalars(select(LiveUpvote).where(LiveUpvote.answer_id == aid)).all()
    assert admin.post(reset, data={**form, "confirm": "1"}).status_code == 409
    assert act("open").status_code == 303
    state = c.get(f"/l/{token}/state.json").json()
    assert state["round"] == 2 and state["participants"] == 0
    assert answer(c, token, device, first, {"o": "o1"}).status_code == 409
    assert supporter.post(f"/l/{token}/upvote", json={"question": qa, "answer": aid, "round": 1},
                          headers={"X-Live-Device": supporter_id}).status_code == 409
    assert c.post(f"/l/{token}/answer", json={"question": first, "value": {"o": "o1"}, "round": 2},
                  headers={"X-Live-Device": device}).json()["ok"]


def test_live_round_migration_keeps_legacy_run(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text
    from app import db as database

    legacy = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    try:
        database.Base.metadata.create_all(legacy)
        with legacy.begin() as conn:
            conn.execute(text("ALTER TABLE live_polls DROP COLUMN round_number"))
            conn.execute(text("ALTER TABLE live_polls DROP COLUMN closed_at"))
            conn.execute(text(
                "INSERT INTO live_polls (id, title, description, public_token, pacing, status, opened_at, "
                "created_at, updated_at) VALUES "
                "(1, 'Altbestand', '', 'legacy-live-token', 'moderated', 'open', "
                "'2026-01-02 09:00:00', '2026-01-01 09:00:00', '2026-01-02 09:00:00')"
            ))
        monkeypatch.setattr(database, "engine", legacy)
        database._migrate()
        database._migrate()
        with legacy.connect() as conn:
            assert conn.execute(text(
                "SELECT round_number, closed_at, status, public_token FROM live_polls WHERE id = 1"
            )).one() == (1, None, "open", "legacy-live-token")
    finally:
        legacy.dispose()

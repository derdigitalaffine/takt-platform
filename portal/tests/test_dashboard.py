"""Übersicht nach der Anmeldung: Handlungsbedarf, Heute, Schnellaktionen und neue Kacheln."""

from sqlalchemy import delete, select

from app import home
from app.db import Meeting, SessionLocal, ShortLink, User, utcnow

from conftest import csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


def _admin_id() -> int:
    with SessionLocal() as db:
        return db.scalar(select(User.id).where(User.email == ADMIN[0]))


def test_today_quick_actions_and_new_tiles():
    settings(module_laws="1", module_shortlinks="1", module_polls="1", module_forms="1")
    uid = _admin_id()
    with SessionLocal() as db:
        db.execute(delete(Meeting).where(Meeting.room == "dash-heute"))
        db.execute(delete(ShortLink).where(ShortLink.code == "dash-top"))
        db.add(Meeting(owner_id=uid, title="Abstimmung Haushalt", room="dash-heute", starts_at=utcnow()))
        db.add(ShortLink(code="dash-top", target_url="https://example.org", title="Top-Link", owner_id=uid, visit_count=42))
        u = db.get(User, uid)
        u.dashboard_json = ""
        u.nav_json = '{"fav": ["recht"], "hidden": []}'
        db.commit()
    c = login(*ADMIN)
    html = c.get("/").text
    assert "Handlungsbedarf" in html and 'id="dash-today"' in html
    assert '/static/home-modern.css' in html
    assert 'class="dashboard-page"' in html and 'id="dash-title"' in html
    assert 'class="workspace-head" aria-labelledby="dash-title"' in html
    assert '/static/workspace-heading.css' in html
    assert 'class="dash-intro"' not in html
    assert html.index('</header>') < html.index('class="dash-intro-metrics"')
    assert 'class="dash-intro-metrics"' in html
    assert 'dash-metric' in html and 'dash-section-heading' in html
    assert 'dash-feature-card dash-needs-card' in html and 'dash-feature-card dash-agenda-card' in html
    assert 'class="card h-100 dash-module-card"' in html
    assert 'class="dash-tile-icon"' in html
    assert 'id="dash-edit"' in html and 'id="dash-tiles"' in html

    today = html[html.index('id="dash-today-title"'):html.index('id="dash-help"')]
    assert "Abstimmung Haushalt" in today and "/meetings/" in today
    quick = html[html.index('aria-label="Schnellaktionen"'):html.index('id="dash-today"')]
    assert "Meeting starten" in quick and "Besprechung planen" in quick and "Profil" not in quick
    for key in ("favorites", "laws", "shortlinks", "votes"):
        assert f'data-key="{key}"' in html
    assert 'data-key="quick"' not in html                        # Schnellzugriff steht jetzt oben
    fav = html[html.index('data-key="favorites"'):html.index('data-key="favorites"') + 1500]
    assert 'href="/recht"' in fav
    assert "/s/dash-top" in html and ">42<" in html
    # Kachel ausblenden bleibt wie bisher möglich
    r = c.post("/dashboard/layout", data={"csrf": csrf_of(html), "order": "laws,favorites", "hidden": "shortlinks"})
    assert r.json()["ok"]
    html = c.get("/").text
    assert html.index('data-key="laws"') < html.index('data-key="favorites"')
    tile = html[html.index('data-key="shortlinks"'):html.index('data-key="shortlinks"') + 2000]
    assert "Ausgeblendet." in tile


def test_actions_sorted_by_urgency():
    with SessionLocal() as db:
        user = db.get(User, _admin_id())
        top, cache = home.overview(db, user, {"forms", "polls"})
    levels = [a["level"] for a in top["actions"]]
    order = {"danger": 0, "warning": 1, "primary": 2, "secondary": 3}
    assert levels == sorted(levels, key=order.get)
    assert "inbox" in cache                                       # Daten werden für die Kacheln wiederverwendet


def test_application_dashboard_counts_all_visible_open_cases(db, monkeypatch):
    from datetime import timedelta
    from app import applications
    from app.db import Form, FormResponse

    now = utcnow()
    user = db.get(User, _admin_id())
    form = Form(title="Dashboard count regression", kind="application", owner_id=user.id)
    db.add(form)
    db.flush()
    cases = [
        FormResponse(form_id=form.id, ref_no=f"DASH-{i}", status="query" if i < 3 else "received",
                     created_at=now - timedelta(minutes=i), due_at=now - timedelta(days=1) if i < 4 else None)
        for i in range(9)
    ]
    closed = FormResponse(form_id=form.id, ref_no="DASH-CLOSED", status="received", closed_at=now)
    db.add_all(cases + [closed])
    db.flush()
    # Restrict the fixture to this form while retaining the real inbox query.
    real_query = applications.inbox_query
    monkeypatch.setattr(applications, "inbox_query",
                        lambda session, person: real_query(session, person).where(FormResponse.form_id == form.id))
    result = home._applications(db, user)
    assert result["open"] == 9
    assert result["overdue"] == 4
    assert result["query"] == 3
    assert result["new"] == 6
    assert [row.id for row in result["items"]] == [row.id for row in cases[:5]]
    db.rollback()


def test_dashboard_reuses_poll_overview_cache(db, monkeypatch):
    from types import SimpleNamespace
    user = SimpleNamespace(can=lambda permission: False, dashboard_json='{"hidden":["absence","favorites"]}')
    data = {"items": [], "todo": [object()]}
    def unexpected(*args):
        raise AssertionError("Poll data must not be loaded again")
    monkeypatch.setattr(home, "_polls", unexpected)
    tiles = home.tiles(db, user, {"polls"}, cache={"polls": data})
    assert next(tile for tile in tiles if tile["key"] == "polls")["data"] is data



def test_dashboard_and_task_list_reuse_authorized_count_on_cold_navigation_cache(monkeypatch):
    from app import main, task_overview

    settings(module_tasks="1")
    admin = login(*ADMIN)
    collect = task_overview.collect
    calls = []

    def spy(*args, **kwargs):
        calls.append(args[1].id)
        result = collect(*args, **kwargs)
        result["count"] = 37
        return result

    monkeypatch.setattr(task_overview, "collect", spy)
    for path in ["/", "/tasks?q=nonexistent", "/tasks?view=calendar"]:
        main._badge_cache.clear()
        calls.clear()
        response = admin.get(path)
        assert response.status_code == 200
        assert calls == [_admin_id()], path
        assert "37 offene Aufgaben" in response.text, path

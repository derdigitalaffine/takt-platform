"""Tasks only calculate the auxiliary layout for its displayed mode."""

from datetime import date, datetime

from app.task_overview import planning_context


def test_list_does_not_read_work_to_prepare_hidden_planning_views():
    assert planning_context(None, "list", None) == {}


def test_calendar_and_timeline_have_disjoint_projection_data():
    due = datetime(2030, 5, 23, 12)
    dated = {"due": due, "href": "/aufgaben/1"}
    undated = {"due": None, "href": "/aufgaben/2"}
    work = {"now": due, "ready": [dated, undated], "pool": [dated], "waiting": []}
    calendar = planning_context(work, "calendar", {"period": "week"})
    assert len(calendar["calendar_days"]) == 7
    thursday = calendar["calendar_days"][3]
    assert thursday["day"] == date(2030, 5, 23) and thursday["today"]
    assert thursday["items"] == [dated]
    assert calendar["undated"] == [undated] and "timeline" not in calendar

    timeline = planning_context(work, "timeline", {"period": "week"})
    assert [row["item"] for row in timeline["timeline"]] == [dated, undated]
    assert timeline["timeline"][1]["width"] == 0
    assert "calendar_days" not in timeline

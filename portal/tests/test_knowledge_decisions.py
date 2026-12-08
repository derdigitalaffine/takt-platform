"""Interview-confirmed routing must not invent or silently retain a path."""

from xml.etree import ElementTree as ET

import pytest

from app import knowledge_decisions as routing
from app import knowledge_interview as flow
from app.knowledge_bpmn import BPMN, BPMNDI, render_bpmn
from app.knowledge_bpmn_preview import render_bpmn_svg


def base():
    state = flow.initial()
    state["steps"] = [{"action": "Unterlagen prüfen", "executor": "Poststelle"},
                      {"action": "Antrag registrieren", "executor": "Fachstelle"},
                      {"action": "Fehlende Unterlagen nachfordern", "executor": "Poststelle"}]
    state["steps_closed"] = True
    return state


def test_confirmed_decision_creates_xor_and_labeled_real_edges():
    state = base()
    state["decisions"]["0"] = routing.define(state, 0, "Unterlagen vollständig?",
                                             "Vollständig", 1, "Unterlagen fehlen", 2)
    state["continuations"]["1"] = routing.define_next(state, 1, "end")
    state["decisions"]["2"] = routing.define(state, 2, "Nachreichung erfolgt?",
                                             "Nachgereicht", 0, "Frist abgelaufen", "end")
    assert not routing.problems(state)
    xml = render_bpmn("Antrag", state)
    root = ET.fromstring(xml)
    ns = {"b": BPMN, "d": BPMNDI}
    split = root.find(".//b:exclusiveGateway[@id='Gateway_1']", ns)
    assert split.get("gatewayDirection") == "Diverging"
    edges = root.findall(".//b:sequenceFlow[@sourceRef='Gateway_1']", ns)
    assert {(e.get("name"), e.get("targetRef")) for e in edges} == {
        ("Vollständig", "Task_2"), ("Unterlagen fehlen", "Task_3")}
    loop = root.find(".//b:sequenceFlow[@sourceRef='Gateway_3'][@targetRef='Task_1']", ns)
    assert loop is not None
    assert root.find(".//b:sequenceFlow[@sourceRef='Task_2'][@targetRef='EndEvent_1']", ns) is not None
    assert root.find(".//b:sequenceFlow[@sourceRef='Task_2'][@targetRef='Task_3']", ns) is None
    assert root.find(f".//d:BPMNEdge[@bpmnElement='{loop.get('id')}']/d:BPMNLabel", ns) is not None
    assert b"<polygon" in render_bpmn_svg(xml)
    assert "Vollständig".encode() in render_bpmn_svg(xml)
    assert "Bestätigte Entscheidungen" in flow.markdown(state)


def test_hint_and_conflicted_target_never_become_routes():
    state = base()
    hint = "Sind die Unterlagen nicht vollständig, werden sie nachgefordert."
    question = {"id": "step.0.action"}
    assert not flow.add_decision_hint(state, {"decision_hint": "Nicht im Gespräch."}, hint, question)
    assert flow.add_decision_hint(state, {"decision_hint": hint}, hint, question)
    assert b"exclusiveGateway" not in render_bpmn("Antrag", state)
    assert any(g["id"] == "decision.0" for g in flow.gaps(state))
    with pytest.raises(ValueError):
        routing.define(state, 0, "Wohin?", "Ja", 2, "Nein", 2)
    state["decisions"]["0"] = routing.define(state, 0, "Wohin?", "Ja", 1, "Nein", 2)
    state["conflicts"]["step.2.action"] = "Prüfung wiederholen"
    assert routing.effective(state) == {}
    assert b"exclusiveGateway" not in render_bpmn("Antrag", state)


def test_graph_review_reports_unreachable_and_no_end_paths():
    state = base()
    state["decisions"]["0"] = routing.define(state, 0, "Wohin?", "A", 0, "B", 2)
    state["decisions"]["2"] = routing.define(state, 2, "Wohin?", "A", 0, "B", 2)
    assert {problem[0] for problem in routing.problems(state)} == {"routing.unreachable", "routing.no_exit"}

"""Interoperable, evidence-led BPMN output for process interviews."""
from xml.etree import ElementTree as ET

from app.knowledge_bpmn import BPMN, BPMNDI, DC, DI, render_bpmn

NS = {"m": BPMN, "d": BPMNDI, "dc": DC, "di": DI}


def test_bpmn_has_ordered_flow_lanes_and_complete_diagram_geometry():
    state = {
        "facts": {"trigger": "Antrag eingehen", "owner": "Amtsleitung",
                  "result": "Bescheid zustellen", "exceptions": "Bei fehlender Anlage Rückfrage stellen"},
        "steps": [
            {"action": "Antrag erfassen", "executor": "Poststelle", "responsible": "Teamleitung",
             "handoff": "Akte an die Sachbearbeitung", "approval": "Keine Freigabe erforderlich"},
            {"action": "Antrag prüfen", "executor": "Sachbearbeitung", "approval": "Amtsleitung"},
        ],
        "steps_closed": True,
    }
    xml = render_bpmn("Antrag bearbeiten", state)
    assert xml == render_bpmn("Antrag bearbeiten", state)
    root = ET.fromstring(xml)
    process = root.find("m:process", NS)
    assert process.attrib == {"id": "Process_Interview", "name": "Antrag bearbeiten", "isExecutable": "false"}
    assert [(f.get("sourceRef"), f.get("targetRef")) for f in process.findall("m:sequenceFlow", NS)] == [
        ("StartEvent_1", "Task_1"), ("Task_1", "Task_2"), ("Task_2", "EndEvent_1"),
    ]
    assert [(lane.get("name"), [ref.text for ref in lane.findall("m:flowNodeRef", NS)])
            for lane in process.findall("m:laneSet/m:lane", NS)] == [
        ("Ereignisse / Ausführung offen", ["StartEvent_1", "EndEvent_1"]),
        ("Poststelle", ["Task_1"]), ("Sachbearbeitung", ["Task_2"]),
    ]
    assert "Fachliche Zuständigkeit: Teamleitung" in process.find("m:task/m:documentation", NS).text
    annotations = [a.text for a in process.findall("m:textAnnotation/m:text", NS)]
    assert any("Bei fehlender Anlage Rückfrage stellen" in line for line in annotations)
    assert any("Zuständigkeit offen" in line for line in annotations)
    assert not any(e.tag.rsplit("}", 1)[-1].endswith("Gateway") for e in process)
    plane = root.find("d:BPMNDiagram/d:BPMNPlane", NS)
    assert plane.get("bpmnElement") == process.get("id")
    nodes = set().union(*(set(e.get("id") for e in process.findall(f"m:{t}", NS))
                          for t in ("startEvent", "endEvent", "task", "textAnnotation")))
    nodes.update(e.get("id") for e in process.findall("m:laneSet/m:lane", NS))
    shapes = {e.get("bpmnElement"): e for e in plane.findall("d:BPMNShape", NS)}
    assert set(shapes) == nodes
    assert all(float(e.find("dc:Bounds", NS).get("width")) > 0 for e in shapes.values())
    edges = {e.get("bpmnElement"): e for e in plane.findall("d:BPMNEdge", NS)}
    assert set(edges) == {e.get("id") for e in process if e.tag in {f"{{{BPMN}}}sequenceFlow", f"{{{BPMN}}}association"}}
    assert all(len(e.findall("di:waypoint", NS)) >= 2 for e in edges.values())


def test_unresolved_fields_and_missing_steps_are_not_asserted_and_xml_is_escaped():
    state = {
        "facts": {"trigger": "Eingang A&B", "owner": "Alte Leitung"},
        "steps": [
            {"action": "Alte Tätigkeit", "executor": "Vertrauliche Zuordnung"},
            {"action": 'Prüfen <B> & "ablegen" \x01', "executor": "Bürgerbüro"},
            {},
        ],
        "conflicts": {"general.owner": "Neue Leitung", "step.0.action": "Neue Tätigkeit",
                      "step.0.executor": "Alternative"},
        "steps_closed": False,
    }
    xml = render_bpmn('A & "B"\x00', state)
    text = xml.decode()
    assert "&amp;" in text and "&lt;B&gt;" in text and "&quot;" in text
    assert all(value not in text for value in ("Alte Tätigkeit", "Alte Leitung", "Neue Tätigkeit",
                                              "Neue Leitung", "Vertrauliche Zuordnung", "\x01"))
    root = ET.fromstring(xml)
    assert root.find("m:process", NS).get("name") == 'A & "B"'
    tasks = {e.get("id"): e.get("name") for e in root.findall(".//m:task", NS)}
    assert tasks == {
        "Task_1": "Schritt 1: Tätigkeit widersprüchlich",
        "Task_2": 'Prüfen <B> & "ablegen"',
        "Task_3": "Schritt 3: Tätigkeit offen",
        "Task_UnconfirmedSequence": "Weitere Schritte offen",
    }
    assert root.find(".//m:endEvent", NS).get("name") == "Ergebnis offen"
    assert "Ausführung widersprüchlich" in root.find(".//m:textAnnotation[@id='Annotation_Task_1']/m:text", NS).text

"""Generate a non-executable BPMN 2.0 diagram from validated interview data.

The ordered interview is the only source of control flow. Open or contested
fields remain visible gaps; free-text exceptions are documentation, not routes.
"""
import re
from xml.etree import ElementTree as ET

BPMN = "http://www.omg.org/spec/BPMN/20100524/MODEL"
BPMNDI = "http://www.omg.org/spec/BPMN/20100524/DI"
DC = "http://www.omg.org/spec/DD/20100524/DC"
DI = "http://www.omg.org/spec/DD/20100524/DI"

for _prefix, _uri in (("bpmn", BPMN), ("bpmndi", BPMNDI), ("dc", DC), ("di", DI)):
    ET.register_namespace(_prefix, _uri)

_XML_INVALID = re.compile(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


def _text(value):
    return _XML_INVALID.sub("", value).strip() if isinstance(value, str) else ""


def _tag(ns, tag):
    return f"{{{ns}}}{tag}"


def _add(parent, ns, tag, body=None, **attrs):
    child = ET.SubElement(parent, _tag(ns, tag), {k: str(v) for k, v in attrs.items()})
    child.text = body
    return child


def _brief(value, limit=72):
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def render_bpmn(title: str, state: dict) -> bytes:
    """Return UTF-8 BPMN XML, including lane, element and edge geometry."""
    name = _text(title) or "Prozessentwurf"
    facts = state.get("facts", {})
    steps = state.get("steps", ())
    conflicts = state.get("conflicts", {})

    def field(values, origin, key):
        current = _text(values.get(key))
        if f"{origin}.{key}" in conflicts:
            return "", "widersprüchlich"
        return current, "" if current else "offen"

    def note(values, origin, key, label):
        value, gap = field(values, origin, key)
        return f"{label}: {value or gap}"

    trigger, trigger_gap = field(facts, "general", "trigger")
    result, result_gap = field(facts, "general", "result")
    flow_nodes = [{
        "id": "StartEvent_1", "tag": "startEvent", "title": _brief(trigger) if trigger else f"Auslöser {trigger_gap}",
        "details": note(facts, "general", "trigger", "Auslöser"), "role": "",
    }]
    for i, step in enumerate(steps):
        origin = f"step.{i}"
        action, action_gap = field(step, origin, "action")
        role, _ = field(step, origin, "executor")
        flow_nodes.append({
            "id": f"Task_{i + 1}", "tag": "task",
            "title": _brief(action) if action else f"Schritt {i + 1}: Tätigkeit {action_gap}",
            "details": "\n".join(note(step, origin, key, label) for key, label in (
                ("action", "Tätigkeit"), ("executor", "Ausführung"), ("responsible", "Fachliche Zuständigkeit"),
                ("approval", "Freigabe"), ("handoff", "Übergabe"),
            )), "role": role,
            "gaps": [
                f"{label} {gap}"
                for key, label in (("executor", "Ausführung"), ("responsible", "Zuständigkeit"),
                                   ("approval", "Freigabe"), ("handoff", "Übergabe"))
                if (gap := field(step, origin, key)[1])
            ],
        })
    if not steps:
        flow_nodes.append({"id": "Task_1", "tag": "task", "title": "Tätigkeit offen",
                           "details": "Es wurde noch keine Tätigkeit erfasst.", "role": ""})
    if not state.get("steps_closed"):
        flow_nodes.append({"id": "Task_UnconfirmedSequence", "tag": "task", "title": "Weitere Schritte offen",
                           "details": "Die Vollständigkeit des Ablaufs wurde nicht bestätigt.", "role": ""})
    flow_nodes.append({
        "id": "EndEvent_1", "tag": "endEvent", "title": _brief(result) if result else f"Ergebnis {result_gap}",
        "details": note(facts, "general", "result", "Ergebnis"), "role": "",
    })

    process_id = "Process_Interview"
    definitions = ET.Element(_tag(BPMN, "definitions"), {
        "id": "Definitions_Interview", "targetNamespace": "urn:takt:knowledge:interview",
    })
    process = _add(definitions, BPMN, "process", id=process_id, name=name, isExecutable="false")
    general_notes = "\n".join(note(facts, "general", key, label) for key, label in (
        ("trigger", "Auslöser"), ("owner", "Prozessverantwortung"), ("result", "Ergebnis"),
        ("exceptions", "Ausnahmen (kein bestätigter eigener Pfad)"),
    ))
    _add(process, BPMN, "documentation", general_notes)

    roles = list(dict.fromkeys(node["role"] for node in flow_nodes if node["role"]))
    # The unassigned lane also houses events, for which the interview
    # does not assert an actor.
    if roles:
        roles.insert(0, "")
        lane_set = _add(process, BPMN, "laneSet", id="LaneSet_1")
        for i, role in enumerate(roles):
            lane = _add(lane_set, BPMN, "lane", id=f"Lane_{i + 1}",
                        name=role or "Ereignisse / Ausführung offen")
            for node in flow_nodes:
                if node["role"] == role:
                    _add(lane, BPMN, "flowNodeRef", node["id"])

    flows = []
    for i, node in enumerate(flow_nodes):
        elem = _add(process, BPMN, node["tag"], id=node["id"], name=node["title"])
        _add(elem, BPMN, "documentation", node["details"])
        if i:
            _add(elem, BPMN, "incoming", f"Flow_{i}")
        if i < len(flow_nodes) - 1:
            edge = f"Flow_{i + 1}"
            _add(elem, BPMN, "outgoing", edge)
            flows.append((edge, node["id"], flow_nodes[i + 1]["id"]))
    for edge, source, target in flows:
        _add(process, BPMN, "sequenceFlow", id=edge, sourceRef=source, targetRef=target)

    # Show exceptional paths and process ownership without guessing gateways.
    annotation_id = "Annotation_Review"
    association_id = "Association_Review"
    annotation = _add(process, BPMN, "textAnnotation", id=annotation_id)
    _add(annotation, BPMN, "text", "\n".join((
        note(facts, "general", "owner", "Prozessverantwortung"),
        note(facts, "general", "exceptions", "Ausnahmen"),
        "Nur der beschriebene Hauptablauf ist als Pfad modelliert.",
    )))
    _add(process, BPMN, "association", id=association_id, sourceRef=flow_nodes[0]["id"],
         targetRef=annotation_id, associationDirection="None")
    gap_annotations = []
    for node in flow_nodes:
        if node.get("gaps"):
            node_id = node["id"]
            ann_id, assoc_id = f"Annotation_{node_id}", f"Association_{node_id}"
            ann = _add(process, BPMN, "textAnnotation", id=ann_id)
            _add(ann, BPMN, "text", "\n".join(node["gaps"]))
            _add(process, BPMN, "association", id=assoc_id, sourceRef=node_id,
                 targetRef=ann_id, associationDirection="None")
            gap_annotations.append((ann_id, assoc_id, node_id))

    diagram = _add(definitions, BPMNDI, "BPMNDiagram", id="Diagram_Interview")
    plane = _add(diagram, BPMNDI, "BPMNPlane", id="Plane_Interview", bpmnElement=process_id)

    def shape(element, x, y, w, h, **attrs):
        item = _add(plane, BPMNDI, "BPMNShape", id=f"{element}_di", bpmnElement=element, **attrs)
        _add(item, DC, "Bounds", x=x, y=y, width=w, height=h)
        return item

    def edge(element, points):
        item = _add(plane, BPMNDI, "BPMNEdge", id=f"{element}_di", bpmnElement=element)
        for x, y in points:
            _add(item, DI, "waypoint", x=x, y=y)

    origin_x, origin_y, row_height, stride = 120, 70, 181, 215
    for i, _role in enumerate(roles):
        shape(f"Lane_{i + 1}", 30, origin_y + i * row_height,
              origin_x + (len(flow_nodes) - 1) * stride + 160, row_height, isHorizontal="true")

    bounds = {}
    for i, node in enumerate(flow_nodes):
        w, h = (142, 74) if node["tag"] == "task" else (36, 36)
        center_x = origin_x + i * stride
        center_y = origin_y + (roles.index(node["role"]) if roles else 0) * row_height + 52
        x, y = center_x - w / 2, center_y - h / 2
        bounds[node["id"]] = (x, y, w, h)
        item = shape(node["id"], x, y, w, h)
        if node["tag"] != "task":
            label = _add(item, BPMNDI, "BPMNLabel")
            _add(label, DC, "Bounds", x=center_x - 74, y=y + h + 5, width=148, height=42)
    for identifier, source, target in flows:
        x, y, w, h = bounds[source]
        xe, ye, _, he = bounds[target]
        start, end = (x + w, y + h / 2), (xe, ye + he / 2)
        mid_x = (start[0] + end[0]) / 2
        points = [start, end] if start[1] == end[1] else [start, (mid_x, start[1]), (mid_x, end[1]), end]
        edge(identifier, points)

    for ann_id, assoc_id, node_id in gap_annotations:
        x, y, w, h = bounds[node_id]
        center_x = x + w / 2
        shape(ann_id, x, y + h + 8, w, 75)
        edge(assoc_id, [(center_x, y + h), (center_x, y + h + 8)])

    ann_y = origin_y + max(1, len(roles)) * row_height + 32
    shape(annotation_id, 42, ann_y, 340, 140)
    start_x, start_y, start_w, start_h = bounds[flow_nodes[0]["id"]]
    edge(association_id, [(start_x, start_y + start_h / 2), (18, start_y + start_h / 2),
                          (18, ann_y + 15), (42, ann_y + 15)])
    return ET.tostring(definitions, encoding="utf-8", xml_declaration=True)

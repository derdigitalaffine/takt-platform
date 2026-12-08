"""Draw the trusted interview export's BPMNDI geometry without a JS viewer."""

import math
import re
import textwrap
from xml.etree import ElementTree as ET

from .knowledge_bpmn import BPMN, BPMNDI, DC, DI

SVG = "http://www.w3.org/2000/svg"
NS = {"b": BPMN, "d": BPMNDI, "dc": DC, "di": DI}
MAX_XML = 256_000
MAX_ITEMS = 256
COORD_LIMIT = 12_000
_STYLE = """
svg{background:#fff;font-family:system-ui,sans-serif;color:#14243a}
text{fill:#14243a;font-size:13px}
.lane{fill:#f4f8fc;stroke:#9eb0c4}
.lane-title{fill:#253e5d;font-weight:650;font-size:12px}
.task{fill:#fff;stroke:#305d91;stroke-width:1.75}
.startEvent{fill:#ebf9ef;stroke:#147347;stroke-width:2}
.endEvent{fill:#edf3fb;stroke:#305d91;stroke-width:3}
.annotation{fill:#f7f9fd;stroke:#7187a0}
.gap{fill:#fff4db;stroke:#925915;stroke-dasharray:4 3}
.sequenceFlow{fill:none;stroke:#305275;stroke-width:1.75;marker-end:url(#arrow)}
.association{fill:none;stroke:#6f7d8d;stroke-dasharray:4 3}
"""


def _node(parent, tag, body=None, **attrs):
    child = ET.SubElement(parent, tag, {key.replace("_", "-"): str(value) for key, value in attrs.items()})
    child.text = body
    return child


def _number(element, name):
    try:
        value = float(element.attrib[name])
    except (AttributeError, KeyError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid BPMN diagram geometry") from exc
    if not math.isfinite(value) or abs(value) > COORD_LIMIT:
        raise ValueError("Invalid BPMN diagram geometry")
    return value


def _box(element):
    x, y, w, h = (_number(element, key) for key in ("x", "y", "width", "height"))
    if w <= 0 or h <= 0 or x + w > COORD_LIMIT or y + h > COORD_LIMIT:
        raise ValueError("Invalid BPMN diagram bounds")
    return x, y, w, h


def _lines(text, width, max_lines, font=13):
    # Average character estimate avoids font libraries; the SVG still keeps
    # the complete label/description in <title>.
    columns = max(4, int(width / (font * .58)))
    lines = [line for p in text.splitlines()
             for line in textwrap.wrap(p, columns, break_long_words=True, break_on_hyphens=False)]
    if len(lines) > max_lines:
        return lines[:max_lines - 1] + [lines[max_lines - 1][:columns - 1].rstrip() + "…"]
    return lines


def _label(parent, text, x, y, width, n, *, centered=False, style="", font=13):
    lines = _lines(text, width, n, font=font)
    node = _node(parent, "text", x=x, y=y, text_anchor="middle" if centered else "start")
    if style:
        node.set("class", style)
    for i, line in enumerate(lines):
        _node(node, "tspan", line, x=x, dy=0 if i == 0 else font + 2)


def render_bpmn_svg(xml: bytes) -> bytes:
    """Return a static SVG image using only the supported TAKT BPMN elements."""
    if len(xml) > MAX_XML or re.search(br"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I):
        raise ValueError("Unsupported BPMN XML")
    # UTF-8 is the sole format exported by TAKT, and decoding first also
    # prevents ASCII declaration checks from being bypassed by UTF-16 input.
    try:
        decoded = xml.decode("utf-8")
        if "\x00" in decoded:
            raise ValueError("Unsupported BPMN XML")
        data = ET.fromstring(decoded)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("Invalid BPMN XML") from exc

    process = data.find("b:process", NS)
    plane = data.find("d:BPMNDiagram/d:BPMNPlane", NS)
    if process is None or plane is None or len(plane) > MAX_ITEMS:
        raise ValueError("BPMN diagram missing or too complex")

    known = {}
    accept = {"lane", "task", "startEvent", "endEvent", "exclusiveGateway", "textAnnotation", "sequenceFlow", "association"}
    for node in process.iter():
        if node.tag.startswith(f"{{{BPMN}}}") and (kind := node.tag.split("}")[-1]) in accept and node.get("id"):
            known[node.get("id")] = (kind, node)
    shapes, edges = [], []
    xs, ys = [], []
    for item in plane:
        target = known.get(item.get("bpmnElement"))
        if not target:
            continue
        kind, node = target
        if item.tag == f"{{{BPMNDI}}}BPMNShape" and kind not in {"sequenceFlow", "association"}:
            box = _box(item.find("dc:Bounds", NS))
            label = item.find("d:BPMNLabel/dc:Bounds", NS)
            label_box = _box(label) if label is not None else None
            shapes.append((kind, node, box, label_box))
            for x, y, w, h in [box] + ([label_box] if label_box else []):
                xs.extend((x, x + w))
                ys.extend((y, y + h))
        elif item.tag == f"{{{BPMNDI}}}BPMNEdge" and kind in {"sequenceFlow", "association"}:
            points = [(_number(p, "x"), _number(p, "y")) for p in item.findall("di:waypoint", NS)]
            if not 2 <= len(points) <= 64:
                raise ValueError("Invalid BPMN diagram edge")
            label = item.find("d:BPMNLabel/dc:Bounds", NS)
            label_box = _box(label) if label is not None else None
            edges.append((kind, points, node.get("name", ""), label_box))
            if label_box:
                lx, ly, lw, lh = label_box
                xs.extend((lx, lx + lw))
                ys.extend((ly, ly + lh))
            xs.extend(x for x, _ in points)
            ys.extend(y for _, y in points)
    if not shapes:
        raise ValueError("BPMN diagram has no shapes")

    x, y = min(xs) - 14, min(ys) - 14
    w, h = math.ceil(max(xs) - x + 14), math.ceil(max(ys) - y + 14)
    svg = ET.Element("svg", {"xmlns": SVG, "width": str(w), "height": str(h), "viewBox": f"{x} {y} {w} {h}",
                             "role": "img", "aria-labelledby": "diagram-title diagram-purpose"})
    _node(svg, "title", process.get("name") or "BPMN-Prozessentwurf", id="diagram-title")
    _node(svg, "desc", "Prozessentwurf. Gestrichelte gelbe Elemente zeigen offene oder widersprüchliche Angaben.", id="diagram-purpose")
    _node(svg, "style", _STYLE)
    marker = _node(_node(svg, "defs"), "marker", id="arrow", viewBox="0 0 10 10",
                   refX=9, refY=5, markerWidth=6, markerHeight=6, orient="auto-start-reverse")
    _node(marker, "path", d="M 0 0 L 10 5 L 0 10 z", fill="#305275")

    for kind, node, (sx, sy, sw, sh), _ in shapes:
        if kind == "lane":
            group = _node(svg, "g")
            name = node.get("name", "")
            _node(group, "title", name)
            _node(group, "rect", x=sx, y=sy, width=sw, height=sh, **{"class": "lane"})
            _label(group, name, sx + 10, sy + 15, sw - 20, 1, style="lane-title", font=12)
    for kind, points, title, label in edges:
        _node(svg, "polyline", points=" ".join(f"{px},{py}" for px, py in points), **{"class": kind})
        if title and label:
            lx, ly, lw, lh = label
            _label(svg, title, lx + lw / 2, ly + 14, lw, 1, centered=True)
    for kind, node, (sx, sy, sw, sh), label_box in shapes:
        if kind == "lane":
            continue
        group = _node(svg, "g")
        name = node.get("name", "")
        details = node.findtext("b:documentation", default="", namespaces=NS)
        if kind == "textAnnotation":
            name = node.findtext("b:text", default="", namespaces=NS)
        _node(group, "title", "\n".join(filter(None, (name, details))))
        gap = bool(re.search(r"(?: |: )(?:offen|widersprüchlich)(?:$|\n)", name, re.I))
        if kind == "textAnnotation":
            _node(group, "rect", x=sx, y=sy, width=sw, height=sh, rx=4,
                  **{"class": "annotation gap" if gap else "annotation"})
            _label(group, name, sx + 7, sy + 16, sw - 14, max(1, int((sh - 7) / 15)))
        elif kind == "task":
            _node(group, "rect", x=sx, y=sy, width=sw, height=sh, rx=10,
                  **{"class": "task gap" if gap else "task"})
            _label(group, name, sx + sw / 2, sy + 21, sw - 16, 4, centered=True)
        elif kind == "exclusiveGateway":
            cx, cy = sx + sw / 2, sy + sh / 2
            _node(group, "polygon", points=f"{cx},{sy} {sx+sw},{cy} {cx},{sy+sh} {sx},{cy}",
                  fill="#eef5ff", stroke="#305275", stroke_width=2)
            _node(group, "path", d=f"M{cx-8},{cy-8} l16,16 M{cx+8},{cy-8} l-16,16",
                  fill="none", stroke="#305275", stroke_width=2)
            lx, ly, lw, lh = label_box or (sx, sy + sh, max(sw, 120), 42)
            _label(group, name, lx + lw / 2, ly + 12, lw - 6, max(1, int(lh / 14)), centered=True)
        else:
            _node(group, "ellipse", cx=sx + sw / 2, cy=sy + sh / 2, rx=sw / 2, ry=sh / 2,
                  **{"class": f"{kind} gap" if gap else kind})
            lx, ly, lw, lh = label_box or (sx, sy + sh, max(sw, 120), 42)
            _label(group, name, lx + lw / 2, ly + 12, lw - 6, max(1, int(lh / 14)), centered=True)
    return ET.tostring(svg, encoding="utf-8", xml_declaration=True)

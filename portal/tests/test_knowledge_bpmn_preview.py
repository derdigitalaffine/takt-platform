from xml.etree import ElementTree as ET

import pytest

from app.knowledge_bpmn import render_bpmn
from app.knowledge_bpmn_preview import SVG, render_bpmn_svg


def test_preview_preserves_bpmndi_shape_types_and_escapes_text():
    payload = render_bpmn('Vorgang <script>alert("x")</script>', {
        "facts": {"trigger": "Antrag eingegangen", "result": "Vorgang verteilt"},
        "steps": [{"action": "Prüfen & weiterleiten", "executor": "Poststelle"}, {}],
        "steps_closed": False,
    })
    svg = render_bpmn_svg(payload)
    root = ET.fromstring(svg)
    assert root.tag == f"{{{SVG}}}svg" and root.get("role") == "img"
    assert root.get("viewBox") and root.get("width")
    assert b"<script>" not in svg and "&lt;script&gt;" in svg.decode()
    assert root.findall(f".//{{{SVG}}}ellipse")
    assert root.findall(f".//{{{SVG}}}rect[@class='lane']")
    assert root.findall(f".//{{{SVG}}}rect[@class='task gap']")
    assert root.findall(f".//{{{SVG}}}polyline[@class='sequenceFlow']")
    assert root.findall(f".//{{{SVG}}}polyline[@class='association']")
    assert "Prüfen & weiterleiten" in "".join(root.itertext())
    assert all(not any(key in node.attrib for key in ("href", "onload")) for node in root.iter())


def test_preview_rejects_doctypes_and_invalid_or_large_geometry():
    payload = render_bpmn("Vorgang", {"steps": [{"action": "Prüfen"}]})
    for value in (b"NaN", b"Inf", b"1000000"):
        with pytest.raises(ValueError):
            render_bpmn_svg(payload.replace(b'width="36"', b'width="' + value + b'"'))
    with pytest.raises(ValueError):
        render_bpmn_svg(b"<!DOCTYPE foo [<!ENTITY x SYSTEM 'file:///etc/passwd'>]><foo>&x;</foo>")
    with pytest.raises(ValueError):
        render_bpmn_svg(b"x" * 256_001)

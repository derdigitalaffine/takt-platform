"""Allowlisted visual templates. Content, publication and route logic are independent."""
from dataclasses import dataclass

@dataclass(frozen=True)
class Design:
    label: str
    description: str
    css_class: str
    stylesheet: str = ""
    custom_colors: bool = True

DESIGNS = {
    "modern": Design("TAKT – modern", "Bisherige Anzeige mit Kacheln und individuell einstellbaren Farben.", "sd-design-modern"),
    "vg_classic": Design("VG-Wegweiser – klassisch", "Heller Verwaltungswegweiser mit blau-grünen Wellen, Serifentitel, Tabellenzeilen und roten Richtungspfeilen.", "sd-design-vg-classic", "/static/signage-design-vg-classic.css", False),
}

def key(value):
    return value if isinstance(value,str) and value in DESIGNS else "modern"

def resolve(value):
    return DESIGNS[key(value)]

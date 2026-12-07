"""Allowlisted visual templates. Content, publication and route logic are independent."""
from dataclasses import dataclass

@dataclass(frozen=True)
class Design:
    label: str
    description: str
    css_class: str
    stylesheet: str = ""
    custom_colors: bool = True
    header_template: str = ""
    directory_template: str = ""

DESIGNS = {
    "modern": Design("TAKT – modern", "Bisherige Anzeige mit Kacheln und individuell einstellbaren Farben.", "sd-design-modern"),
    "civic": Design("TAKT – Behördenmonitor", "Kontrastreiche, sachliche Informationsanzeige mit klaren Raumkennzeichen, großen Richtungspfeilen und ruhiger dunkelblauer Kopfleiste.", "sd-design-civic", "/static/signage-design-civic.css", False, "_signage_civic_header.html", "_signage_classic_directory.html"),
    "vg_classic": Design("VG-Wegweiser – klassisch", "Heller Verwaltungswegweiser mit blau-grünen Wellen, Serifentitel, Tabellenzeilen und roten Richtungspfeilen.", "sd-design-vg-classic", "/static/signage-design-vg-classic.css", False, "_signage_classic_header.html", "_signage_classic_directory.html"),
}

def key(value):
    return value if isinstance(value,str) and value in DESIGNS else "modern"

def resolve(value):
    return DESIGNS[key(value)]

"""Rechtstexte: Markdown in Gliederung (Teile, Abschnitte, §§, Artikel) zerlegen, darstellen und durchsuchen.

Gliederung im Markdown
  # Titel                        erste Überschrift = Titel des Rechtstexts (wird nicht als Abschnitt geführt)
  ## Erster Teil – Allgemeines   Gliederungsebene (Teil, Kapitel, Abschnitt …), beliebig tief über ## … ######
  ### § 1 Name                   Norm (§ oder Artikel) mit Überschrift
  (1) Text …                     Absätze mit Nummer werden als Absätze gesetzt (hängender Einzug)

Ohne Markdown-Überschriften (z. B. aus einer Webseite oder Word kopiert) werden allein stehende Zeilen wie
„§ 3 Ortsbezirke“, „Artikel 5“ oder „Zweiter Abschnitt“ automatisch als Gliederung erkannt.
"""

import html as htmllib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from markupsafe import Markup, escape
from markdown_it import MarkdownIt
from sqlalchemy import func, or_, select
from sqlalchemy.orm import contains_eager

from .db import LawLevel, LawSection, LawText, LawVersion

LEVEL_KINDS = {
    "eu": ("Europäische Union", "fa-earth-europe"),
    "bund": ("Bund", "fa-landmark-flag"),
    "land": ("Land", "fa-map"),
    "landkreis": ("Landkreis", "fa-map-location-dot"),
    "vg": ("Verbandsgemeinde", "fa-building-columns"),
    "og": ("Ortsgemeinde / Stadt", "fa-house-flag"),
    "sonstige": ("Sonstige", "fa-folder"),
}
DOC_TYPES = {
    "dienstanweisung": "Interne Dienstanweisung",
    "gesetz": "Gesetz",
    "verordnung": "Rechtsverordnung",
    "satzung": "Satzung",
    "richtlinie": "Richtlinie",
    "geschaeftsordnung": "Geschäftsordnung",
    "vertrag": "Vertrag / Vereinbarung",
    "bekanntmachung": "Bekanntmachung",
    "sonstiges": "Sonstiges",
}
MAX_SIZE = 2_000_000
RESERVED_SLUGS = {"suche", "ebene"}   # belegte Pfade unter /recht

_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable(["table", "strikethrough"])

_SEP = r"\.?\s*(?:[-–—:]\s*)?"
_NUM = r"\d+(?:\s?[a-z](?![a-zäöüß]))?"
NORM_RE = re.compile(r"^(?P<num>(?:§§?|Art\.|ART\.|Artikel|ARTIKEL)\s*" + _NUM + r"(?:\s*(?:bis|-|–|und)\s*" + _NUM
                     + r")?)(?![\d])" + _SEP + r"(?P<title>.*)$")
_ORDINAL = r"(?:[A-ZÄÖÜ][a-zäöü]+(?:t|st)(?:er|es|e))"
_GROUP_WORDS = r"(?:Buch|Teil|Kapitel|Abschnitt|Unterabschnitt|Titel|Untertitel|Anlage|Anhang)"
GROUP_RE = re.compile(r"^(?P<num>" + _GROUP_WORDS + r"\s+(?:\d+[a-z]?|[IVXLC]+)\b|" + _ORDINAL + r"\s+" + _GROUP_WORDS
                      + r")" + _SEP + r"(?P<title>.*)$")
_GROUP_RANK = {"buch": 2, "anlage": 2, "anhang": 2, "teil": 3, "kapitel": 4, "titel": 4, "abschnitt": 5,
               "unterabschnitt": 6, "untertitel": 6}
# Einzelvorschriften ohne § (Verträge, Richtlinien …): „Ziffer 3“, „Nr. 5“, „Klausel 4“, „Punkt 2“, „Regel 7“
_UNIT_WORDS = r"(?:Ziffer|Ziff\.|Nr\.|Nummer|Punkt|Regel|Klausel)"
UNIT_RE = re.compile(r"^(?P<num>" + _UNIT_WORDS + r"\s*\d+(?:\.\d+)*[a-z]?)(?![\d])" + _SEP + r"(?P<title>.*)$")
# reine Nummern als Überschrift: „3. Leistungen“, „3.2 Kündigung“, „3.2.1 Frist“
NUMHEAD_RE = re.compile(r"^(?P<num>\d{1,3}(?:\.\d{1,3}){0,4})\.?\s+(?P<title>[A-ZÄÖÜ„\"].{0,118})$")
UNIT_CANON = {"ziffer": "ziffer", "ziff": "ziffer", "nr": "nr", "nummer": "nr", "punkt": "punkt", "regel": "regel",
              "klausel": "klausel", "abschnitt": "abschnitt", "anlage": "anlage", "anhang": "anhang", "teil": "teil",
              "kapitel": "kapitel", "buch": "buch", "titel": "titel"}
# Einstellung „unterste Ebene“ je Text: leer = automatisch
OUTLINE_MODES = {"": "automatisch erkennen", "paragraf": "§ und Artikel", "abschnitt": "Abschnitt", "klausel": "Klausel",
                 "ziffer": "Ziffer", "nr": "Nr. / Nummer", "punkt": "Punkt", "regel": "Regel", "nummer": "reine Nummern (1., 3.2 …)"}
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
ABS_LINE_RE = re.compile(r"^\s{0,3}\(\d+[a-z]?\)\s")
ABS_RE = re.compile(r"<p>\((\d+[a-z]?)\)\s*")
AUTO_NORM_LEVEL = 7
_PROSE_RE = re.compile(r"\b(?:Abs\.|Satz|gilt|gelten|ist|sind|findet|finden|werden|wird|bleibt|bleiben|tritt|treten)\b")


def _paragraph_marker(number: str) -> str:
    return f'<p class="lex-abs"><span class="lex-absnr">({number})</span>'


@dataclass
class Node:
    level: int
    kind: str            # intro | group | norm
    number: str
    title: str
    word: str = ""       # Bezeichnung: ziffer, nr, abschnitt … bzw. „num“ (reine Nummer); leer bei § / Art.
    lines: list[str] = field(default_factory=list)
    anchor: str = ""
    dotted_number: str = ""
    html: str = ""
    plain: str = ""
    position: int = 0
    depth: int = 0
    parent: "Node | None" = None
    children: list["Node"] = field(default_factory=list)

    @property
    def label(self) -> str:
        return " ".join(p for p in (self.number, self.title) if p) or "Eingangsformel"


def slugify(text: str, limit: int = 80) -> str:
    text = text.replace("ß", "ss").replace("§", "p")
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("Ä", "Ae"), ("Ö", "Oe"), ("Ü", "Ue")):
        text = text.replace(a, b)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-")


def _norm_anchor(number: str) -> str:
    n = re.sub(r"\s+", "", number.lower())
    n = n.replace("§§", "p").replace("§", "p").replace("artikel", "art").replace("art.", "art")
    return slugify(n) or "norm"


def _classify(text: str) -> tuple[str, str, str]:
    """Überschriftstext → (Art, Nummer, Titel)."""
    kind, number, title, _word = _classify_word(text)
    return kind, number, title


def _canon(word: str) -> str:
    return UNIT_CANON.get(re.sub(r"[^a-zäöü]", "", word.lower()), "")


def _classify_word(text: str) -> tuple[str, str, str, str]:
    """Überschriftstext → (Art, Nummer, Titel, Bezeichnung). § und Artikel sind immer Einzelvorschriften; alle
    anderen Bezeichnungen entscheidet erst parse() (unterste Ebene bzw. Einstellung des Textes)."""
    m = NORM_RE.match(text)
    if m:
        return "norm", " ".join(m.group("num").split()), m.group("title").strip(), ""
    m = UNIT_RE.match(text)
    if m:
        num = " ".join(m.group("num").split())
        return "group", num, m.group("title").strip(), _canon(num.split()[0])
    m = GROUP_RE.match(text)
    if m:
        num = " ".join(m.group("num").split())
        word = next((_canon(w) for w in num.split() if _canon(w)), "")
        return "group", num, m.group("title").strip(), word
    m = NUMHEAD_RE.match(text.strip())
    if m:
        num = m.group("num")
        return "group", num if "." in num else num + ".", m.group("title").strip(), "num"   # „3.“ wie im Text
    return "group", "", text.strip(), ""


def unit_anchor(word: str, num: str) -> str:
    """Sprungmarke einer Einzelvorschrift ohne §: „Ziffer 3“ → ziffer-3, „3.2“ → n3-2, „Nr. 5a“ → nr-5a."""
    num = slugify(num.replace(".", "-"))
    return f"n{num}" if word in ("num", "") else f"{word}-{num}"


def _unit_anchor_of(number: str, word: str) -> str:
    digits = re.search(r"\d+(?:\.\d+)*[a-z]?", number)
    return unit_anchor(word, digits.group(0) if digits else number)


def _is_title_line(line: str) -> bool:
    s = line.strip()
    return bool(s) and len(s) <= 140 and not s.endswith((".", ",", ";", ":")) and not s.startswith(("(", "-", "*", "|", ">"))


def _preprocess(lines: list[str]) -> list[tuple[int, str] | str]:
    """Zeilen → Liste aus Text und erkannten Überschriften (Ebene, Text)."""
    explicit = [HEADING_RE.match(x) for x in lines]
    headings = [m.group(2) for m in explicit if m]
    has_norm_heads = any(_classify(h)[0] == "norm" for h in headings)
    has_group_heads = any(_classify(h)[0] == "group" for h in headings)
    # Ohne § / Artikel im ganzen Text dürfen auch „Ziffer 3 …“ und „3.2 …“-Zeilen Überschriften sein
    paragraph_text = any(NORM_RE.match(x.strip()) for x in lines)
    out: list = []
    fenced, i = False, 0
    while i < len(lines):
        line = lines[i]
        if FENCE_RE.match(line):
            fenced = not fenced
        prev = lines[i - 1].strip() if i else ""
        prev_blank = not prev or prev.endswith((".", ":", ";"))
        if not fenced and explicit[i]:
            out.append((len(explicit[i].group(1)), explicit[i].group(2)))
            i += 1
            continue
        s = line.strip()
        if not fenced and prev_blank and s and len(s) <= 160:
            nxt = lines[i + 1] if i + 1 < len(lines) else ""
            nxt2 = lines[i + 2] if i + 2 < len(lines) else ""
            kind, level = None, 0
            m = NORM_RE.match(s)
            if m and not has_norm_heads:
                kind, level = "norm", AUTO_NORM_LEVEL
            elif not has_group_heads and GROUP_RE.match(s):
                kind, m = "group", GROUP_RE.match(s)
                word = re.search(_GROUP_WORDS, s)
                level = _GROUP_RANK.get(word.group().lower() if word else "", 5)
            elif not has_group_heads and not paragraph_text and UNIT_RE.match(s):
                kind, m, level = "unit", UNIT_RE.match(s), AUTO_NORM_LEVEL
            elif (not has_group_heads and not paragraph_text and NUMHEAD_RE.match(s) and not nxt.strip()
                  and not s.endswith((".", ",", ";", ":")) and len(s) <= 90):
                # „3.2 Kündigung“ allein auf der Zeile, danach eine Leerzeile: Stufe nach Anzahl der Punkte
                m = NUMHEAD_RE.match(s)
                kind, level = "num", 5 + m.group("num").count(".") + 1
            if kind:
                title = m.group("title").strip()
                ends_sentence = s.endswith((".", ";", ",")) and not re.fullmatch(r".*\d+\s*[a-z]?\.", s)
                # „§ 3 Name“ allein oder direkt vor dem Text („(1) …“); kein Satz wie „§ 3 gilt entsprechend.“
                heading_like = not ends_sentence and (not title or (title[:1].isupper() and not _PROSE_RE.search(title)))
                if heading_like and (not nxt.strip() or (title and len(s) <= 120)):
                    out.append((level, s))
                    i += 1
                    continue
                # „§ 3“ und in der nächsten Zeile die Überschrift
                if not title and _is_title_line(nxt) and (not nxt2.strip() or nxt2.lstrip().startswith("(")):
                    out.append((level, s.rstrip(".") + " " + nxt.strip()))
                    i += 2
                    continue
        # Absätze „(2) …“ ohne Leerzeile davor als eigenen Absatz setzen
        if not fenced and ABS_LINE_RE.match(line) and i and lines[i - 1].strip() and out and isinstance(out[-1], str):
            out.append("")
        out.append(line)
        i += 1
    return out


def _render(lines: list[str]) -> tuple[str, str]:
    source = "\n".join(lines).strip()
    if not source:
        return "", ""
    html = _md.render(source)
    html = ABS_RE.sub(lambda m: _paragraph_marker(m.group(1)) + " ", html)
    plain = htmllib.unescape(re.sub(r"<[^>]+>", " ", html))
    return html, " ".join(plain.split())


@dataclass
class Parsed:
    title: str
    nodes: list[Node]          # alle Abschnitte in Dokumentreihenfolge
    roots: list[Node]

    @property
    def norms(self) -> int:
        return sum(1 for n in self.nodes if n.kind == "norm")

    @property
    def groups(self) -> int:
        return sum(1 for n in self.nodes if n.kind == "group")


def parse(markdown: str, mode: str = "") -> Parsed:
    """Text → Gliederung. mode bestimmt die unterste Ebene (Einzelvorschrift): leer = automatisch (gibt es § oder
    Artikel, sind es diese; sonst die tiefsten Überschriften, die Text tragen), „paragraf“ = nur § und Artikel,
    sonst eine Bezeichnung (ziffer, nr, abschnitt, klausel, punkt, regel, nummer)."""
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "").split("\n")
    title = ""
    first = next((i for i, x in enumerate(lines) if x.strip()), None)
    if first is not None:
        m = HEADING_RE.match(lines[first])
        if m and len(m.group(1)) == 1 and _classify(m.group(2))[1] == "":
            title = m.group(2).strip()
            lines = lines[first + 1:]
        elif (_is_title_line(lines[first]) and not NORM_RE.match(lines[first].strip())
              and not GROUP_RE.match(lines[first].strip()) and not HEADING_RE.match(lines[first])
              and (first + 1 >= len(lines) or not lines[first + 1].strip())):
            title = lines[first].strip()     # einfacher Text: erste allein stehende Zeile ist der Titel
            lines = lines[first + 1:]
    intro = Node(level=0, kind="intro", number="", title="")
    nodes: list[Node] = []
    current = intro
    for item in _preprocess(lines):
        if isinstance(item, tuple):
            kind, number, text, word = _classify_word(item[1])
            dotted = _DOTTED_LABEL.match(item[1]) if kind == "norm" else None
            current = Node(level=item[0], kind=kind, number=number, title=text, word=word,
                           dotted_number=dotted.group(1) if dotted else "")
            nodes.append(current)
        else:
            current.lines.append(item)
    if any(x.strip() for x in intro.lines):
        nodes.insert(0, intro)
    roots: list[Node] = []
    stack: list[Node] = []
    for pos, node in enumerate(nodes):
        node.position = pos
        node.html, node.plain = _render(node.lines)
        if node.kind == "intro":
            roots.append(node)
            continue
        while stack and stack[-1].level >= node.level:
            stack.pop()
        node.parent = stack[-1] if stack else None
        node.depth = len(stack)
        (node.parent.children if node.parent else roots).append(node)
        stack.append(node)
    _lowest_level(nodes, mode)
    used: set[str] = set()
    for pos, node in enumerate(nodes):
        if node.kind == "intro":
            node.anchor = "eingang"
            used.add(node.anchor)
            continue
        if node.kind == "norm" and not node.word and NORM_RE.match(node.number + " x"):
            base = _norm_anchor(node.number)
        elif node.kind == "norm" and node.number:
            base = _unit_anchor_of(node.number, node.word)
        elif node.kind == "norm":
            base = slugify(node.title, 40) or f"e{pos}"
        else:
            own = slugify(node.number) or slugify(node.title, 40) or f"g{pos}"
            parent_group = node.parent.anchor if node.parent and node.parent.kind == "group" else ""
            base = f"{parent_group}-{own}" if parent_group and node.number else own
        anchor, n = base, 2
        while anchor in used:
            anchor, n = f"{base}-{n}", n + 1
        node.anchor = anchor
        used.add(anchor)
    return Parsed(title=title, nodes=nodes, roots=roots)


_UNIT_PLURAL = {"ziffer": "Ziffern", "nr": "Nummern", "punkt": "Punkte", "regel": "Regeln", "klausel": "Klauseln",
                "abschnitt": "Abschnitte", "anlage": "Anlagen", "anhang": "Anhänge", "teil": "Teile", "kapitel": "Kapitel",
                "buch": "Bücher", "titel": "Titel", "num": "Nummern"}


def _word_of(number: str) -> str:
    if not number:
        return ""
    if NORM_RE.match(number + " x"):
        return "paragraf"
    if re.match(r"^\d", number):
        return "num"
    return _canon(number.split()[0])


def unit_name(items) -> str:
    """Wie heißen die Einzelvorschriften dieses Texts? „§§ / Artikel“, „Ziffern“, „Nummern“ … (für Hinweise, Zähler).
    items: Parsed, Knoten oder gespeicherte Abschnitte (alles mit kind und number)."""
    items = getattr(items, "nodes", items)
    words = [_word_of(n.number) for n in items if n.kind == "norm"]
    if not words:
        return "Einzelvorschriften"
    top = max(set(words), key=words.count)
    if top == "paragraf":
        return "§§ / Artikel"
    return _UNIT_PLURAL.get(top, "Einzelvorschriften")


def jump_prefix(items) -> str:
    """Vorsatz im Sprungfeld der Leseansicht: „§“ bei Gesetzen, sonst „Nr.“."""
    return "§" if unit_name(items) == "§§ / Artikel" else "Nr."


_JUMP_RE = re.compile(
    r"(?:(§{1,2}|art(?:ikel)?|ziff(?:er)?|nr|nummer|punkt|regel|klausel|abschnitt|anlage|anhang|teil|kapitel|buch|titel)\.?\s*)?"
    r"(\d+(?:\s*\.\s*\d+)*\s*[a-z]?)\.?", re.I | re.ASCII,
)


def norm_jump_key(value: str) -> tuple[str, str] | None:
    """Compare only complete provision labels, not arbitrary headings or excerpts."""
    match = _JUMP_RE.fullmatch(value.strip()) if len(value) <= 64 else None
    if not match:
        return None
    prefix, number = match.groups()
    prefix = (prefix or "").lower()
    if prefix:
        prefix = ("paragraf" if prefix.startswith("§") else
                  "artikel" if prefix in {"art", "artikel"} else UNIT_CANON[prefix])
    return prefix, re.sub(r"\s+", "", number.lower())


def _lowest_level(nodes: list[Node], mode: str) -> None:
    """Welche Überschriften sind Einzelvorschriften (wie Paragrafen dargestellt, verlinkbar)?"""
    heads = [n for n in nodes if n.kind != "intro"]
    if mode == "paragraf" or (not mode and any(n.kind == "norm" for n in heads)):
        return                                     # klassisch: nur § und Artikel
    if mode and mode != "nummer":
        for n in heads:
            if n.word == mode:
                n.kind = "norm"
        return
    if mode == "nummer":
        for n in heads:
            if n.word == "num" and not any(c.word == "num" for c in n.children):
                n.kind = "norm"
        return
    # automatisch: die tiefsten Überschriften (ohne Unterüberschriften) werden Einzelvorschriften – ausgenommen
    # oberste Gliederungswörter wie Buch, Teil, Kapitel, solange es darunter noch andere Überschriften gibt
    big = {"buch", "teil", "kapitel", "titel"}
    deeper = any(n.word not in big for n in heads)
    for n in heads:
        if n.children:
            continue
        if n.word in big and deeper:
            continue
        n.kind = "norm"


def store(db, law: LawText) -> Parsed:
    """Gliederung neu berechnen und als LawSection-Zeilen speichern."""
    parsed = parse(law.body_md or "", getattr(law, "outline", "") or "")
    law.sections.clear()
    db.flush()
    for node in parsed.nodes:
        law.sections.append(LawSection(position=node.position, parent_position=node.parent.position if node.parent else None,
                                       depth=node.depth, kind=node.kind, number=node.number[:80],
                                       title=node.title[:400], anchor=node.anchor, html=node.html,
                                       plain=" ".join(p for p in (node.number, node.title, node.plain) if p)))
    return parsed


OUTLINE_VERSION = "2"   # erhöhen, wenn sich die Erkennung ändert – alle Texte werden beim Start neu zerlegt


def reparse_all(db) -> int:
    """Einmalig nach einem Update: Gliederung aller Texte mit der aktuellen Erkennung neu speichern
    (§- und Artikel-Sprungmarken bleiben gleich). Gibt die Zahl der Texte zurück."""
    from .db import get_settings, set_setting
    if get_settings(db).get("laws_outline_version") == OUTLINE_VERSION:
        return 0
    count = 0
    for law in db.scalars(select(LawText)):
        store(db, law)
        count += 1
    set_setting(db, "laws_outline_version", OUTLINE_VERSION)
    db.commit()
    invalidate_refs()
    return count


@dataclass
class View:
    """Baum aus gespeicherten Abschnitten für die Anzeige."""
    section: LawSection
    children: list["View"] = field(default_factory=list)
    parent: "View | None" = None

    @property
    def label(self) -> str:
        s = self.section
        return " ".join(p for p in (s.number, s.title) if p) or "Eingangsformel"

    @property
    def html(self) -> Markup:
        return Markup(self.section.html)   # beim Speichern aus Markdown ohne HTML erzeugt

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    @property
    def ancestors(self) -> list["View"]:
        out, node = [], self.parent
        while node:
            out.insert(0, node)
            node = node.parent
        return out


def tree(law: LawText) -> tuple[list[View], list[View]]:
    """(Wurzeln, alle in Reihenfolge)."""
    by_pos: dict[int, View] = {}
    roots, flat = [], []
    for s in law.sections:
        v = View(section=s)
        by_pos[s.position] = v
        flat.append(v)
        parent = by_pos.get(s.parent_position) if s.parent_position is not None else None
        if parent:
            v.parent = parent
            parent.children.append(v)
        else:
            roots.append(v)
    return roots, flat


# --- Ebenen ------------------------------------------------------------------

def level_tree(db) -> list[LawLevel]:
    return list(db.scalars(select(LawLevel).where(LawLevel.parent_id.is_(None))
                           .order_by(LawLevel.position, LawLevel.name)))


def level_options(db, exclude: LawLevel | None = None) -> list[tuple[LawLevel, int]]:
    """Ebenen eingerückt für Auswahllisten (ohne exclude und dessen Unterebenen)."""
    out: list[tuple[LawLevel, int]] = []

    def walk(level: LawLevel, depth: int):
        if exclude is not None and level.id == exclude.id:
            return
        out.append((level, depth))
        for child in level.children:
            walk(child, depth + 1)

    for root in level_tree(db):
        walk(root, 0)
    return out


def level_path(level: LawLevel | None) -> list[LawLevel]:
    out = []
    while level is not None:
        out.insert(0, level)
        level = level.parent
    return out


def descendant_ids(level: LawLevel) -> list[int]:
    ids = [level.id]
    for child in level.children:
        ids.extend(descendant_ids(child))
    return ids


def law_counts(db, published_only: bool) -> dict[int, int]:
    """Anzahl Rechtstexte je Ebene einschließlich aller Unterebenen."""
    q = select(LawText.level_id, func.count(LawText.id)).group_by(LawText.level_id)
    if published_only:
        q = q.where(LawText.published.is_(True), LawText.internal.is_(False))
    direct = {lid: n for lid, n in db.execute(q) if lid}
    totals: dict[int, int] = {}

    def walk(level: LawLevel) -> int:
        total = direct.get(level.id, 0) + sum(walk(c) for c in level.children)
        totals[level.id] = total
        return total

    for root in level_tree(db):
        walk(root)
    return totals


# --- Suche -------------------------------------------------------------------

_CITATION = r"(?:§{1,2}|(?i:Art\.?|Artikel))\s*\d+[a-zA-Z]?(?!\w|\.\d)"
_CITATION_RE = re.compile(_CITATION)
_PARAGRAPH_QUERY = re.compile(
    rf"^\s*(?P<norm>{_CITATION})\s+(?i:Absatz|Abs\.?)\s*"
    r"(?P<paragraph>[1-9][0-9]{0,3}[a-zA-Z]?)(?=\s|\+|$)\s*\+?\s*(?P<rest>.*)$"
)


def paragraph_citation(query: str) -> tuple[str, str, str] | None:
    """A single explicit §/article plus Absatz; do not broaden finer citations."""
    hit = _PARAGRAPH_QUERY.fullmatch(query or "")
    if not hit:
        return None
    norm, paragraph, rest = hit.group("norm", "paragraph", "rest")
    if norm.startswith("§§") or _CITATION_RE.search(rest) or re.match(
        r"(?i)(?:Satz|Halbsatz|Nr\.?|Nummer|Ziffer)\s*[0-9]|Buchstabe\s+[a-z]\b", rest
    ):
        return None
    return norm, paragraph.lower(), rest


def terms(query: str) -> list[str]:
    words = re.findall(_CITATION + r"|(?:Ziffer|Ziff\.|Nr\.|Nummer|Punkt|Regel|Klausel)\s*\d+(?:\.\d+)*[a-z]?\b"
                       r"|\d+(?:\.\d+)+|[\wÄÖÜäöüß-]+", query or "")
    return [w.strip() for w in words if len(w.strip()) >= 2 or w.strip().isdigit()][:8]


def snippet(text: str, words: list[str], width: int = 110) -> Markup:
    """Ausschnitt um den ersten Treffer, Fundstellen markiert (sicher maskiert)."""
    if not text:
        return Markup("")
    pattern = re.compile("|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)), re.I) if words else None
    m = pattern.search(text) if pattern else None
    start = max(0, (m.start() if m else 0) - width)
    end = min(len(text), (m.end() if m else 0) + width * 2)
    piece = text[start:end]
    if pattern is None:
        out = escape(piece)
    else:
        out, last = Markup(""), 0
        for hit in pattern.finditer(piece):
            out += escape(piece[last:hit.start()]) + Markup("<mark>") + escape(hit.group()) + Markup("</mark>")
            last = hit.end()
        out += escape(piece[last:])
    return Markup(("… " if start > 0 else "")) + out + Markup(" …" if end < len(text) else "")


def search(db, query: str, published_only: bool = True, level: LawLevel | None = None,
           law: LawText | None = None, limit: int = 200, doc_type: str = "",
           in_force_only: bool = False, include_internal: bool = False) -> tuple[list[LawText], list[tuple[LawSection, Markup]]]:
    qualified = paragraph_citation(query)
    words = [qualified[0], *terms(qualified[2])[:7]] if qualified else terms(query)
    if not words:
        return [], []
    law_q = select(LawText)
    sec_q = select(LawSection).join(LawText).options(contains_eager(LawSection.law))
    if not include_internal:
        law_q = law_q.where(LawText.internal.is_(False))
        sec_q = sec_q.where(LawText.internal.is_(False))
    if published_only:
        law_q = law_q.where(LawText.published.is_(True))
        sec_q = sec_q.where(LawText.published.is_(True))
    if doc_type in DOC_TYPES:
        law_q = law_q.where(LawText.doc_type == doc_type)
        sec_q = sec_q.where(LawText.doc_type == doc_type)
    if in_force_only:
        today = today_iso()
        law_q = law_q.where(or_(LawText.valid_until == "", LawText.valid_until > today))
        sec_q = sec_q.where(or_(LawText.valid_until == "", LawText.valid_until > today))
    if level is not None:
        ids = descendant_ids(level)
        law_q = law_q.where(LawText.level_id.in_(ids))
        sec_q = sec_q.where(LawText.level_id.in_(ids))
    if law is not None:
        law_q = law_q.where(LawText.id == law.id)
        sec_q = sec_q.where(LawText.id == law.id)
    cited = [w for w in words if _CITATION_RE.fullmatch(w)]
    exact = cited[0] if len(cited) == 1 else None
    if exact:
        # Match the numbered provision itself, not another provision that cites it.
        number = re.search(r"\d+[a-zA-Z]?$", exact).group().lower()
        numbers = ("§" + number, "§§" + number) if exact.startswith("§") else ("art." + number, "artikel" + number)
        sec_q = sec_q.where(LawSection.kind == "norm",
                            func.lower(func.replace(LawSection.number, " ", "")).in_(numbers))
    if qualified:
        # _render marks actual numbered paragraphs; raw HTML is disabled.
        # A plain-text reference or a prefix such as (20) cannot satisfy (2).
        sec_q = sec_q.where(LawSection.html.contains(_paragraph_marker(qualified[1]), autoescape=True))
    for w in words:
        if w == exact:
            continue
        like = f"%{w}%"
        law_q = law_q.where(or_(LawText.title.ilike(like), LawText.short_title.ilike(like)))
        compact = re.sub(r"\s+", "", w)
        sec_q = sec_q.where(or_(LawSection.plain.ilike(like), func.replace(LawSection.number, " ", "").ilike(f"%{compact}%"),
                                LawText.title.ilike(like), LawText.short_title.ilike(like)))
    laws = [] if exact else list(db.scalars(law_q.order_by(LawText.title, LawText.id).limit(50)))
    sections = list(db.scalars(sec_q.where(LawSection.kind != "group").order_by(LawText.title, LawText.id, LawSection.position)
                               .limit(limit)))
    if qualified:
        number = qualified[1]
        marker = _paragraph_marker(number)
        return laws, [
            (s, snippet(
                f"({number}) " + " ".join(htmllib.unescape(re.sub(
                    r"<[^>]+>", " ", s.html.partition(marker)[2].split("</p>", 1)[0]
                )).split()), [f"({number})"]
            ))
            for s in sections
        ]
    return laws, [(s, snippet(s.plain, words)) for s in sections]


def unique_slug(db, base: str, law_id: int | None = None) -> str:
    base = slugify(base, 70) or "rechtstext"
    if base in RESERVED_SLUGS:
        base += "-text"
    slug, n = base, 2
    while True:
        other = db.scalar(select(LawText).where(LawText.slug == slug))
        if other is None or other.id == law_id:
            return slug
        slug, n = f"{base}-{n}", n + 1


def decode_upload(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# --- Geltung, Fassungen, geplante Fassung --------------------------------------------------------

def today_iso() -> str:
    from .db import to_local, utcnow
    return to_local(utcnow()).date().isoformat()


def expired(law: LawText, today: str | None = None) -> bool:
    """Außer Kraft getreten (Datum „außer Kraft ab“ erreicht)."""
    return bool(law.valid_until) and law.valid_until <= (today or today_iso())


def snapshot(db, law: LawText, *, public: bool, valid_until: str = "", saved_by: str = "") -> None:
    """Bisherigen Stand sichern. public: als frühere Fassung (mit Geltungszeitraum) öffentlich abrufbar."""
    from .db import LawVersion
    if not law.id or not law.body_md:
        return
    db.add(LawVersion(law_id=law.id, saved_by=saved_by or (law.editor.name if law.editor else ""), body_md=law.body_md,
                      version_note=law.version_note, saved_at=law.updated_at, public=public, internal=law.internal, title=law.title,
                      valid_from=law.valid_from, valid_until=valid_until if public else "", map_json=law.map_json))


def public_versions(law: LawText, include_internal=False) -> list:
    return [v for v in law.versions if v.public and (include_internal or not v.internal)]



@dataclass(frozen=True)
class DatedEdition:
    status: str
    version: LawVersion | None = None


def _iso_day(value: str) -> date | None:
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.isoformat() == value else None


def resolve_dated_edition(law: LawText, value: str, *, include_internal=False) -> DatedEdition:
    """Resolve visible, released editions on [valid_from, valid_until).

    Missing/invalid dates on a potentially matching edition cannot prove its
    start; an absent end is open. Do not select one of several matching
    editions. Only the released current record and visible history count.
    """
    day = _iso_day(value)
    if day is None:
        return DatedEdition("invalid")
    history = public_versions(law, include_internal=include_internal)
    candidates = ([law] if law.published else []) + history
    matches = []
    uncertain = False
    for candidate in candidates:
        start = _iso_day(candidate.valid_from)
        end = _iso_day(candidate.valid_until)
        if (start and day < start) or (end and day >= end):
            continue
        if start is None or (candidate.valid_until and end is None):
            uncertain = True
        else:
            matches.append(candidate)
    if uncertain or len(matches) > 1:
        return DatedEdition("uncertain")
    if not matches:
        return DatedEdition("missing")
    chosen = matches[0]
    return DatedEdition("current") if chosen is law else DatedEdition("historical", chosen)


def version_for_date(law: LawText, day: str, include_internal=False):
    """Fassung, die an einem Tag galt: None = aktuelle Fassung."""
    if not day or (law.valid_from and day >= law.valid_from) or not law.valid_from:
        return None
    for v in public_versions(law, include_internal=include_internal):
        if (not v.valid_from or v.valid_from <= day) and (not v.valid_until or day < v.valid_until):
            return v
    return None


def apply_planned() -> int:
    """Hintergrunddienst: vorbereitete Fassungen am Tag des Inkrafttretens übernehmen."""
    from .db import SessionLocal
    n = 0
    today = today_iso()
    with SessionLocal() as db:
        for law in db.scalars(select(LawText).where(LawText.planned_valid_from != "", LawText.planned_valid_from <= today)):
            if not law.planned_md.strip():
                law.planned_valid_from = ""
                continue
            snapshot(db, law, public=True, valid_until=law.planned_valid_from, saved_by="automatisch (Inkrafttreten)")
            law.body_md, law.valid_from = law.planned_md, law.planned_valid_from
            law.version_note = law.planned_note or law.version_note
            law.planned_md, law.planned_valid_from, law.planned_note = "", "", ""
            store(db, law)
            n += 1
        db.commit()
    return n


@dataclass
class Section:
    """Abschnitt einer nicht gespeicherten Fassung – gleiche Felder wie LawSection für die Anzeige."""
    id: int
    position: int
    kind: str
    number: str
    title: str
    anchor: str
    html: str
    plain: str


def tree_of(markdown: str, mode: str = "") -> tuple[list[View], list[View]]:
    """Wie tree(), aber für eine frühere Fassung direkt aus dem Markdown."""
    parsed = parse(markdown or "", mode)
    by_node: dict[int, View] = {}
    roots, flat = [], []
    for node in parsed.nodes:
        v = View(section=Section(id=-node.position - 1, position=node.position, kind=node.kind, number=node.number,
                                 title=node.title, anchor=node.anchor, html=node.html,
                                 plain=" ".join(p for p in (node.number, node.title, node.plain) if p)))
        by_node[id(node)] = v
        flat.append(v)
        parent = by_node.get(id(node.parent)) if node.parent else None
        if parent:
            v.parent = parent
            parent.children.append(v)
        else:
            roots.append(v)
    return roots, flat


# --- Vergleich zweier Fassungen ----------------------------------------------------------------

_TOKEN_RE = re.compile(r"\s+|\w+|[^\w\s]")


_DIFF_TOKENS = 20000


def _word_diff(a: str, b: str) -> Markup:
    import difflib
    ta, tb = _TOKEN_RE.findall(a), _TOKEN_RE.findall(b)
    if len(ta) > _DIFF_TOKENS or len(tb) > _DIFF_TOKENS:
        # Riesige Abschnitte nicht Wort für Wort vergleichen (Rechenzeit wächst quadratisch; die Seite ist öffentlich)
        return Markup("<del>") + escape(a) + Markup("</del> <ins>") + escape(b) + Markup("</ins>")
    out = Markup("")
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
        if op == "equal":
            out += escape("".join(ta[i1:i2]))
            continue
        if i2 > i1:
            out += Markup("<del>") + escape("".join(ta[i1:i2])) + Markup("</del>")
        if j2 > j1:
            out += Markup("<ins>") + escape("".join(tb[j1:j2])) + Markup("</ins>")
    return out


def _body_text(v: View) -> str:
    """Text eines Abschnitts ohne Nummer und Überschrift, Absätze „(1)“ in eigenen Zeilen."""
    s = v.section
    text = s.plain
    head = " ".join(x for x in (s.number, s.title) if x)
    if head and text.startswith(head):
        text = text[len(head):].strip()
    return re.sub(r"\s(\(\d+[a-z]?\))\s", r"\n\1 ", text)


def compare(old_md: str, new_md: str, mode: str = "") -> list[dict]:
    """Abschnittsweiser Vergleich: geändert (mit Wortänderungen), neu, entfallen, unverändert."""
    _, old_flat = tree_of(old_md, mode)
    _, new_flat = tree_of(new_md, mode)
    old_by = {v.section.anchor: v for v in old_flat}
    new_anchors = {v.section.anchor for v in new_flat}
    out = []
    for v in new_flat:
        o = old_by.get(v.section.anchor)
        if o is None:
            out.append({"view": v, "status": "added", "diff": escape(_body_text(v))})
        elif (o.section.plain, o.section.title) != (v.section.plain, v.section.title):
            title_note = (Markup("<del>") + escape(o.section.title) + Markup("</del> ")) if o.section.title != v.section.title else Markup("")
            out.append({"view": v, "status": "changed", "diff": title_note + _word_diff(_body_text(o), _body_text(v))})
        else:
            out.append({"view": v, "status": "same", "diff": None})
    for o in old_flat:
        if o.section.anchor not in new_anchors:
            out.append({"view": o, "status": "removed", "diff": escape(_body_text(o))})
    return out


# --- Querverweise und Kurzschreibweise [[ABK § 4]] ------------------------------------------------

_ref_cache: dict = {"at": 0.0, "map": {}}
SHORT_RE = re.compile(r"\[\[\s*([^\]\n]{1,160}?)\s*\]\]")


def ref_map(db=None) -> dict[str, tuple[str, str, set[str]]]:
    """Abkürzung bzw. Adresse (klein) → (Adresse, Titel, Anker) aller veröffentlichten Texte; 30 s zwischengespeichert."""
    import time as _t
    if _t.monotonic() - _ref_cache["at"] < 30 and _ref_cache["map"]:
        return _ref_cache["map"]
    from .db import SessionLocal
    own = db is None
    db = db or SessionLocal()
    try:
        sections: dict[int, list] = {}
        for row in db.execute(select(LawSection.law_id, LawSection.position, LawSection.anchor,
                                     LawSection.number, LawSection.title).join(LawText)
                              .where(LawText.published.is_(True), LawText.internal.is_(False))):
            sections.setdefault(row.law_id, []).append(row)
        out = {}
        for law in db.scalars(select(LawText).where(LawText.published.is_(True), LawText.internal.is_(False))):
            entry = (law.slug, law.short_title or law.title, RefAnchors(sections.get(law.id, ()), law.body_md or "", law.outline or ""))
            out[law.slug.lower()] = entry
            if law.short_title:
                out[law.short_title.strip().lower()] = entry
    finally:
        if own:
            db.close()
    _ref_cache.update(at=_t.monotonic(), map=out)
    return out


def invalidate_refs() -> None:
    """Nach Änderungen an Texten: Verweise und Wortschatz für Suchvorschläge neu aufbauen."""
    # Reset values as well: monotonic uptime can still be below the TTL just after startup.
    _ref_cache.update(at=0.0, map={})
    _vocab_cache.update(at=0.0, words=[])


def norm_anchor(kind: str, num: str) -> str:
    return _norm_anchor(("art" if kind.lower().startswith("art") else "§") + num)


# Dotted citations and legacy permalink suffixes have the same shape. Never
# infer one from the other: a stored p6-3 may name the second subsection.
_DOTTED_HEADING = re.compile(r"^(?:#{1,6}\s+)?(?:§§?|Art\.|Artikel)\s*\d+\.\d", re.I | re.M)
_DOTTED_LABEL = re.compile(r"^((?:§§?|Art\.|Artikel)\s*\d+(?:\.\d+)+[a-z]?)(?![\w.])", re.I)


class RefAnchors(set):
    """Existing permalinks plus exact, unambiguous citations proved by the source."""
    def __init__(self, sections, markdown="", mode="", *, parsed_nodes=None):
        sections = list(sections)
        super().__init__(section.anchor for section in sections)
        self.dotted = {}
        if not _DOTTED_HEADING.search(markdown):
            return
        stored = {section.position: (section.anchor, section.number, section.title) for section in sections}
        seen = set()
        nodes = parse(markdown, mode).nodes if parsed_nodes is None else parsed_nodes
        for node in nodes:
            if node.kind != "norm" or not node.dotted_number:
                continue
            key = _norm_anchor(node.dotted_number)
            if key in seen:
                self.dotted.pop(key, None)
                continue
            seen.add(key)
            if stored.get(node.position) == (node.anchor, node.number, node.title):
                self.dotted[key] = node.anchor


def _dotted_norm(kind: str | None, num: str) -> bool:
    return bool(kind and ("." in num) and (kind.startswith("§") or kind.lower().startswith("art")))


def _ref_target(kind: str | None, num: str, anchors: set[str]) -> str:
    if _dotted_norm(kind, num):
        return getattr(anchors, "dotted", {}).get(norm_anchor(kind, num), "")
    return _pick(ref_anchors(kind, num), anchors)


_REF_WORDS = r"(?:§§?|Art\.|Artikel|Ziffer|Ziff\.|Nr\.|Nummer|Punkt|Regel|Klausel|Abschnitt|Anlage|Anhang)"
_TARGET_RE = re.compile(r"^(?P<name>.*?)\s*(?:(?P<kind>" + _REF_WORDS + r")\s*(?P<num>\d+(?:\.\d+)*[a-z]?)(?P<rest>(?:\s.*)?)"
                        r"|(?<!\S)(?P<bare>\d+(?:\.\d+)*[a-z]?)\.?)?$")


def ref_anchors(kind: str | None, num: str) -> list[str]:
    """Mögliche Sprungmarken zu „§ 4“, „Art. 3“, „Ziffer 3“, „Nr. 3.2“, „Abschnitt 4“ oder „3.2“ – in dieser
    Reihenfolge versucht. Bezeichnung und Nummer passen auch zu reinen Nummern („Ziffer 3“ → „3.“)."""
    kind = (kind or "").strip()
    if kind.startswith("§") or kind.lower().startswith("art"):
        return [] if _dotted_norm(kind, num) else [norm_anchor(kind, num)]
    num = num.rstrip(".")
    word = _canon(kind) if kind else ""
    out = [unit_anchor(word, num)] if word else []
    out.append(unit_anchor("num", num))
    if not word:
        out += [unit_anchor(w, num) for w in ("ziffer", "nr", "punkt", "regel", "klausel", "abschnitt")]
    return out


def _pick(candidates: list[str], anchors: set[str]) -> str:
    """Erste vorhandene Sprungmarke; Abschnitte als Gliederung tragen ggf. ein Präfix der Oberebene."""
    for a in candidates:
        if a in anchors:
            return a
    for a in candidates:
        hit = next((x for x in sorted(anchors) if x.endswith("-" + a)), None)
        if hit:
            return hit
    return ""


def resolve_ref(inner: str, own: tuple[str, set[str]] | None, refs: dict, base: str = "/recht") -> tuple[str | None, str]:
    """Ziel eines ausdrücklich gesetzten Verweises [[…]] → (Adresse oder None, angezeigter Text).

    [[§ 4]] / [[§ 4 Abs. 2]]   eigener Text (own = (Adresse, Anker)), Paragraf muss existieren
    [[GemO § 24]] / [[GemO]]   anderer veröffentlichter Text (Kürzel oder Adresse), Paragraf optional
    [[GemO § 24|Text]]         mit eigenem Linktext
    [[Ziffer 3]] / [[Nr. 3.2]] / [[3.2]] / [[VERTRAG Abschnitt 4]]   Einzelvorschriften ohne § (Verträge, Regeln)
    """
    target, _sep, label = inner.partition("|")
    target, label = target.strip(), (label.strip() or target.strip())
    m = _TARGET_RE.match(target)
    if not m or not target:
        return None, label
    name, num = m.group("name").strip(), m.group("num") or m.group("bare")
    if not name:
        anchor = _ref_target(m.group("kind"), num, own[1]) if own is not None and num else ""
        if not anchor:
            return None, label
        return f"{base}/{own[0]}/{anchor}", label
    entry = refs.get(name.lower())
    if entry is None and num and not m.group("kind"):
        entry = refs.get(f"{name} {num}".lower())   # Kürzel mit Zahl, z. B. „BauGB 2“ – dann ohne Sprungmarke
        num = None if entry else num
    if entry is None:
        return None, label
    slug, _title, anchors = entry
    anchor = _ref_target(m.group("kind"), num, anchors) if num else ""
    if num and not anchor:
        return None, label
    return f"{base}/{slug}" + (f"/{anchor}" if anchor else ""), label


def link_refs(html: str, own_slug: str, own_anchors: set[str], base: str = "/recht") -> Markup:
    """Verweise nur dort verlinken, wo sie im Markdown ausdrücklich gesetzt sind: [[§ 4]], [[GemO § 24]],
    [[GemO § 24|Gemeindeordnung]] (siehe resolve_ref). Normaler Text wie „§ 4“ wird nie automatisch verlinkt –
    so entstehen keine falschen Ziele. Nicht auflösbare Verweise bleiben als Text (ohne Klammern) stehen."""
    if "[[" not in html:
        return Markup(html)
    refs = ref_map()
    parts = re.split(r"(<[^>]+>)", html)
    out, in_link = [], 0
    for part in parts:
        if part.startswith("<"):
            low = part[:3].lower()
            if low == "<a " or low == "<a>":
                in_link += 1
            elif part.lower().startswith("</a"):
                in_link = max(0, in_link - 1)
            out.append(part)
            continue
        if in_link or "[[" not in part:
            out.append(part)
            continue

        def repl(m):
            href, label = resolve_ref(htmllib.unescape(m.group(1)), (own_slug, own_anchors), refs, base)
            if href is None:
                return str(escape(label))
            return f'<a class="law-ref" href="{escape(href)}" data-preview="{escape(href)}">{escape(label)}</a>'
        out.append(SHORT_RE.sub(repl, part))
    return Markup("".join(out))


def broken_refs(md: str, own_slug: str, own_anchors: set[str]) -> list[str]:
    """Verweise [[…]] im Quelltext, die ins Leere zeigen (für Hinweise im Editor)."""
    refs = ref_map()
    return [m.group(0) for m in SHORT_RE.finditer(md or "")
            if resolve_ref(m.group(1), (own_slug, own_anchors), refs)[0] is None][:20]


def shortcodes(escaped: str, base: str = "/recht") -> str:
    """[[HStS § 4]], [[HStS]] oder [[hundesteuersatzung § 4 Abs. 2|Hundesteuer]] in (bereits maskiertem) Text
    außerhalb der Rechtstexte (Formulare, Anträge) als Link mit Vorschau. Unbekannte Ziele bleiben als Klartext."""
    if "[[" not in escaped:
        return escaped
    refs = ref_map()

    def repl(m):
        href, label = resolve_ref(htmllib.unescape(m.group(1)), None, refs, base)
        if href is None:
            return str(escape(label))
        return f'<a class="law-ref" href="{escape(href)}" data-preview="{escape(href)}" target="_blank" rel="noopener">{escape(label)}</a>'
    return SHORT_RE.sub(repl, escaped)


# --- Vorschläge (Tippfehler, Eingabe) -------------------------------------------------------------

_vocab_cache: dict = {"at": 0.0, "words": []}


def _vocabulary(db) -> list[str]:
    import time as _t
    if _t.monotonic() - _vocab_cache["at"] < 120 and _vocab_cache["words"]:
        return _vocab_cache["words"]
    seen: dict[str, int] = {}
    for title, plain in db.execute(select(LawSection.title, LawSection.plain).join(LawText)
                                   .where(LawText.published.is_(True), LawText.internal.is_(False)).limit(20000)):
        for w in re.findall(r"[A-Za-zÄÖÜäöüß]{4,}", f"{title} {plain}"):
            key = w.lower()
            seen[key] = seen.get(key, 0) + 1
    for t, st in db.execute(select(LawText.title, LawText.short_title).where(LawText.published.is_(True), LawText.internal.is_(False))):
        for w in re.findall(r"[A-Za-zÄÖÜäöüß]{2,}", f"{t} {st}"):
            seen[w.lower()] = seen.get(w.lower(), 0) + 5
    words = sorted(seen, key=lambda k: -seen[k])[:30000]
    _vocab_cache.update(at=_t.monotonic(), words=words)
    return words


def did_you_mean(db, query: str) -> str:
    """Für Wörter ohne Treffer das ähnlichste Wort aus allen Texten vorschlagen („Hundsteuer“ → „Hundesteuer“)."""
    import difflib
    vocab = _vocabulary(db)
    known = set(vocab)
    changed, out = False, []
    for w in terms(query):
        if _CITATION_RE.fullmatch(w) or w.isdigit() or w.lower() in known:
            out.append(w)
            continue
        close = difflib.get_close_matches(w.lower(), vocab, n=1, cutoff=0.75)
        if close:
            out.append(close[0][:1].upper() + close[0][1:] if w[:1].isupper() else close[0])
            changed = True
        else:
            out.append(w)
    return " ".join(out) if changed else ""


def quick(db, query: str, published_only: bool = True, limit: int = 8, include_internal: bool = False) -> list[dict]:
    """Vorschläge beim Tippen: Titel, Abkürzungen und Einzelvorschriften („§ 3 HS“, „Ziffer 4 Vertrag“)."""
    q = (query or "").strip()
    if len(q) < 2:
        return []
    qualified = paragraph_citation(q)
    if qualified:
        _, matches = search(db, q, published_only=published_only, limit=limit, include_internal=include_internal)
        return [
            {"label": f"{sec.number} Abs. {qualified[1]} – {sec.law.short_title or sec.law.title} (öffnet ganze Vorschrift)",
             "slug": sec.law.slug, "anchor": sec.anchor}
            for sec, _ in matches
        ]
    like = f"%{q}%"
    out = []
    lq = select(LawText).where(or_(LawText.title.ilike(like), LawText.short_title.ilike(like)))
    if not include_internal: lq = lq.where(LawText.internal.is_(False))
    if published_only:
        lq = lq.where(LawText.published.is_(True))
    for law in db.scalars(lq.order_by(LawText.title).limit(limit)):
        out.append({"label": law.title + (f" ({law.short_title})" if law.short_title else ""), "slug": law.slug, "anchor": ""})
    m = re.match(r"^(" + _REF_WORDS + r"|Art)\s*(\d+(?:\.\d+)*[a-z]?)\s*(.*)$", q)
    if m and len(out) < limit:
        sq = select(LawSection).join(LawText).where(LawSection.kind == "norm",
                                                    LawSection.anchor.in_(ref_anchors(m.group(1), m.group(2))))
        rest = m.group(3).strip()
        if rest:
            sq = sq.where(or_(LawText.short_title.ilike(f"%{rest}%"), LawText.title.ilike(f"%{rest}%")))
        if not include_internal: sq = sq.where(LawText.internal.is_(False))
        if published_only:
            sq = sq.where(LawText.published.is_(True))
        for sec in db.scalars(sq.limit(limit - len(out))):
            out.append({"label": f"{sec.number} {sec.title} – {sec.law.short_title or sec.law.title}".strip(),
                        "slug": sec.law.slug, "anchor": sec.anchor})
    elif len(out) < limit:
        sq = select(LawSection).join(LawText).where(LawSection.kind == "norm", LawSection.title.ilike(like))
        if not include_internal: sq = sq.where(LawText.internal.is_(False))
        if published_only:
            sq = sq.where(LawText.published.is_(True))
        for sec in db.scalars(sq.limit(limit - len(out))):
            out.append({"label": f"{sec.number} {sec.title} – {sec.law.short_title or sec.law.title}",
                        "slug": sec.law.slug, "anchor": sec.anchor})
    return out[:limit]


def check_outline(parsed: Parsed) -> list[str]:
    """Hinweise zur erkannten Gliederung: leere Einzelvorschriften, doppelte Nummern, Lücken in der Zählung."""
    out = []
    seen: dict[str, int] = {}
    last = None
    for n in parsed.nodes:
        if n.kind != "norm":
            continue
        if not n.plain:
            out.append(f"{n.number} hat keinen Text.")
        key = n.number.replace(" ", "").lower()
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 2:
            out.append(f"{n.number} kommt mehrfach vor.")
        m = re.search(r"(\d+)", n.number)
        num = int(m.group(1)) if m else None
        if num is not None and last is not None and num not in (last, last + 1) and not re.search(r"\d+\s*[a-z]\b", n.number):
            out.append(f"Nach {last} folgt {n.number} – fehlt etwas oder ist die Reihenfolge falsch?")
        if num is not None:
            last = num
    if parsed.nodes and not any(n.kind == "norm" for n in parsed.nodes) and len(parsed.nodes) < 2:
        out.append("Keine Einzelvorschriften (§, Artikel, Ziffern …) erkannt – der Text wird als ein Block angezeigt.")
    return out[:20]


# --- Rechtsgrundlagen an Online-Anträgen --------------------------------------------------------

def clean_form_refs(db, law_ids: list, paras: list) -> list[dict]:
    """Auswahl aus dem Antragsformular: [(Rechtstext, „§ 4“ oder „Art. 3“ oder leer)] → gespeicherte Liste."""
    out = []
    for raw_id, para in zip(law_ids, paras):
        if not str(raw_id).isdigit():
            continue
        law = db.get(LawText, int(raw_id))
        if law is None:
            continue
        para = " ".join(str(para or "").split())[:40]
        m = re.match(r"^(" + _REF_WORDS + r"|Art)?\s*(\d+(?:\.\d+)*[a-z]?)", para)
        anchor = ""
        if m:
            anchors = {s.anchor for s in law.sections}
            cands = ref_anchors(m.group(1), m.group(2)) if m.group(1) else \
                [norm_anchor("§", m.group(2))] + ref_anchors(None, m.group(2))   # nur Zahl: § bevorzugt
            kind, number = m.group(1), m.group(2)
            if _dotted_norm(kind, number):
                targets = RefAnchors(law.sections, law.body_md or "", law.outline or "")
                anchor = _ref_target(kind, number, targets)
            elif not kind and "." in number:
                targets = RefAnchors(law.sections, law.body_md or "", law.outline or "")
                norm = _ref_target("§", number, targets)
                unit = _pick(ref_anchors(None, number), anchors)
                anchor = "" if norm and unit and norm != unit else (norm or unit)
            else:
                anchor = _pick(cands, anchors) or (cands[0] if cands and not anchors else "")
        out.append({"law_id": law.id, "anchor": anchor, "para": para})
    return out[:10]


def form_refs(db, form, base: str = "/recht") -> list[dict]:
    """Rechtsgrundlagen eines Antrags zum Anzeigen: [{label, url, preview}] – nur veröffentlichte Texte."""
    import json as _json
    try:
        refs = _json.loads(getattr(form, "legal_json", "") or "[]")
    except ValueError:
        return []
    out = []
    for r in refs if isinstance(refs, list) else []:
        law = db.get(LawText, r.get("law_id")) if isinstance(r, dict) and isinstance(r.get("law_id"), int) else None
        if law is None or not law.published or law.internal:
            continue
        anchors = {s.anchor for s in law.sections}
        url = f"{base}/{law.slug}" + (f"/{r['anchor']}" if r.get("anchor") in anchors else "")
        label = (f"{r['para']} " if r.get("para") else "") + (law.short_title or law.title)
        out.append({"label": label, "title": law.title, "url": url})
    return out

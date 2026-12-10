"""Evidence-only deterministic metadata hints for municipal legal documents.

LLMs may miss obvious headings/dates, especially on local 24–30B models.
These hints complement (never overwrite) model output; no legal interpretation.
"""
import re

from . import laws_meta
from .law_ai_toc import toc_ranges, in_toc

_SPACE = r"[ \t\r\n\u00a0\u202f]"
_GAP = rf"{_SPACE}{{1,16}}"
_GAP_OR_EMPTY = rf"{_SPACE}{{0,16}}"
# Full month names are accepted only in the same direct event patterns as
# numeric dates. Keep the unmodified OCR text and validate the calendar date.
_MONTH = r"(?:Januar|Februar|März|Maerz|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)"
_DATE = (
    r"(?P<date>[0-3]?\d\.[ \t\u00a0\u202f]{0,8}[01]?\d\.[ \t\u00a0\u202f]{0,8}\d{4}"
    rf"|\d{{4}}-[01]?\d-[0-3]?\d"
    rf"|[0-3]?\d\.{_GAP}{_MONTH}{_GAP}\d{{4}})(?!\w)"
)
_DATE_AFTER = rf"(?:am|zum|mit{_GAP}(?:Wirkung{_GAP}vom|Ablauf{_GAP}des))"
_EVENTS = (
    ("issued_on", rf"\bAusgefertigt{_GAP}(?:am{_GAP})?{_DATE}"),
    ("issued_on", rf"\bAusfertigung(?:sdatum)?{_GAP_OR_EMPTY}:{_GAP_OR_EMPTY}{_DATE}"),
    ("valid_from", rf"\b(?:tritt|treten){_GAP}{_DATE_AFTER}{_GAP}{_DATE}{_GAP}in{_GAP}Kraft\b"),
    ("valid_from", rf"\b(?:gilt|gelten|gültig){_GAP}ab{_GAP}{_DATE}"),
    ("valid_from", rf"\bInkrafttreten{_GAP_OR_EMPTY}:{_GAP_OR_EMPTY}{_DATE}"),
    ("valid_until", rf"\b(?:tritt|treten){_GAP}{_DATE_AFTER}{_GAP}{_DATE}{_GAP}(?:außer|ausser){_GAP}Kraft\b"),
    ("valid_until", rf"\b(?:gilt|gelten|gültig|befristet){_GAP}bis{_GAP}{_DATE}"),
    ("valid_until", rf"\bAu(?:ß|ss)erkrafttreten{_GAP_OR_EMPTY}:{_GAP_OR_EMPTY}{_DATE}"),
)
_EVENT_PATTERNS = [(field, re.compile(pattern, re.IGNORECASE)) for field, pattern in _EVENTS]
_UNSAFE_DATE_PREFIX = re.compile(
    rf"\b(?:nicht|kein(?:e|en|em|er|es)?|ohne|voraussichtlich|vorläufig){_SPACE}+$",
    re.IGNORECASE,
)
# Attached reservations can follow punctuation, an OCR line break, or an
# adversative connector. Do not span a sentence boundary.
_UNCERTAIN_SUFFIX = re.compile(
    rf"^{_SPACE}*(?:[,(\[–—-]{_SPACE}*){{0,2}}"
    rf"(?:(?:aber|jedoch|allerdings|hingegen){_GAP})?"
    rf"(?:nicht|sofern|wenn|falls|vorbehaltlich|oder|bzw|beziehungsweise|nur|"
    rf"voraussichtlich|vorläufig|frühestens|spätestens)\b",
    re.IGNORECASE,
)

DATE_FIELDS = frozenset(field for field, _ in _EVENTS)
# Preserve sentence context across single OCR line breaks. A period in
# "1. März" is not a sentence boundary; a final period after a year can be.
_SENTENCE_BOUNDARY = re.compile(
    r"[!?;](?=\s)|(?:(?<!\d)|(?<=\b\d{4}))\.(?=\s+[A-ZÄÖÜ])|\r?\n[ \t]*\r?\n"
)
_CONDITIONAL_PREFIX = re.compile(
    rf"(?:^|[,:(\n]){_SPACE}*(?:(?:nur{_GAP})?(?:wenn|falls|sofern|soweit)|vorbehaltlich|vorausgesetzt|"
    rf"unter{_GAP}der{_GAP}Voraussetzung)\b",
    re.IGNORECASE,
)


_GENERIC_VALIDITY = re.compile(r"(?:gilt|gelten|gültig|befristet)\b", re.IGNORECASE)
_OTHER_VALIDITY_SUBJECT = re.compile(
    r"\b(?:(?:antrags|abgabe|anmelde|bewerbungs|zahlungs|übergangs)?frist(?:en)?|"
    r"(?:antrags|anmelde|bewerbungs|zahlungs)zeitraum|"
    r"gebühr(?:en)?|bewilligung|genehmigung|erlaubnis)\b", re.IGNORECASE,
)


def _sentence_prefix(source: str, start: int) -> str:
    prefix = source[max(0, start - 1000):start]
    sentence_start = 0
    for boundary in _SENTENCE_BOUNDARY.finditer(prefix):
        sentence_start = boundary.end()
    return prefix[sentence_start:]


def _has_preposed_condition(prefix: str) -> bool:
    return any("," in prefix[match.end():] for match in _CONDITIONAL_PREFIX.finditer(prefix))


def date_quote_offsets(events, field, value, quote_offsets, quote_length) -> list[int]:
    """Return only exact quote occurrences that contain the requested event."""
    spans = [(start, end) for event, date, start, end in events
             if (event, date) == (field, value)]
    return [pos for pos in quote_offsets
            if any(pos <= start and end <= pos + quote_length for start, end in spans)]


_KIND = re.compile(r"(?i)\b((?:Haupt|Gebühren|Haushalts)?satzung|Verordnung|Richtlinie|Dienstanweisung|Geschäftsordnung|Bekanntmachung|Gesetz|Vertrag)\b")


def date_events(source: str, spans: list | None = None) -> list[tuple[str, str, int, int]]:
    """Locate only direct date/event pairs; no inference from adjacent events.

    Offsets cover the full link between event and date, not just the number.
    Use the original text to recognize negation even if an LLM omits it from a citation.
    """
    if spans is None:
        spans = toc_ranges(source)
    events = []
    for field, pattern in _EVENT_PATTERNS:
        for match in pattern.finditer(source):
            start, end = match.span()
            if (in_toc(start, end, spans) or _UNSAFE_DATE_PREFIX.search(source[max(0, start - 60):start])
                    or _UNCERTAIN_SUFFIX.match(source[end:end + 60])):
                continue
            prefix = _sentence_prefix(source, start)
            if _has_preposed_condition(prefix):
                continue
            # A local rule's dates are not dates of the whole instrument.
            # Only guard generic "gilt ab/bis" phrases, not explicit events.
            if _GENERIC_VALIDITY.match(source, start) and _OTHER_VALIDITY_SUBJECT.search(prefix):
                continue
            value = laws_meta.parse_date(match["date"])
            if value:
                events.append((field, value, start, end))
    return sorted(events, key=lambda event: event[2])


def hints(source: str, *, allow_header: bool = True, dates=None) -> list[dict[str, str]]:
    spans = toc_ranges(source)
    found = {}
    offset = 0
    for index, raw in enumerate(source.splitlines(keepends=True)):
        line = raw.strip()
        if in_toc(offset, offset + len(raw.rstrip("\r\n")), spans):
            offset += len(raw)
            continue
        if not line:
            offset += len(raw)
            continue
        # Title only from the document's opening header, not later citations.
        if allow_header and index < 16 and "title" not in found:
            match = re.fullmatch(r"#\s+(.{8,200})", line)
            if match and not line.lower().endswith("inhaltsverzeichnis"):
                found["title"] = {"field": "title", "value": match.group(1), "evidence": line}
            elif (index < 10 and len(line) >= 18 and len(line) <= 200
                  and _KIND.search(line) and not line.startswith(("§", "(", "-", "*"))
                  and not line.endswith((".", ":", ";"))
                  and "inhaltsverzeichnis" not in line.casefold()):
                found["title"] = {"field": "title", "value": line, "evidence": line}
        if allow_header and index < 26 and "doc_type" not in found:
            match = _KIND.search(line)
            if match:
                kind = match.group(1).casefold()
                key = {"geschäftsordnung": "geschaeftsordnung"}.get(kind,
                      "satzung" if kind.endswith("satzung") else kind)
                found["doc_type"] = {"field": "doc_type", "value": key,
                                     "evidence": line[:300]}
        offset += len(raw)

    # Keep a distinct alternative per field so it is shown as a conflict, not hidden.
    date_hints = []
    seen = {}
    for field, value, start, end in (dates if dates is not None else date_events(source, spans)):
        values = seen.setdefault(field, set())
        if value in values or len(values) >= 2:
            continue
        values.add(value)
        date_hints.append({"field": field, "value": value, "evidence": source[start:end]})
    return list(found.values()) + date_hints

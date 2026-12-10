"""Identify *document navigation* rather than legal provisions in OCR imports.

Offsets are source-character positions, not rendered Markdown positions.
A detected contents block is never deleted from the original; AI suggestions
must use the real provisions that follow it.
"""
import re

_TOC_TITLE = re.compile(r"^\s{0,3}(?:#{1,5}\s*)?(?:inhaltsverzeichnis|inhalt|übersicht der regelungen|gliederungsübersicht)\s*:?[\s#]*$", re.I)
_TOC_ENTRY = re.compile(
    r"^\s*(?:#{1,5}\s+)?(?:(?P<section_sign>§{1,2})\s*(?P<section>\d+[a-z]?)"
    r"|(?:Art\.|Artikel)\s*(?P<article>\d+[a-z]?)|(?:Teil|Kapitel|Abschnitt|Anlage|Buch)\s+[\dIVX]+)",
    re.I,
)
_NUMBERED_PARAGRAPH = re.compile(r"^\s*\(\d{1,3}[a-z]?\)[ \t\u00a0]+\S", re.I)
# OCR may emit leaders as separate punctuation tokens (including NBSP).
_PAGE_SUFFIX = re.compile(r"(?:\.(?:[ \t\u00a0]*\.){2,}|…(?:[ \t\u00a0]*…)+|\s{2,}|\s+Seite\s+)\s*\d{1,4}\s*$", re.I)
_PAGE_SUFFIX_WINDOW = 160
_BODY_START = re.compile(r"^\s{0,3}(?:#{1,5}\s+)?(?:präambel|eingangsformel|aufgrund\s+des|der\s+(?:gemeinderat|stadtrat|verbandsgemeinderat))\b", re.I)


def _page_suffix(line: str) -> re.Match[str] | None:
    return _PAGE_SUFFIX.search(line, max(0, len(line) - _PAGE_SUFFIX_WINDOW))


def _starts_numbered_paragraph(line: str) -> bool:
    line = line.strip()
    return bool(_NUMBERED_PARAGRAPH.match(line) and not _page_suffix(line))


def _provision_number(entry: re.Match[str]) -> tuple[str, str] | None:
    if number := entry.group("article"):
        return "article", number.lower()
    if entry.group("section_sign") == "§":
        return "section", entry.group("section").lower()
    return None


def toc_ranges(source: str) -> list[tuple[int, int]]:
    """Return conservative navigational intervals in full-source coordinates.

    Stop before the repeated first entry (actual paragraph), preamble or when
    the scanned listing becomes prose; never consume a whole short document.
    """
    lines = source.splitlines(keepends=True)
    offsets = []
    offset = 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)
    spans = []
    for start, line in enumerate(lines):
        if not _TOC_TITLE.fullmatch(line.strip()) or start >= len(lines) - 2:
            continue
        first = None
        entries = 0
        page_entries = 0
        first_paged_provision = None
        repeated = False
        blank_after_entries = False
        end = start + 1
        for index in range(start + 1, min(len(lines), start + 130)):
            clean = lines[index].strip()
            if _BODY_START.match(clean):
                break
            if _TOC_TITLE.fullmatch(clean) and index > start + 1:
                break
            entry = _TOC_ENTRY.match(clean)
            # Page leaders are only meaningful at the line end. Avoid rescanning
            # long OCR prose, and keep the original offsets and text intact.
            suffix = _page_suffix(clean)
            # A repeated entry is most likely the beginning of the real law.
            heading = clean[:suffix.start()].strip() if suffix else clean
            token = re.sub(r"^#{1,6}\s+", "", heading)
            if not clean and entries >= 2:
                blank_after_entries = True
            if entry and entries >= 2 and blank_after_entries and not suffix:
                break
            if entry and first and token == first and entries >= 2:
                repeated = True
                break
            # The TOC sometimes abbreviates the first heading or uses "Art.".
            # Require two paged rows plus a numbered paragraph before trusting
            # the matching provision number without exact heading text.
            if (entry and not suffix and page_entries >= 2 and first_paged_provision
                    and _provision_number(entry) == first_paged_provision
                    and index + 1 < len(lines) and _starts_numbered_paragraph(lines[index + 1])):
                break
            if entry:
                entries += 1
                if suffix:
                    page_entries += 1
                    if first_paged_provision is None:
                        first_paged_provision = _provision_number(entry)
                if first is None:
                    first = token
            elif clean and entries >= 2 and not (
                    suffix or re.match(r"^\d{1,4}\s*$", clean)):
                break
            end = index + 1
        if entries >= 2 and (page_entries >= 1 or repeated):
            spans.append((offsets[start], offsets[end] if end < len(lines) else len(source)))
    return spans


def in_toc(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= start and end <= b for a, b in spans)


def iter_source_offsets(source: str, quote: str):
    """Yield every literal occurrence, including overlapping ones."""
    if not quote:
        return
    at = 0
    while (idx := source.find(quote, at)) >= 0:
        yield idx
        at = idx + 1


def source_line_offsets(source: str, quote: str) -> list[int]:
    """Return each occurrence (including repeated TOC listings)."""
    return list(iter_source_offsets(source, quote))


def heading_line_offsets(source: str, quote: str) -> list[int]:
    """Match a whole heading line, with exact source offsets and optional indentation."""
    if not quote.strip() or quote.splitlines() != [quote]:
        return []
    positions = []
    start = 0
    title = quote.strip()
    for line in source.splitlines(keepends=True):
        if line.strip() == title and (position := line.find(quote)) >= 0:
            positions.append(start + position)
        start += len(line)
    return positions


def preferred_quote_offset(source: str, quote: str) -> int | None:
    spans = toc_ranges(source)
    non_toc = (p for p in iter_source_offsets(source, quote)
               if not in_toc(p, p + len(quote), spans))
    first = next(non_toc, None)
    return first if next(non_toc, None) is None else None

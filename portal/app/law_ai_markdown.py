"""Conservative TAKT Ortsrecht Markdown diagnostics and formatting proposals.

This module does not rewrite legal content or save documents. The output is a
reviewable suggestion only; applying it requires an explicit user action.
"""
import re

from . import laws, law_ai_toc

_NORMALIZE_MAX = 2_000_000
_HEAD = re.compile(r"^\s{0,3}#{1,6}\s+")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
# A citation at the start of a wrapped line is not a heading. In particular,
# references to a subdivision or to another regulation remain source prose.
_REFERENCE = re.compile(
    r"^(?:abs(?:atz)?\.?|satz|nr\.?|nummer|buchst(?:abe)?\.?|"
    r"alternative|halbsatz|variante|i\s*\.\s*v\s*\.\s*m\s*\.|"
    r"gilt|gelten|findet|finden|bleibt|bleiben|ist|sind|wird|werden)\b"
    r"|\b(?:gilt|gelten|findet|finden|ist anzuwenden|sind anzuwenden)\b",
    re.I,
)
_PROSE_START = re.compile(
    r"^(?:\(\d+[a-z]?\)|\d+\.(?:\s|$)|[a-z]\)|"
    r"Der\b|Die\b|Das\b|Den\b|Dem\b|Diese[rsn]?\b|"
    r"Ein(?:e[rsnm]?)?\b|Im\b|In\b|Für\b|Bei\b|"
    r"Es\b|Wer\b|Soweit\b|Wenn\b|Anträge\b)", re.I,
)


def _looks_like_title(value: str) -> bool:
    return bool(value and value[0].isupper() and len(value) <= 100
                and not value.endswith((".", ";", ",", ":", "!", "?"))
                and not _REFERENCE.search(value))



def review(markdown: str) -> dict:
    """Return a lossless heading-only proposal and real parser diagnostics."""
    if not isinstance(markdown, str) or not markdown.strip():
        raise ValueError("Bitte zuerst einen Rechtstext eingeben.")
    if len(markdown.encode("utf-8")) > _NORMALIZE_MAX:
        raise ValueError("Der Entwurf ist zu groß (maximal 2 MB).")
    source = markdown.replace("\r\n", "\n").replace("\r", "\n")
    lines = source.split("\n")
    output = list(lines)
    navigation = law_ai_toc.toc_ranges(source)
    suggestions = []
    fence = None
    line_offset = 0
    for index, line in enumerate(lines):
        position = line_offset
        line_offset += len(line) + 1
        if law_ai_toc.in_toc(position, position + len(line), navigation):
            continue
        match = _FENCE.match(line)
        if match:
            char = match.group(1)[0]
            if fence is None:
                fence = char
            elif fence == char:
                fence = None
            continue
        if fence or _HEAD.match(line) or line.startswith(("    ", "\t")):
            continue
        text = line.strip()
        previous = lines[index - 1].strip() if index else ""
        following = lines[index + 1].strip() if index + 1 < len(lines) else ""
        if not text or len(text) > 120:
            continue
        norm = laws.NORM_RE.match(text)
        group = laws.GROUP_RE.match(text)
        norm_title = norm.group("title").strip() if norm else ""
        next_heading = bool(laws.NORM_RE.match(following) or laws.GROUP_RE.match(following))
        # OCR often provides no empty lines at all. For a compact heading
        # require a bounded noun-like title AND independent structural
        # evidence: a new body sentence, numbered text, or the next heading.
        if (norm and _looks_like_title(norm_title)
                and (not following or next_heading or _PROSE_START.match(following))):
            level = 3
        elif (group and (not group.group("title").strip() or
                         _looks_like_title(group.group("title").strip()))
                and (next_heading or (not following and not previous))):
            level = 2
        else:
            continue
        output[index] = "#" * level + " " + line
        suggestions.append({"line": index + 1, "level": level, "text": text[:120]})
    proposed = "\n".join(output)
    parsed = laws.parse(proposed)
    issues = list(laws.check_outline(parsed))
    if navigation:
        issues.append("Inhaltsverzeichnis erkannt: Einträge dort werden nicht als echte Vorschriften formatiert.")
    title_lines = []
    open_fence = None
    for number, raw in enumerate(lines, 1):
        fence_match = _FENCE.match(raw)
        if fence_match:
            mark = fence_match.group(1)[0]
            open_fence = None if open_fence == mark else mark
            continue
        if open_fence:
            continue
        heading_match = laws.HEADING_RE.match(raw)
        if not heading_match:
            continue
        depth, heading = len(heading_match.group(1)), heading_match.group(2)
        if depth == 1:
            title_lines.append(number)
        if laws.NORM_RE.match(heading) and depth != 3:
            issues.append(f"Zeile {number}: Einzelvorschrift sollte ### verwenden.")
        if laws.GROUP_RE.match(heading) and depth == 1:
            issues.append(f"Zeile {number}: Gliederungsabschnitt sollte ## verwenden.")
    if open_fence:
        issues.append("Ein Markdown-Codeblock ist nicht geschlossen.")
    if len(title_lines) > 1:
        issues.append("Mehrere Überschriften der Ebene # erkannt; Dokumenttitel prüfen.")
    if not parsed.title:
        issues.insert(0, "Kein eindeutiger Dokumenttitel erkannt. Verwende # Titel.")
    if not parsed.nodes:
        issues.append("Keine Gliederungsüberschriften erkannt.")
    if not any(node.kind == "norm" for node in parsed.nodes):
        issues.append("Keine Einzelvorschriften erkannt: Gliederung und Unterste-Ebene-Einstellung prüfen.")
    # A formatting suggestion may add markers, never alter source words.
    def remove_added_markers(candidate: str) -> str:
        updated = candidate.split("\n")
        for item in suggestions:
            idx = item["line"] - 1
            updated[idx] = updated[idx][item["level"] + 1:]
        return "\n".join(updated)
    assert remove_added_markers(proposed) == source
    return {
        "proposed_md": proposed,
        "changed": bool(suggestions),
        "suggestions": suggestions[:100],
        "suggestion_count": len(suggestions),
        "diagnostics": issues[:30],
        "title": parsed.title,
        "norms": parsed.norms,
        "groups": parsed.groups,
        "contents_blocks": len(navigation),
        "note": "Nur Formatierungsvorschlag. Vor Übernahme jede Überschrift mit dem Original abgleichen.",
    }

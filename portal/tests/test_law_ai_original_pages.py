"""PDF-page provenance uses the same kind of anchor as each KI stage."""
import pytest

from app import law_ai_coverage, routes_law_ai
from app.law_ai_agents import source_hash

HEADING = "§ 2 Gebühren"


def _source_pages(*texts):
    source = "\n\n".join(texts)
    digest = source_hash(source)
    pages = []
    start = 0
    for number, text in enumerate(texts, 1):
        end = start + len(text)
        pages.append({"page": number, "markdown_sha256": digest, "markdown_range": [start, end]})
        start = end + 2
    return source, pages, digest


def test_page_of_real_heading_survives_prose_mentions_without_certifying_plain_evidence():
    source, pages, digest = _source_pages(f"🔎 Siehe {HEADING}.", f"  {HEADING}\n(1) Die Gebühr beträgt 15 €.")
    parts = [(section, {"headings": [{"quote": HEADING, "level": 3}]}, False)
             for section in law_ai_coverage.sections(source)]
    outline = law_ai_coverage.aggregate("law_structure", parts, source, "advanced")
    heading, = outline["headings"]
    assert heading["source_start"] == source.rindex(HEADING)
    assert heading["quote_occurrences"] == 1
    # The same bytes do not uniquely identify an arbitrary finding/field.
    findings = [{"quote": HEADING, "source_start": heading["source_start"],
                 "source_end": heading["source_end"], "quote_occurrences": 1}]
    fields = [{**findings[0], "evidence": HEADING}]
    routes_law_ai._attach_original_pages(
        {"structure": outline, "verification": {"findings": findings}, "metadata": {"fields": fields}},
        pages, source, digest,
    )
    assert heading.get("original_pdf_page") == 2
    assert "original_pdf_page" not in findings[0]
    assert "original_pdf_page" not in fields[0]


@pytest.mark.parametrize("first, second", [
    ("Inhaltsverzeichnis\n§ 1 Zweck\n" + HEADING, HEADING + "\n(1) Der Betrag ..."),
    ("Erster Teil\n" + HEADING, HEADING + "\n(1) Der Betrag ..."),
    ("Allgemeines", "Siehe " + HEADING + "."),
])
def test_no_page_for_repeated_headings_or_a_non_heading_anchor(first, second):
    source, pages, digest = _source_pages(first, second)
    start = source.rindex(HEADING)
    item = {"quote": HEADING, "source_start": start, "source_end": start + len(HEADING),
            "quote_occurrences": 1, "original_pdf_page": 99}
    routes_law_ai._attach_original_pages({"structure": {"headings": [item]}}, pages, source, digest)
    assert "original_pdf_page" not in item

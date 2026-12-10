"""TOC-safe evidence and conservative legal heading regression cases."""
import json

import pytest

from app import law_ai_coverage, law_ai_toc
from app.law_ai_agents import validate
from app.law_ai_markdown import review


SOURCE = (
    "# Satzung über Beiträge\n\n"
    "Inhaltsverzeichnis\n"
    "§ 1 Geltungsbereich ........ 2\n"
    "§ 2 Gebühren ................ 3\n\n"
    "§ 1 Geltungsbereich\n"
    "(1) Die Satzung gilt im gesamten Gebiet.\n\n"
    "§ 2 Gebühren\n"
    "(1) Die Gebühr beträgt 8 Euro.\n\n"
    "Ausgefertigt am 14.10.2026.\n"
    "Diese Satzung tritt am 01.01.2027 in Kraft.\n"
)


def test_toc_detection_and_body_offsets():
    spans = law_ai_toc.toc_ranges(SOURCE)
    assert len(spans) == 1
    toc = SOURCE.index("§ 1 Geltungsbereich ........ 2")
    actual = SOURCE.index("§ 1 Geltungsbereich\n(1)")
    assert law_ai_toc.in_toc(toc, toc + 10, spans)
    assert not law_ai_toc.in_toc(actual, actual + 10, spans)
    assert law_ai_toc.preferred_quote_offset(SOURCE, "§ 1 Geltungsbereich") == actual


def test_markdown_formatter_does_not_promote_toc_entries():
    result = review(SOURCE)
    assert result["contents_blocks"] == 1
    assert "### § 1 Geltungsbereich\n" in result["proposed_md"]
    assert "§ 1 Geltungsbereich ........ 2" in result["proposed_md"]
    assert "### § 1 Geltungsbereich ........ 2" not in result["proposed_md"]


def test_validator_filters_toc_only_headings_and_grounds_real_heading():
    answer = json.dumps({"headings": [
        {"quote": "§ 1 Geltungsbereich ........ 2", "level": 3},
        {"quote": "§ 1 Geltungsbereich", "level": 2},
    ], "warnings": []})
    result = validate("law_structure", answer, SOURCE)
    assert [x["quote"] for x in result["headings"]] == ["§ 1 Geltungsbereich"]
    combined = law_ai_coverage.aggregate(
        "law_structure",
        [(law_ai_coverage.Section(1, 0, len(SOURCE), SOURCE), result, False)],
        SOURCE, "advanced",
    )
    assert combined["headings"][0]["source_start"] == SOURCE.index(
        "§ 1 Geltungsbereich\n(1)")
    assert combined["headings"][0]["quote_occurrences"] == 1


@pytest.mark.parametrize("leader", [". . . . .", ".\u00a0.\u00a0.", "… …"])
def test_scanned_contents_with_spaced_leaders_cannot_become_legal_headings(leader):
    source = SOURCE.replace("........ 2", leader + " 2").replace("................ 3", leader + " 3")
    toc_quote = f"§ 1 Geltungsbereich {leader} 2"
    true_quote = "§ 1 Geltungsbereich"
    source_offset = source.index(true_quote + "\n(1)")
    proposal = review(source)
    assert proposal["contents_blocks"] == 1
    assert toc_quote in proposal["proposed_md"] and "### " + toc_quote not in proposal["proposed_md"]
    assert "### " + true_quote + "\n" in proposal["proposed_md"]
    answer = json.dumps({"headings": [{"quote": toc_quote, "level": 3}, {"quote": true_quote, "level": 3}]})
    result = validate("law_structure", answer, source)
    assert [item["quote"] for item in result["headings"]] == [true_quote]
    combined = law_ai_coverage.aggregate("law_structure", [
        (law_ai_coverage.Section(1, 0, len(source), source), result, False),
    ], source, "advanced")
    assert combined["headings"][0]["source_start"] == source_offset


def test_mixed_ocr_leaders_and_no_blank_line_do_not_hide_first_real_article():
    source = (
        "Satzung über kommunale Gebühren\nInhaltsverzeichnis\n"
        "Artikel 1 Zuständigkeit . . .....2\nArtikel2 Gebühren . . .....3\n"
        "Artikel 1 Zuständigkeit\n(1) Die Gemeinde erfasst die Anträge.\n"
        "Artikel 2 Gebühren\n(1) Die Gebühr beträgt acht Euro."
    )
    body = source.index("Artikel 1 Zuständigkeit\n(1)")
    assert law_ai_toc.toc_ranges(source) == [(source.index("Inhaltsverzeichnis"), body)]
    proposed = review(source)["proposed_md"]
    assert proposed.startswith(source[:body])
    assert proposed[body:].startswith("### Artikel 1 Zuständigkeit\n")


@pytest.mark.parametrize(("contents_entries", "body_heading"), [
    ("§ 1 Zuständigkeit .... 2\n§ 2 Gebühren .... 3\n", "§ 1 Zuständigkeit der Gemeinde"),
    ("Art. 1a Zuständigkeit .... 2\nArt. 2 Gebühren .... 3\n", "Artikel 1a Zuständigkeit der Gemeinde"),
])
def test_shortened_contents_caption_does_not_hide_the_real_first_provision(contents_entries, body_heading):
    intro = "Inhaltsverzeichnis\n" + contents_entries
    source = intro + body_heading + "\n(1) Die Gemeinde erfasst die Anträge.\n"
    assert law_ai_toc.toc_ranges(source) == [(0, len(intro))]
    proposed = review(source)["proposed_md"]
    assert proposed.startswith(intro + "### " + body_heading + "\n")
    toc_quote = contents_entries.splitlines()[0]
    result = validate("law_structure", json.dumps({"headings": [
        {"quote": toc_quote, "level": 3}, {"quote": body_heading, "level": 3},
    ]}), source)
    assert [item["quote"] for item in result["headings"]] == [body_heading]
    assert law_ai_toc.preferred_quote_offset(source, body_heading) == len(intro)


def test_same_number_in_numbered_appendix_without_body_paragraph_remains_contents():
    intro = (
        "Inhaltsverzeichnis\n"
        "§ 1 Zuständigkeit .... 2\n§ 2 Gebühren .... 3\n"
        "Anlage I Mustergebührensatzung .... 5\n§ 1 Geltungsbereich der Anlage\n"
    )
    source = intro + "Aufgrund des Kommunalabgabengesetzes ergeht folgende Satzung.\n"
    assert law_ai_toc.toc_ranges(source) == [(0, len(intro))]


def test_numbered_entrance_to_appendix_with_page_leader_is_not_a_body_paragraph():
    intro = (
        "Inhaltsverzeichnis\n"
        "§ 1 Zuständigkeit .... 2\n§ 2 Gebühren .... 3\n"
        "Anlage I Mustergebührensatzung .... 5\n§ 1 Geltungsbereich der Anlage\n"
        "(1) Formular .... 5\n"
    )
    source = intro + "Aufgrund des Kommunalabgabengesetzes ergeht folgende Satzung.\n"
    assert law_ai_toc.toc_ranges(source) == [(0, len(intro))]


def test_similar_provision_number_does_not_count_as_the_same_contents_entry():
    intro = (
        "Inhaltsverzeichnis\n"
        "§ 1 Zuständigkeit .... 2\n§ 2 Gebühren .... 3\n"
        "§ 1a Geltungsbereich der Anlage\n"
    )
    source = intro + "(1) Übergangsvorschrift der Anlage.\n"
    assert law_ai_toc.toc_ranges(source) == [(0, len(intro))]


def test_a_short_ellipsis_sequence_is_not_sufficient_contents_evidence():
    source = "# Inhalt\n§ 1 Fassung . . 2\n§ 2 Zustand . . 3\nDie Beschreibung folgt.\n"
    assert law_ai_toc.toc_ranges(source) == []


def test_metadata_rejects_date_without_correct_event():
    answer = json.dumps({"fields": [
        {"field": "issued_on", "value": "14.10.2026",
         "evidence": "Ausgefertigt am 14.10.2026."},
        {"field": "valid_from", "value": "14.10.2026",
         "evidence": "Ausgefertigt am 14.10.2026."},
        {"field": "valid_from", "value": "01.01.2027",
         "evidence": "Diese Satzung tritt am 01.01.2027 in Kraft."},
    ]})
    result = validate("law_metadata", answer, SOURCE)
    assert [(x["field"], x["value"]) for x in result["fields"]] == [
        ("issued_on", "2026-10-14"), ("valid_from", "2027-01-01")
    ]


def test_prose_mention_cannot_validate_a_heading_found_only_in_the_contents():
    heading = "§ 2 Geplante Gebühren"
    source = ("Inhaltsverzeichnis\n§ 1 Allgemeines ..... 1\n" + heading +
              "\n\n§ 1 Allgemeines\n(1) Die Ausnahme zu " + heading + " gilt nicht.\n")
    assert law_ai_toc.toc_ranges(source)
    result = validate("law_structure", json.dumps({"headings": [{"quote": heading, "level": 3}]}), source)
    assert result["headings"] == []


def test_sampled_prose_alone_does_not_prove_a_heading_that_was_not_sent():
    heading = "§ 2 Gebühren"
    excerpt = "Die Gebühr nach " + heading + " wird erhoben.\n"
    source = excerpt + "\n" + heading + "\n(1) Die Regelung folgt.\n"
    answer = json.dumps({"headings": [{"quote": heading, "level": 3}]})
    assert validate("law_structure", answer, source, submitted_context=excerpt)["headings"] == []
    assert len(validate("law_structure", answer, source, submitted_context=source)["headings"]) == 1


def test_unrelated_document_without_toc_keeps_heading_untouched():
    source = "# Satzung\n\n§ 1 Aufgaben\n(1) Die Gemeinde nimmt Aufgaben wahr.\n"
    assert not law_ai_toc.toc_ranges(source)
    assert "### § 1 Aufgaben" in review(source)["proposed_md"]


def test_plain_legal_body_titled_inhalt_is_not_misread_as_toc():
    source = ("# Inhalt\\n\\n§ 1 Gegenstand\\n(1) Inhalt\\n\\n"
              "§ 2 Geltung\\n(1) Hiermit gilt die Regel.")
    source = source.replace("\\\\n", "\\n")
    assert law_ai_toc.toc_ranges(source) == []


def test_deterministic_hints_are_cited_and_do_not_guess():
    from app.law_ai_metadata_hints import hints
    result = {item["field"]: item for item in hints(SOURCE)}
    assert result["title"]["value"] == "Satzung über Beiträge"
    assert result["doc_type"]["value"] == "satzung"
    assert result["issued_on"]["value"] == "2026-10-14"
    assert result["valid_from"]["value"] == "2027-01-01"
    for item in result.values():
        assert item["evidence"] in SOURCE
    truncated = hints("## Innerer Teil\\nAusgefertigt am 14.10.2026.".replace("\\\\n", "\\n"),
                      allow_header=False)
    assert "title" not in {item["field"] for item in truncated}


def test_stage_metadata_complements_empty_llm_output_when_authorized():
    result = validate("law_metadata", '{"fields":[]}', SOURCE, with_hints=True)
    keys = {item["field"] for item in result["fields"]}
    assert {"title", "doc_type", "issued_on", "valid_from"} <= keys
    assert all(item.get("origin") == "rule_based" for item in result["fields"])


def test_overlapping_quotes_are_not_unique_even_on_one_line():
    source = "🔎 Siehe § 1, § 1, § 1."
    quote = "§ 1, § 1"
    assert law_ai_toc.source_line_offsets(source, quote) == [source.index(quote), source.rindex(quote)]
    assert law_ai_toc.preferred_quote_offset(source, quote) is None
    assert law_ai_toc.source_line_offsets(source, "") == []

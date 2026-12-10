"""No-loss full-document LLM batching and source-position validation."""
import pytest

from app import law_ai_coverage as coverage


def test_split_covers_every_codepoint_once_with_stable_offsets():
    blocks = [
        "# Satzung der Gemeinde\n",
        ("§ 1 Die Gebühr beträgt 10 €. Keine Ausnahme.\n" * 500),
        ("Abschnitt Zwei – ändert keine Fristen. 😊\n" * 530),
        "Bekanntmachung vom 13.11.2026\n",
    ]
    full = "".join(blocks)
    pieces = coverage.sections(full)
    assert len(full) > 30_000
    assert 2 <= len(pieces) <= coverage.MAX_CHUNKS
    assert all(0 < len(p.text) <= coverage.MAX_CHUNK_CHARS for p in pieces)
    assert pieces[0].start == 0 and pieces[-1].end == len(full)
    assert "".join(section.text for section in pieces) == full
    assert all(a.end == b.start for a, b in zip(pieces, pieces[1:]))
    assert [p.number for p in pieces] == list(range(1, len(pieces) + 1))
    assert coverage.count_calls(full, "advanced") == 3 * len(pieces)
    assert coverage.count_calls(full, "simple") == 3


def test_pathological_long_line_never_truncates_and_flags_split():
    source = "X" * 120_000
    sections = coverage.sections(source)
    assert len(sections) <= 10
    assert "".join(x.text for x in sections) == source
    assert any(s.split_line for s in sections)
    with pytest.raises(ValueError):
        coverage.sections("X" * 120_001)
    with pytest.raises(ValueError):
        coverage.sections("")
    with pytest.raises(ValueError):
        coverage.count_calls("Satzung", "fake")


def test_combined_evidence_positions_and_conflicts():
    source = "Ausgefertigt am 13.11.2026\n" + "X" * 20_000 + "\nAusgefertigt am 14.11.2026"
    segments = coverage.sections(source)
    first = {
        "schema": 1, "fields": [{"field": "issued_on", "value": "2026-11-13",
                                 "evidence": "Ausgefertigt am 13.11.2026"}], "warnings": [],
    }
    last = {
        "schema": 1, "fields": [{"field": "issued_on", "value": "2026-11-14",
                                 "evidence": "Ausgefertigt am 14.11.2026"}], "warnings": [],
    }
    items = [(section, first if idx == 0 else last if idx == len(segments) - 1 else
             {"schema": 1, "fields": [], "warnings": []}, False)
             for idx, section in enumerate(segments)]
    combined = coverage.aggregate("law_metadata", items, source, "advanced")
    assert combined["coverage"]["mode"] == "full_text_submitted"
    assert combined["coverage"]["source_chars"] == len(source)
    assert combined["coverage"]["sections_total"] == len(segments)
    assert len(combined["fields"]) == 2
    for field in combined["fields"]:
        assert source[field["source_start"]:field["source_end"]] == field["evidence"]
    assert any("Mehrdeutige" in note for note in combined["warnings"])
    assert any("keine Garantie" in note for note in combined["warnings"])


def test_fail_closed_on_missing_or_sampled_segment():
    source = "§ 1 Rechtstext\n" * 2600
    chunks = coverage.sections(source)
    stage = {"schema": 1, "headings": [], "warnings": []}
    with pytest.raises(ValueError, match="Textabschnitt fehlt"):
        coverage.aggregate("law_structure",
                           [(chunk, stage, False) for chunk in chunks[:-1]],
                           source, "advanced")
    with pytest.raises(ValueError, match="Textabdeckung"):
        coverage.aggregate("law_structure",
                           [(chunk, stage, chunk.number == 1) for chunk in chunks],
                           source, "advanced")
    fast = coverage.aggregate("law_structure",
                              [(coverage.Section(1, 0, len(source), source), stage, True)],
                              source, "simple")
    assert fast["sampled"] is True
    assert fast["coverage"]["mode"] == "excerpts_only"


def test_unsupported_llm_result_quotes_do_not_enter_combined_proposals():
    source = "§ 1 Kommunalabgabe"
    section = coverage.sections(source)[0]
    result = {"schema": 1, "findings": [{"severity": "high",
              "quote": "Unbelegte erfundene Quelle",
              "reason": "Sollte abgelehnt werden."}], "warnings": []}
    combined = coverage.aggregate("law_verify", [(section, result, False)], source, "advanced")
    assert combined["findings"] == []
    assert combined["coverage"]["proposals_omitted"] == 1



def test_duplicate_citation_is_flagged_as_ambiguous():
    source = "§ 1 Die Gebühr beträgt 10 €.\n" * 3
    section = coverage.sections(source)[0]
    quote = "Die Gebühr beträgt 10 €."
    result = {"schema": 1, "findings": [{
        "severity": "high", "quote": quote, "reason": "Original prüfen",
    }], "warnings": []}
    assembled = coverage.aggregate("law_verify", [(section, result, False)],
                                   source, "advanced")
    finding = assembled["findings"][0]
    assert finding["quote_occurrences"] == 3
    assert source[finding["source_start"]:finding["source_end"]] == quote



def test_context_recovery_picks_nearest_paragraph_boundary_not_end_of_window():
    source = "§ 5 Keine Gebühr ohne Beschluss.\n" * 190
    whole = coverage.sections(source)[0]
    result = coverage.bisect(whole)
    assert result is not None
    left, right = result
    assert left.text + right.text == source
    assert left.end == right.start
    # A trailing break towards 2/3 of the allowed window would leave the
    # first request too large for a model with a 4000-char context ceiling.
    assert max(len(left.text), len(right.text)) < 4000
    assert abs(len(left.text) - len(right.text)) < 100


def test_repeated_quote_across_sections_is_not_unique():
    quote = "§ 1 Gebühren"
    source = quote + "\n" + "X" * 15000 + "\n" + quote
    chunks = coverage.sections(source)
    parts = [(chunk, {"headings": [{"quote": quote, "level": 3}], "warnings": []}, False)
             for chunk in chunks]
    result = coverage.aggregate("law_structure", parts, source, "advanced")
    assert len(result["headings"]) == 2
    assert all(item["quote_occurrences"] == 2 for item in result["headings"])


def test_heading_fundstelle_ignores_prose_mentions_and_points_to_complete_line():
    quote = "§ 2 Gebühren"
    source = f"Die Erstattung richtet sich nach {quote} dieser Satzung.\r\n  {quote}  \r\n(1) Die Regelung folgt.\r\n"
    result = coverage.aggregate("law_structure", [(coverage.sections(source)[0],
        {"headings": [{"quote": quote, "level": 3}], "warnings": []}, False)], source, "advanced")
    heading, = result["headings"]
    assert heading["source_start"] == source.index(f"  {quote}") + 2
    assert source[heading["source_start"]:heading["source_end"]] == quote
    assert heading["quote_occurrences"] == 1


def test_split_line_cannot_be_promoted_to_heading_by_local_chunk_boundary():
    quote = "§ 2 Gebühren"
    prefix = "Hier steht ein Verweis auf "
    source = prefix + quote + "\n(1) Diese Stelle kommt ohne eigene Überschrift."
    parts = [
        (coverage.Section(1, 0, len(prefix), prefix, True), {"headings": [], "warnings": []}, False),
        (coverage.Section(2, len(prefix), len(source), source[len(prefix):], True),
         {"headings": [{"quote": quote, "level": 3}], "warnings": []}, False),
    ]
    assert coverage.aggregate("law_structure", parts, source, "advanced")["headings"] == []


def test_late_critical_finding_survives_display_limit(monkeypatch):
    monkeypatch.setattr(coverage, "MAX_COMBINED_ITEMS", 2)
    source = "Erste Stelle\nZweite Stelle\nDritte Stelle"
    findings = [{"quote": quote, "severity": severity, "reason": "Prüfen"}
                for quote, severity in [("Erste Stelle", "low"), ("Zweite Stelle", "medium"),
                                        ("Dritte Stelle", "critical")]]
    result = coverage.aggregate("law_verify",
        [(coverage.sections(source)[0], {"findings": findings}, False)], source, "advanced")
    assert [item["severity"] for item in result["findings"]] == ["critical", "medium"]
    assert result["coverage"]["proposals_omitted"] == 1


def test_metadata_conflicts_flagged_even_if_other_value_omitted(monkeypatch):
    monkeypatch.setattr(coverage, "MAX_COMBINED_ITEMS", 1)
    source = "Ausgefertigt am 13.11.2026\nAusgefertigt am 14.11.2026"
    fields = [{"field": "issued_on", "value": "2026-11-" + day,
               "evidence": "Ausgefertigt am " + day + ".11.2026"} for day in ("13", "14")]
    result = coverage.aggregate("law_metadata",
        [(coverage.sections(source)[0], {"fields": fields}, False)], source, "advanced")
    assert result["fields"][0]["conflicting"] is True


def test_invalid_section_offsets_rejected_even_with_identical_text():
    source = "ABCDEF"
    bad = coverage.Section(1, 1, len(source) + 1, source)
    with pytest.raises(ValueError, match="Quellposition"):
        coverage.aggregate("law_verify", [(bad, {"findings": []}, False)], source, "advanced")


def test_same_passage_can_have_distinct_risk_findings():
    source = "Keine Gebühr über 100 Euro"
    findings = [{"quote": source, "severity": severity, "reason": reason}
                for severity, reason in [("high", "Negation"), ("medium", "Betrag")]]
    result = coverage.aggregate("law_verify",
        [(coverage.sections(source)[0], {"findings": findings}, False)], source, "advanced")
    assert len(result["findings"]) == 2


def test_overlapping_legal_citations_do_not_authorize_an_exact_position():
    quote = "§ 1, § 1"
    source = "Hinweis: § 1, § 1, § 1 sind redaktionell zu prüfen.\r\n"
    section = coverage.sections(source)[0]
    item = {"severity": "medium", "quote": quote, "reason": "Verweise im Original prüfen."}
    result = coverage.aggregate("law_verify", [(section, {"findings": [item]}, False)],
                                source, "advanced")
    finding, = result["findings"]
    assert source[finding["source_start"]:finding["source_end"]] == quote
    assert finding["quote_occurrences"] == 2

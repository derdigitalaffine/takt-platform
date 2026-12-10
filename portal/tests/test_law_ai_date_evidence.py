"""Ortsrecht review must bind explicit dates to their own textual event."""
import json

import pytest

from app import law_ai_agents as agents, law_ai_coverage as coverage


def validate(source, *items, **kwargs):
    return agents.validate("law_metadata", json.dumps({"fields": list(items)}, ensure_ascii=False), source, **kwargs)


def proposal(field, value, evidence):
    return {"field": field, "value": value, "evidence": evidence}


def test_dates_from_one_citation_cannot_be_swapped_between_events():
    text = ("Beschlossen am 01.02.2026; ausgefertigt am 03.02.2026. "
            "Diese Satzung tritt am 01.03.2026 in Kraft und tritt mit Ablauf des 31.12.2026 außer Kraft.")
    result = validate(text,
        proposal("issued_on", "2026-02-01", text),
        proposal("valid_from", "2026-02-03", text),
        proposal("valid_until", "2026-03-01", text),
        proposal("issued_on", "03.02.2026", text),
        proposal("valid_from", "01.03.2026", text),
        proposal("valid_until", "31.12.2026", text))
    assert [(row["field"], row["value"]) for row in result["fields"]] == [
        ("issued_on", "2026-02-03"), ("valid_from", "2026-03-01"), ("valid_until", "2026-12-31")]
    assert "3 KI-Vorschlag" in result["warnings"][0]


@pytest.mark.parametrize(("field", "value", "source", "citation"), [
    ("issued_on", "2026-02-03", "Nicht ausgefertigt am 03.02.2026", "ausgefertigt am 03.02.2026"),
    ("valid_from", "2026-03-01", "Diese Satzung tritt am 01.03.2026 nicht in Kraft.", "tritt am 01.03.2026 nicht in Kraft"),
    ("valid_from", "2026-03-01", "Bekanntmachung am 01.03.2026. Sie tritt am Tag nach der Bekanntmachung in Kraft.",
     "Bekanntmachung am 01.03.2026. Sie tritt am Tag nach der Bekanntmachung in Kraft."),
    ("valid_until", "2026-05-01", "Sie tritt am 01.05.2026 in Kraft. Eine Außerkraftsetzung wird nicht geregelt.",
     "Sie tritt am 01.05.2026 in Kraft. Eine Außerkraftsetzung wird nicht geregelt."),
    ("valid_from", "2026-03-01", "Sie gilt ab 01.03.2026 nicht mehr.", "gilt ab 01.03.2026"),
    ("valid_from", "2026-03-01", "Sie tritt am 01.03.2026 in Kraft, sofern die Genehmigung vorliegt.",
     "tritt am 01.03.2026 in Kraft"),
    ("valid_until", "2026-02-28", "Gilt bis 31.02.2026.", "Gilt bis 31.02.2026"),
])
def test_unbound_relative_negated_invalid_or_incomplete_date_is_not_proposed(field, value, source, citation):
    result = validate(source, proposal(field, value, citation), with_hints=True, allow_header=False)
    assert not any(row["field"] == field and row["value"] == value for row in result["fields"])


def test_partial_model_quote_is_rejected_but_direct_rule_can_supply_its_own_complete_quote():
    full_quote = "tritt am 01.03.2026 in Kraft"
    source = "Sie " + full_quote + "."
    truncated = proposal("valid_from", "01.03.2026", "am 01.03.2026")
    assert validate(source, truncated)["fields"] == []
    result = validate(source, truncated, with_hints=True, allow_header=False)
    assert result["fields"] == [{"field": "valid_from", "value": "2026-03-01",
                                 "evidence": full_quote, "origin": "rule_based"}]
    assert any("ohne direkte Zuordnung" in warning for warning in result["warnings"])


def test_literal_split_lines_and_additional_dates_are_shown_as_manual_conflict():
    first = "tritt mit Wirkung vom\n01.03.2026\nin Kraft"
    second = "Inkrafttreten: 02.03.2026"
    source = "A" * 320 + " " + first + ".\n" + second
    result = validate(source, proposal("valid_from", "01.03.2026", first),
                      with_hints=True, allow_header=False)
    assert [(row["value"], row["evidence"], row.get("origin")) for row in result["fields"]] == [
        ("2026-03-01", first, None), ("2026-03-02", second, "rule_based")]
    section = coverage.sections(source)[0]
    merged = coverage.aggregate("law_metadata", [(section, result, False)], source, "advanced")
    assert len(merged["fields"]) == 2 and all(row["conflicting"] for row in merged["fields"])
    assert all(source[row["source_start"]:row["source_end"]] == row["evidence"] for row in merged["fields"])


def test_written_months_keep_literal_evidence_and_cannot_swap_events():
    issued = "Ausgefertigt am 29. Februar 2024"
    starts = "tritt mit Wirkung vom\n1.\u00a0März 2024\nin Kraft"
    ends = "tritt mit Ablauf des 31. Dezember 2024 außer Kraft"
    source = f"{issued}. Diese Satzung {starts} und {ends}."
    result = validate(
        source,
        proposal("valid_from", "2024-02-29", source),
        proposal("issued_on", "29. Februar 2024", issued),
        proposal("valid_from", "1. März 2024", starts),
        with_hints=True, allow_header=False,
    )
    assert [(row["field"], row["value"], row["evidence"], row.get("origin")) for row in result["fields"]] == [
        ("issued_on", "2024-02-29", issued, None),
        ("valid_from", "2024-03-01", starts, None),
        ("valid_until", "2024-12-31", ends, "rule_based"),
    ]
    assert any("1 KI-Vorschlag" in warning for warning in result["warnings"])
    section = coverage.sections(source)[0]
    merged = coverage.aggregate("law_metadata", [(section, result, False)], source, "advanced")
    assert len(merged["fields"]) == 3
    assert all(source[row["source_start"]:row["source_end"]] == row["evidence"]
               for row in merged["fields"])


@pytest.mark.parametrize(("source", "field", "value"), [
    ("Nicht\u00a0ausgefertigt am 29. Februar 2024", "issued_on", "2024-02-29"),
    ("Ausgefertigt am 29. Februar 2025", "issued_on", "2025-02-28"),
    ("Sie gilt ab 1. März 2026 oder 2. März 2026.", "valid_from", "2026-03-01"),
    ("Sie gilt ab 1. März 2026 nur wenn die Genehmigung vorliegt.", "valid_from", "2026-03-01"),
    ("Sie tritt am Tag nach der Bekanntmachung vom 1. März 2026 in Kraft.", "valid_from", "2026-03-01"),
    ("Sie tritt am 1. März 2026 in Kraft,\u202fsofern genehmigt.", "valid_from", "2026-03-01"),
])
def test_written_dates_do_not_turn_invalid_or_conditional_text_into_metadata(source, field, value):
    assert validate(source, proposal(field, value, source), with_hints=True, allow_header=False)["fields"] == []


@pytest.mark.parametrize(("prefix", "quote", "field", "value"), [
    ("Für den Entwurf gilt: Falls die Genehmigung vorliegt, ", "tritt am 01.03.2026 in Kraft", "valid_from", "2026-03-01"),
    ("Nur wenn die Genehmigung bis zum 15. Februar 2026 vorliegt,\n", "gilt ab 1. März 2026", "valid_from", "2026-03-01"),
    ("Für diese Verordnung gilt: Sofern die Auflage erfüllt wurde,\n", "tritt am 01.03.2026 in Kraft", "valid_from", "2026-03-01"),
    ("Diese Satzung, soweit sie noch gilt, ", "tritt zum 31.12.2026 außer Kraft", "valid_until", "2026-12-31"),
    ("Unter der Voraussetzung, dass der Beschluss vorliegt, ", "Ausgefertigt am 01.03.2026", "issued_on", "2026-03-01"),
])
def test_preposed_conditions_are_not_unconditional_date_evidence(prefix, quote, field, value):
    assert validate(prefix + quote + ".", proposal(field, value, quote),
                    with_hints=True, allow_header=False)["fields"] == []


def test_new_independent_sentence_keeps_date_and_only_anchors_to_unconditional_occurrence():
    quote = "gilt ab 1. März 2026"
    source = f"Wenn die Zustimmung vorliegt, {quote}. Die Satzung {quote}."
    result = validate(source, proposal("valid_from", "1. März 2026", quote),
                      with_hints=True, allow_header=False)
    assert len(result["fields"]) == 1
    section = coverage.sections(source)[0]
    merged = coverage.aggregate("law_metadata", [(section, result, False)], source, "advanced")
    assert len(merged["fields"]) == 1
    assert merged["fields"][0]["source_start"] == source.rindex(quote)
    # A repeated quote still does not identify a unique PDF page.
    assert merged["fields"][0]["quote_occurrences"] == 2


def test_conditions_crossing_model_sections_are_checked_against_the_complete_source():
    quote = "tritt am 01.03.2026 in Kraft"
    left = ("Muster. " * 1580) + "\nFalls die Genehmigung vorliegt,\n"
    source = left + ("Diese Satzung " + quote + ". ") + "A" * 1700
    before, after = coverage.sections(source)
    assert before.text == left
    result = validate(after.text, proposal("valid_from", "01.03.2026", quote),
                      with_hints=True, allow_header=False)
    assert len(result["fields"]) == 1  # Condition not in this model's input.
    merged = coverage.aggregate("law_metadata", [(before, {"fields": []}, False),
                                                (after, result, False)], source, "advanced")
    assert merged["fields"] == []
    assert any("vollständigen Quelltext" in warning for warning in merged["warnings"])


def test_date_evidence_after_independent_condition_sentence_is_kept():
    quote = "gilt ab 1. März 2026"
    source = f"Falls Fragen offen sind, bitte die Redaktion kontaktieren. Die Satzung {quote}."
    assert len(validate(source, proposal("valid_from", "1. März 2026", quote),
                        with_hints=True, allow_header=False)["fields"]) == 1


@pytest.mark.parametrize(("left", "quote", "right", "field", "value"), [
    ("Sie ", "gilt ab 01.03.2026", " jedoch nicht mehr.", "valid_from", "2026-03-01"),
    ("Sie ", "tritt am 01.03.2026 in Kraft", ", aber nur nach Genehmigung.", "valid_from", "2026-03-01"),
    ("", "Inkrafttreten: 1. März 2026", " (voraussichtlich).", "valid_from", "2026-03-01"),
    ("", "Inkrafttreten: 1. März 2026", ", [vorläufig].", "valid_from", "2026-03-01"),
    ("Sie ", "tritt zum 31.12.2026 außer Kraft", " –\nvorbehaltlich der Zustimmung.", "valid_until", "2026-12-31"),
    ("", "Ausgefertigt am 13.11.2026", " (nur bei Genehmigung).", "issued_on", "2026-11-13"),
    ("Voraussichtlich ", "gilt ab 1. März 2026", ".", "valid_from", "2026-03-01"),
    ("", "Außerkrafttreten: 31.12.2026", " (frühestens).", "valid_until", "2026-12-31"),
])
def test_attached_qualifications_disallow_rule_and_shortened_model_dates(left, quote, right, field, value):
    assert validate(left + quote + right, proposal(field, value, quote),
                    with_hints=True, allow_header=False)["fields"] == []


@pytest.mark.parametrize("after", [
    ", jedoch schreibt § 2 ein anderes Formular vor.",
    " (siehe § 2).",
    ". Falls Sie Fragen haben, wenden Sie sich an die Redaktion.",
])
def test_attached_unrelated_text_does_not_invalidate_date(after):
    quote = "gilt ab 1. März 2026"
    out = validate("Die Satzung " + quote + after,
                   proposal("valid_from", "2026-03-01", quote), with_hints=True, allow_header=False)
    assert [(row["value"], row["evidence"]) for row in out["fields"]] == [("2026-03-01", quote)]


def test_attached_qualification_in_next_section_blocks_unqualified_local_quote():
    quote = "tritt am 01.03.2026 in Kraft"
    left = f"Die Verordnung {quote}\n"
    right = "– aber nur nach Zustimmung. Die Satzung tritt am 02.03.2026 in Kraft."
    first = coverage.Section(1, 0, len(left), left)
    second = coverage.Section(2, len(left), len(left + right), right)
    local = validate(left, proposal("valid_from", "2026-03-01", quote), with_hints=True, allow_header=False)
    assert [row["value"] for row in local["fields"]] == ["2026-03-01"]
    merged = coverage.aggregate("law_metadata", [(first, local, False),
        (second, validate(right, with_hints=True, allow_header=False), False)], left + right, "advanced")
    assert [row["value"] for row in merged["fields"]] == ["2026-03-02"]
    assert any("vollständigen Quelltext" in warning for warning in merged["warnings"])


@pytest.mark.parametrize(("prefix", "quote", "field", "value"), [
    ("Die Antragsfrist ", "gilt bis 31.03.2026", "valid_until", "2026-03-31"),
    ("Die Frist zur Anmeldung\n", "gilt bis 31.03.2026", "valid_until", "2026-03-31"),
    ("Anmeldezeitraum: ", "gültig bis 31. März 2026", "valid_until", "2026-03-31"),
    ("Die Bewilligung ist ", "befristet bis 31.03.2026", "valid_until", "2026-03-31"),
    ("Die Gebühr ", "gilt ab 01.03.2026", "valid_from", "2026-03-01"),
    ("Die Genehmigung ", "gilt ab 01.03.2026", "valid_from", "2026-03-01"),
])
def test_local_subject_validity_is_not_the_legal_instruments_validity(prefix, quote, field, value):
    assert validate(prefix + quote + ".", proposal(field, value, quote),
                    with_hints=True, allow_header=False)["fields"] == []


def test_independent_law_date_keeps_its_anchor_even_if_local_rule_repeats_same_quote():
    quote = "gilt bis 31.03.2026"
    source = f"Die Frist {quote}. Diese Satzung {quote}."
    result = validate(source, proposal("valid_until", "2026-03-31", quote),
                      with_hints=True, allow_header=False)
    merged = coverage.aggregate("law_metadata", [(coverage.sections(source)[0], result, False)],
                                source, "advanced")
    assert len(merged["fields"]) == 1
    assert merged["fields"][0]["source_start"] == source.rindex(quote)
    assert merged["fields"][0]["quote_occurrences"] == 2  # No unique PDF-page claim.


def test_local_subject_across_section_boundary_still_blocks_naked_gilt_bis():
    left, right = "Die Anmeldefrist\n", "gilt bis 31.03.2026."
    candidate = validate(right, proposal("valid_until", "2026-03-31", right[:-1]),
                         with_hints=True, allow_header=False)
    assert [row["value"] for row in candidate["fields"]] == ["2026-03-31"]
    first = coverage.Section(1, 0, len(left), left)
    second = coverage.Section(2, len(left), len(left + right), right)
    merged = coverage.aggregate("law_metadata", [(first, {"fields": []}, False), (second, candidate, False)],
                                left + right, "advanced")
    assert merged["fields"] == []
    assert any("vollständigen Quelltext" in warning for warning in merged["warnings"])


def test_other_subject_does_not_invalidate_explicit_instrument_event_in_same_sentence():
    quote = "tritt am 01.03.2026 in Kraft"
    source = f"Die Satzung über die Anmeldefrist {quote}."
    assert [row["value"] for row in validate(source, proposal("valid_from", "2026-03-01", quote),
                                           with_hints=True, allow_header=False)["fields"]] == ["2026-03-01"]

"""One visual status mapping for requests, their public status, and DMS."""
import pytest

from app.applications import STATUSES
from app.main import templates


@pytest.mark.parametrize(
    ("key", "label", "tone"),
    [
        ("received", "Eingegangen", "neutral"),
        ("in_progress", "In Bearbeitung", "info"),
        ("query", "Rückfrage", "warning"),
        ("approved", "Genehmigt", "success"),
        ("rejected", "Abgelehnt", "error"),
        ("withdrawn", "Zurückgezogen", "neutral"),
        ("<unbekannt>", "&lt;unbekannt&gt;", "neutral"),
    ],
)
def test_workflow_status_prefers_canonical_label_and_semantic_tone(key, label, tone):
    view = templates.env.get_template("_macros.html").module.workflow_status(STATUSES, key)
    assert f'class="ds-status ds-status-{tone}"' in view
    assert label in view
    assert 'aria-hidden="true"' in view

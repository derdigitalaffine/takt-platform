"""Find destructive edits to form fields that a process still references."""
from sqlalchemy import select

from . import forms as fm, workflow as wf
from .db import FormResponse, Process, ProcessVersion


def _references(definition, form_id, old_questions, current=None):
    """Use frozen IDs first, and mirror legacy title lookup only if unbound."""
    form_key = str(form_id)
    conditions = definition.get("form_condition_bindings", {}).get(form_key)
    placeholders = definition.get("form_placeholder_bindings", {}).get(form_key, {})
    if current is not None:  # Existing binds also govern re-publishing the draft.
        conditions = current.get("form_condition_bindings", {}).get(form_key, {})
        placeholders = current.get("form_placeholder_bindings", {}).get(form_key, {})
    by_title = {}
    for q in old_questions:
        by_title.setdefault((q.get("title") or "").strip().lower(), set()).add(q["id"])

    def find(bindings, token, key, exact=False):
        if bindings is not None and token in bindings:
            snapshot = bindings[token]
            return {snapshot["id"]} if snapshot else set()
        return {key} if exact else by_title.get(key.strip().lower(), set())

    result = set()
    for step in definition["steps"]:
        cond = step.get("condition") or {}
        if cond.get("source") != "q" or not cond.get("key"):
            continue
        key = cond["key"]
        if cond.get("ref") == "id":
            result.update(find(placeholders, wf._binding_key("frage-id", key), key, exact=True))
        else:
            result.update(find(conditions, key, key))
    for source, key in wf._placeholder_keys(definition):
        token = wf._binding_key(source, key)
        if current is not None and source == "frage" and token not in placeholders:
            result.update(find(conditions, key, key))
        else:
            result.update(find(placeholders, token, key, exact=source == "frage-id"))
    return result


def _kind(q):
    typ = q["type"]
    if typ == "short":
        return typ, q.get("subtype") or "text"
    if typ == "date":
        return typ, bool(q.get("with_time"))
    return typ, ""


def schema_impact(db, form, items):
    """Return local field names and affected draft/version identifiers, never cases."""
    if form.kind != "application":
        return []
    old = fm.questions(fm.schema(form))
    new = {q["id"]: q for q in fm.questions(fm.expand(items))}
    changed = {}
    for q in old:
        qid = q["id"]
        if qid not in new or _kind(q) != _kind(new[qid]):
            changed[qid] = {"id": qid, "title": q.get("title") or fm.TYPES[q["type"]][0],
                            "action": "wird gelöscht" if qid not in new else "wechselt den Typ",
                            "processes": []}
    if not changed:
        return []

    if form.process_id:
        process = db.get(Process, form.process_id)
        current = db.scalar(select(ProcessVersion).where(
            ProcessVersion.process_id == form.process_id
        ).order_by(ProcessVersion.version.desc()).limit(1))
    else:
        process = current = None
    active = select(FormResponse.process_version_id).where(
        FormResponse.form_id == form.id, FormResponse.ref_no.is_not(None),
        FormResponse.closed_at.is_(None), FormResponse.status.not_in(wf.CLOSED),
        FormResponse.process_version_id.is_not(None),
    ).distinct()
    criteria = ProcessVersion.id.in_(active)
    if current:
        criteria = criteria | (ProcessVersion.id == current.id)

    def add(refs, version_process, label, version_id):
        for qid in changed.keys() & refs:
            changed[qid]["processes"].append({
                "id": version_process.id, "name": version_process.name,
                "label": label, "version_id": version_id,
            })

    if process and current:
        add(_references(wf.definition_of(process), form.id, old, wf.version_definition(current)),
            process, "Prozessentwurf", None)
    for version, owner in db.execute(select(ProcessVersion, Process).join(ProcessVersion.process).where(
        criteria
    ).order_by(Process.name, Process.id, ProcessVersion.version.desc(), ProcessVersion.id)):
        add(_references(wf.version_definition(version), form.id, old),
            owner, f"Version {version.version}", version.id)
    return [change for change in changed.values() if change["processes"]]

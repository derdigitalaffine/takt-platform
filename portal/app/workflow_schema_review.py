"""Find destructive edits and retargeted legacy lookups in workflow forms."""
from sqlalchemy import select

from . import forms as fm, workflow as wf
from .db import FormResponse, Process, ProcessVersion


def _references(definition, form_id, old_questions, current=None, *, case=None):
    """Use frozen IDs first, and mirror legacy title lookup only if unbound."""
    form_key = str(form_id)
    conditions = definition.get("form_condition_bindings", {}).get(form_key)
    placeholders = definition.get("form_placeholder_bindings", {}).get(form_key, {})
    if current is not None:  # Existing binds also govern re-publishing the draft.
        conditions = current.get("form_condition_bindings", {}).get(form_key, {})
        placeholders = current.get("form_placeholder_bindings", {}).get(form_key, {})
    if case is not None:
        conditions, placeholders = wf._case_form_bindings(case, definition)
    if not isinstance(conditions, dict):
        conditions = {}
    if not isinstance(placeholders, dict):
        placeholders = {}
    by_title = {}
    for q in old_questions:
        by_title.setdefault((q.get("title") or "").strip().lower(), set()).add(q["id"])

    def find(bindings, token, key, exact=False):
        if token in bindings:
            snapshot = bindings[token]
            field_id = snapshot.get("id") if isinstance(snapshot, dict) else None
            return {field_id} if isinstance(field_id, str) else set()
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


def _first_by_title(questions):
    """Match workflow._question_by_title, including the first duplicate."""
    result = {}
    for q in questions:
        title = (q.get("title") or "").strip().lower()
        if title:
            result.setdefault(title, q)
    return result


def _title_keys(conditions, placeholders):
    return {key.strip().lower() for key in conditions | placeholders}


def _retargeted_titles(old, proposed):
    old_titles, new_titles = _first_by_title(old), _first_by_title(proposed)
    changes = {}
    for key in sorted(old_titles.keys() | new_titles.keys()):
        before, after = old_titles.get(key, {}), new_titles.get(key, {})
        if before.get("id") != after.get("id"):
            field = before or after
            changes[key] = {"id": field["id"], "new_id": after.get("id"),
                            "title": f"Alte Titelreferenz „{field['title'].strip()}“",
                            "action": "kann in laufenden Verfahren anders ausgewertet werden", "processes": []}
    return changes


def schema_impact(db, form, items):
    """Return local field names and affected draft/version identifiers, never cases."""
    if form.kind != "application":
        return []
    old = fm.questions(fm.schema(form))
    proposed = fm.questions(fm.expand(items))
    new = {q["id"]: q for q in proposed}
    changed = {}
    for q in old:
        qid = q["id"]
        if qid not in new or _kind(q) != _kind(new[qid]):
            changed[qid] = {"id": qid, "title": q.get("title") or fm.TYPES[q["type"]][0],
                            "action": "wird gelöscht" if qid not in new else "wechselt den Typ",
                            "processes": []}
    retargeted = _retargeted_titles(old, proposed)
    if not changed and not retargeted:
        return []

    if form.process_id:
        process = db.get(Process, form.process_id)
        current = db.scalar(select(ProcessVersion).where(
            ProcessVersion.process_id == form.process_id
        ).order_by(ProcessVersion.version.desc()).limit(1))
    else:
        process = current = None
    active_filters = (
        FormResponse.form_id == form.id, FormResponse.ref_no.is_not(None),
        FormResponse.closed_at.is_(None), FormResponse.status.not_in(wf.CLOSED),
        FormResponse.process_version_id.is_not(None),
    )
    active = select(FormResponse.process_version_id).where(*active_filters).distinct()
    criteria = ProcessVersion.id.in_(active)
    if current:
        criteria = criteria | (ProcessVersion.id == current.id)

    def add(changes, refs, version_process, label, version_id):
        for key in changes.keys() & refs:
            changes[key]["processes"].append({
                "id": version_process.id, "name": version_process.name,
                "label": label, "version_id": version_id,
            })

    if changed and process and current:
        add(changed, _references(wf.definition_of(process), form.id, old, wf.version_definition(current)),
            process, "Prozessentwurf", None)
    versions = db.execute(select(ProcessVersion, Process).join(ProcessVersion.process).where(
        criteria
    ).order_by(Process.name, Process.id, ProcessVersion.version.desc(), ProcessVersion.id)).all()
    definitions = {version.id: wf.version_definition(version) for version, _ in versions}
    form_key = str(form.id)
    unbound = {
        vid for vid, definition in definitions.items()
        if form_key not in definition.get("form_condition_bindings", {})
        and form_key not in definition.get("form_placeholder_bindings", {})
    }
    active_refs = {vid: set() for vid in unbound}
    # Identify potential unbound title changes from the version first. The
    # case-specific snapshot may still fix one or both kinds of lookup.
    title_candidates = {}
    if retargeted:
        for vid, definition in definitions.items():
            titles = retargeted.keys() & _title_keys(*wf._unbound_titles(
                definition, definition.get("form_condition_bindings", {}).get(form_key),
                definition.get("form_placeholder_bindings", {}).get(form_key, {}),
            ))
            if titles:
                title_candidates[vid] = titles
    matched_titles = {vid: set() for vid in title_candidates}
    inspect = (unbound if changed else set()) | title_candidates.keys()
    if inspect:
        # Read only distinct binding metadata, no answers or case identifiers.
        cases = select(FormResponse.process_version_id, FormResponse.form_id,
                       FormResponse.process_form_bindings_json).where(
            *active_filters, FormResponse.process_version_id.in_(inspect),
        ).distinct().execution_options(yield_per=100)
        for case in db.execute(cases):
            vid = case.process_version_id
            refs = active_refs.get(vid)
            if refs is not None and len(refs) < len(changed):
                refs.update(changed.keys() & _references(definitions[vid], form.id, old, case=case))
            if vid in title_candidates and matched_titles[vid] != title_candidates[vid]:
                titles = wf._unbound_titles(definitions[vid], *wf._case_form_bindings(case, definitions[vid]))
                matched_titles[vid].update(title_candidates[vid] & _title_keys(*titles))
    for version, owner in versions:
        vid = version.id
        refs = active_refs.get(vid, set())
        if changed and (vid not in unbound or (current and vid == current.id)):
            # Also check the published version for future starts on this form.
            refs.update(_references(definitions[vid], form.id, old))
        label = f"Version {version.version}"
        add(changed, refs, owner, label, vid)
        # A deletion with no successor is already explained by the field
        # warning for this version. Still flag replacement by a different ID.
        title_refs = {key for key in matched_titles.get(vid, ())
                      if retargeted[key]["new_id"] is not None
                      or retargeted[key]["id"] in new
                      or retargeted[key]["id"] not in refs}
        add(retargeted, title_refs, owner, label, vid)
    return [change for change in (*changed.values(), *retargeted.values()) if change["processes"]]

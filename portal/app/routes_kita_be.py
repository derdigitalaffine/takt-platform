"""Native, authenticated Kita module. No source data is shipped in Git."""
import io
import json
import re
import uuid
import zipfile
from datetime import datetime, timedelta
from urllib.parse import quote, urlencode, urlsplit, parse_qs

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.exc import IntegrityError
from .db import User, LOCAL_TZ, DmsArea, Group, get_settings, utcnow
from .main import app, check_csrf, current_user, get_db, redirect, render, flash, enabled_modules
from .kita_be_models import KitaRecord, KitaDocument, KitaAudit, KitaDmsLink, KitaOrgLink, KitaModuleBinding, KitaMailAttempt, KitaJournal, KitaUploadRequest, KitaIncoming
from . import kita_be_org as ko
from . import kita_be as be
from . import kita_be_overview as ov
from . import kita_be_mail as km, notify
from . import kita_be_workflow as wf
from . import kita_be_journal as kj, kita_be_upload as ku
from . import kita_be_tasks as kt, tasks as ts, kita_be_dms as kd
from .task_models import Task, TaskCheck

ROOT = "/kita-betriebserlaubnisse"
MAX_FILE = 20 * 1024 * 1024
MAX_IMPORT = 60 * 1024 * 1024


def access(user, edit=False, admin=False):
    if "kita_be" not in enabled_modules():
        raise HTTPException(404)
    if admin and not user.is_admin:
        raise HTTPException(403)
    if not (user.can("kita_be_edit") or (not edit and user.can("kita_be_read"))):
        raise HTTPException(403, "Keine Kita-Fachberechtigung")


def now():
    return datetime.now(LOCAL_TZ).date()


def private(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def data_for(db, user=None):
    result = {c: {} for c in be.COLLECTIONS}
    for r in db.scalars(select(KitaRecord)):
        if r.collection in result:
            result[r.collection][r.key] = json.loads(r.payload)
    return ko.apply_master_data(db, result, user)


def audit(db, user, action, target, kid="", detail=""):
    db.add(KitaAudit(actor_id=user.id, action=action, target=target))
    collection,_,key=target.partition("/")
    kj.record(db,user,action,collection if collection in be.FIELDS else "",key,kid,detail or (target if not key else ""))


def commit(db):
    try:
        db.commit()
    except (IntegrityError, StaleDataError):
        db.rollback()
        raise HTTPException(409, "Der Eintrag wurde zwischenzeitlich geändert. Bitte neu laden.") from None


def media(content):
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise ValueError("Nur PDF, PNG und JPG sind zulässig.")


def page(request, user, **kwargs):
    back=wf.safe_back(request.query_params.get("back"))
    if kwargs.get("mode")=="home":
        back=wf.safe_back(ROOT+("?" + request.url.query if request.url.query else ""))
    kwargs.setdefault("action_back",back)
    kwargs.setdefault("action_href",wf.action_href)
    kwargs.setdefault("facility_href",wf.facility_href)
    kwargs.setdefault("context_back",wf.context_back)
    kwargs.setdefault("list_back",wf.safe_back(request.query_params.get("back"),allow_origin=False) if kwargs.get("mode")=="home" else "")
    kwargs.setdefault("annual_matches",kt.annual_matches)
    return private(render(request, "kita_be.html", user, root=ROOT, be=be, can_edit=user.can("kita_be_edit"), **kwargs))


@app.get(ROOT)
def kita_be_home(request: Request, kita: str = "", kind: str = "", level: str = "", tab: str = "start", filter_kita: str = "", assignee: str = "", q: str = "", risk: str = "", testat_type: str = "", cell_status: str = "", matrix_sort: str = "priority", matrix_view: str = "matrix", task_state: str = "open", doc_state: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user)
    data = data_for(db, user)
    items, matrix = be.dashboard(data, now())
    filtered = [i for i in items if (not (filter_kita or kita) or i["kita"] == (filter_kita or kita)) and (not kind or i["kind"] == kind) and (not level or i["color"] == level)]
    if kita and kita not in data["kitas"]:
        raise HTTPException(404)
    tasks_on = "tasks" in enabled_modules()
    links = kt.linked_tasks(db) if tasks_on else []
    by_item = {}
    for task, link in links:
        by_item.setdefault((link.collection, link.item_key), []).append(task)
    selected_tasks = [(task, link) for task, link in links if not (filter_kita or kita) or task.source_id == (filter_kita or kita)]
    proxy_ids = kt.represented(db, user) if tasks_on else set()
    task_state=task_state if task_state in {"open","done","all"} else "open"
    if task_state=="open":
        selected_tasks=[(t,l) for t,l in selected_tasks if t.status not in {"done","cancelled"} and not t.archived_at]
    elif task_state=="done":
        selected_tasks=[(t,l) for t,l in selected_tasks if t.status in {"done","cancelled"} or t.archived_at]
    if assignee == "mine":
        selected_tasks = [(t, l) for t, l in selected_tasks if t.assignee_id == user.id]
    elif assignee == "proxy":
        selected_tasks = [(t, l) for t, l in selected_tasks if t.assignee_id in proxy_ids]
    elif assignee.isdigit():
        selected_tasks = [(t, l) for t, l in selected_tasks if t.assignee_id == int(assignee)]
    q = q.strip()[:200]
    risk = risk if risk in ov.FILTERS and (risk != "unassigned" or tasks_on) else ""
    testat_type = testat_type if testat_type in be.TESTATE else ""
    cell_status = cell_status if cell_status in ov.TESTAT_FILTERS else ""
    matrix_sort = matrix_sort if matrix_sort in ov.SORTS else "priority"
    matrix_view = matrix_view if matrix_view in ov.VIEWS else "matrix"
    overview_rows, overview_stats = ov.build(data, items, matrix, now(), by_item, tasks_on)
    overview_filtered = ov.filter_rows(overview_rows, q, risk, testat_type, cell_status, matrix_sort)
    overview_params = dict(q=q, risk=risk, testat_type=testat_type, cell_status=cell_status, matrix_sort=matrix_sort, matrix_view=matrix_view)
    def overview_url(**changes):
        args = {"tab":"einrichtungen", **overview_params, **changes}
        return ROOT + "?" + urlencode({k:v for k,v in args.items() if v})
    dms_on = "dms" in enabled_modules()
    from sqlalchemy import func
    pending_docs = db.scalar(select(func.count(KitaDocument.id)).where(~KitaDocument.id.in_(select(KitaDmsLink.asset_id)))) or 0
    linked_docs = db.scalar(select(func.count(KitaDmsLink.asset_id))) or 0
    documents=wf.document_inventory(db,data,dms_on) if tab=="dokumente" else []
    doc_state=doc_state if doc_state in {"linked","pending","missing","unsorted"} else ""
    doc_filter_kita=filter_kita or kita
    document_counts={s:sum(r["state"]==s for r in documents) for s in ("linked","pending","missing")}
    document_counts["unsorted"]=sum(r["state"]=="linked" and r.get("unsorted",False) for r in documents)
    documents=[r for r in documents if (not doc_filter_kita or doc_filter_kita in r["kids"]) and (not q or all(w in r["search"] for w in q.casefold().split()[:12])) and (not doc_state or (r["state"]=="linked" and r.get("unsorted") if doc_state=="unsorted" else r["state"]==doc_state))]
    history,history_more=kj.events(db,data,kita,limit=20) if kita else ([],False)
    legacy_dates=kj.legacy(db,data,kita) if kita else []
    from sqlalchemy import func
    pending_incoming=db.scalar(select(func.count(KitaIncoming.id)).where(KitaIncoming.status=="pending")) or 0
    facility_pending=db.scalar(select(func.count(KitaIncoming.id)).join(KitaUploadRequest,KitaIncoming.request_id==KitaUploadRequest.id).where(KitaIncoming.status=="pending",KitaUploadRequest.kita_id==kita)) or 0 if kita else 0
    return page(request, user, history=history, history_more=history_more, legacy_dates=legacy_dates, pending_incoming=pending_incoming, facility_pending=facility_pending, ov=ov, overview_rows=overview_filtered, facility_row=next((r for r in overview_rows if r['id']==kita), None), overview_stats=overview_stats, overview_params=overview_params, overview_url=overview_url, dms_on=dms_on, dms_area=dms_on, linked_docs=linked_docs, pending_docs=pending_docs, documents=documents, document_counts=document_counts, doc_state=doc_state, doc_filter_kita=doc_filter_kita, search_q=q, task_state=task_state, mode="home", data=data, items=filtered, all_items=items, matrix=matrix, kita=kita, kind=kind, level=level, tab=tab, today=now(), latest=be.latest(data["schulungen"]), filter_kita=filter_kita, tasks_on=tasks_on, task_by_item=by_item, linked_tasks=selected_tasks, task_people=kt.people(db) if tasks_on else [], assignee=assignee, proxy_ids=proxy_ids, ts=ts)



@app.get(ROOT + "/aufgabe/{collection}/{key}")
def kita_be_task_new(request: Request, collection: str, key: str, year: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True)
    if "tasks" not in enabled_modules():
        raise HTTPException(409, "Bitte das TAKT-Aufgabenmodul aktivieren.")
    data = data_for(db)
    try:
        kid, title, state, lead = kt.item(data, collection, key, now(), year)
    except (ValueError, KeyError) as exc:
        raise HTTPException(404, "Fachdatensatz nicht gefunden.") from None
    existing = [t for t, link in kt.linked_tasks(db) if link.collection == collection and link.item_key == key and t.status not in {"done", "cancelled"} and not t.archived_at and (collection!="anpassung" or kt.annual_matches(t,key,state["due"].year))]
    if existing:
        return redirect(f"/aufgaben/{existing[0].id}")
    due = state["due"]
    return page(request, user, mode="task_new", collection=collection, key=key, year=year, kita=kid, data=data, title=f"Kita · {data['kitas'][kid]['name']} · {title}", due=due, priority="urgent" if state["color"] == "danger" else "high" if state["color"] == "warning" else "normal", task_people=kt.people(db), ts=ts)


@app.post(ROOT + "/aufgabe/{collection}/{key}", dependencies=[Depends(check_csrf)])
async def kita_be_task_save(request: Request, collection: str, key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True)
    if "tasks" not in enabled_modules():
        raise HTTPException(409, "Bitte das TAKT-Aufgabenmodul aktivieren.")
    form = await request.form()
    try:
        # Serialize creation even for different source deadlines of the same item.
        from sqlalchemy import text
        db.execute(text("UPDATE tasks SET version=version WHERE id=-1"))
        task, created = kt.create(db, user, data_for(db), collection, key, now(), form)
        commit(db)
    except (ValueError, KeyError, ts.Invalid) as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    from .main import _badge_cache
    _badge_cache.clear()
    flash(request, "Aufgabe erstellt und zugewiesen." if created else "Bereits vorhandene TAKT-Aufgabe geöffnet.")
    return redirect(wf.safe_back(form.get("back")) or wf.facility_href(task.source_id,collection,key))


@app.post(ROOT + "/aufgaben/{task_id:int}/status", dependencies=[Depends(check_csrf)])
async def kita_be_task_status(request: Request, task_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user)
    if "tasks" not in enabled_modules():
        raise HTTPException(404)
    task = ts.get(db, user, task_id)
    if task.source_type != "kita_be":
        raise HTTPException(404)
    form = await request.form()
    try:
        ts.check_version(task, form)
        ts.transition(db, user, task, str(form.get("status", "")))
        commit(db)
    except ts.Invalid as exc:
        db.rollback()
        flash(request, str(exc), "error")
    from .main import _badge_cache
    _badge_cache.clear()
    return redirect(wf.safe_back(form.get("back")) or ROOT + "?tab=aufgaben")


@app.post(ROOT + "/aufgaben/{task_id:int}/zuweisen", dependencies=[Depends(check_csrf)])
async def kita_be_task_assign(request: Request, task_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True)
    if "tasks" not in enabled_modules():
        raise HTTPException(404)
    task = ts.get(db, user, task_id)
    if task.source_type != "kita_be":
        raise HTTPException(404)
    form = await request.form()
    try:
        data = ts.form_values(task)
        data.update(assignee_id=str(form.get("assignee_id", "")), version=form.get("version"), external="")
        ts.update(db, user, task, data)
        commit(db)
    except ts.Invalid as exc:
        db.rollback()
        flash(request, str(exc), "error")
    from .main import _badge_cache
    _badge_cache.clear()
    return redirect(wf.safe_back(form.get("back")) or ROOT + "?tab=aufgaben")


def target(db, collection, key, kita="", typ="", year=""):
    if collection not in be.FIELDS or not be.ID_RE.fullmatch(key):
        raise HTTPException(404)
    real = "kitas" if collection == "anpassung" else collection
    row = db.get(KitaRecord, (real, key))
    d = json.loads(row.payload) if row else {}
    if collection == "anpassung":
        if not row:
            raise HTTPException(404)
        try:
            y = int(year or be.next_year(now()))
        except (ValueError, TypeError):
            raise HTTPException(422, "Ungültiges Anpassungsjahr.") from None
        if y not in {be.next_year(now()), be.next_year(now()) - 1}:
            raise HTTPException(422, "Ungültiges Anpassungsjahr.")
        d = {**be.adjustment(d, y), "jahr": y}
    elif collection == "config":
        if key != "settings":
            raise HTTPException(404)
        d = {"vorlaufTestate": 6, "vorlaufSchulungen": 3, **d}
    elif collection == "testate":
        parts = key.split("__")
        if len(parts) != 2 or parts[1] not in be.TESTATE or not db.get(KitaRecord, ("kitas", parts[0])):
            raise HTTPException(404)
        d = {"kita": parts[0], "typ": parts[1], "status": "Liegt vor", **d}
    elif collection in ("auflagen", "schulungen"):
        if not row:
            if not db.get(KitaRecord, ("kitas", kita)):
                raise HTTPException(404)
            d = {"kita": kita, "status": "offen"} if collection == "auflagen" else {"kita": kita, "typ": typ if typ in be.SCHULUNGEN else "brandschutzhelfer", "intervall": be.SCHULUNGEN.get(typ, ("", 36))[1]}
    elif collection == "kitas" and not row:
        d = {"gesamtstatus": be.GS[0], "tr": "Offen", "ja": "Offen", "lja": "Offen"}
    return real, row, d


def comparison_back(value):
    value = str(value or "")[:2048]
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if not parsed.scheme and not parsed.netloc and parsed.path == ROOT and parse_qs(parsed.query).get("tab") == ["einrichtungen"] and not any(ord(c)<32 for c in value):
        return value
    return ""


@app.get(ROOT + "/edit/{collection}/{key}")
def kita_be_edit(request: Request, collection: str, key: str, kita: str = "", typ: str = "", year: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True, admin=collection == "config")
    if key == "neu":
        if collection not in ("kitas", "auflagen", "schulungen", "kontakte"):
            raise HTTPException(404)
        key = uuid.uuid4().hex
    _, row, d = target(db, collection, key, kita, typ, year)
    data = data_for(db, user)
    if collection == "kitas":
        d = data["kitas"].get(key, d)
    from . import dms
    binding = db.get(KitaModuleBinding,1) if collection=="config" else None
    if collection=="config":
        d = {**d, "dms_area_id":binding.area_id if binding and binding.area_id else "", "dms_ref_no":binding.ref_no if binding else ""}
    config_groups = list(db.scalars(select(Group).order_by(Group.name))) if collection=="config" else []
    config_areas = [(a,depth) for a,depth in dms.tree(db) if a.id not in kd.protected_areas(db,dms.areas(db)) and a.system_key!=dms.UNSORTED] if collection=="config" else []
    return page(request, user, config_group=str(binding.group_id) if binding and binding.group_id else "", config_groups=config_groups, config_areas=config_areas, selected_org=request.query_params.get("org_id",""), mode="edit", collection=collection, key=key, d=d, version=row.version if row else 0, data=data, overview_back=wf.safe_back(request.query_params.get("back")) or (wf.facility_href(key if collection in ("kitas","anpassung") and row else d.get("kita",""),collection,key) if row or d.get("kita") else ROOT+"?tab="+("einrichtungen" if collection=="kitas" else "kontakte" if collection=="kontakte" else "start")), org_choices=ko.choices(db,user) if collection=="kitas" and not row else [], today=now(), dms_on="dms" in enabled_modules())


@app.post(ROOT + "/edit/{collection}/{key}", dependencies=[Depends(check_csrf)])
async def kita_be_save(request: Request, collection: str, key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True, admin=collection == "config")
    form = await request.form()
    real, row, d = target(db, collection, key, str(form.get("kita", "")), year=str(form.get("year", "")))
    if str(row.version if row else 0) != form.get("version"):
        raise HTTPException(409, "Der Eintrag wurde inzwischen geändert.")
    paths = []
    try:
        node = None
        if collection == "kitas":
            if row:
                master = data_for(db,user)["kitas"][key]
                if not master.get("org_id"):
                    raise HTTPException(409,"Die Einrichtung muss zuerst mit der Organisation verknüpft werden.")
                # Master data are edited only in the organization workspace.
                cleaned = be.clean(collection, {**dict(form), **{f: master.get(f,"") for f in ko.MASTER_FIELDS}})
            else:
                node = ko.select_node(db,user,form.get("org_id"))
                cleaned = be.clean(collection, {**dict(form), "name":node.name, "strasse":node.street or "", "ort":" ".join(x for x in (node.zip,node.city) if x), "standortVon":""})
        else:
            cleaned = be.clean(collection, form)
        if collection == "config":
            group_raw = str(form.get("kita_group_id",""))
            area_raw = str(form.get("dms_area_id",""))
            from . import dms
            if group_raw and (not group_raw.isdigit() or not db.get(Group,int(group_raw))):
                raise ValueError("Ungültige Benutzergruppe.")
            if area_raw and (not area_raw.isdigit() or not db.get(DmsArea,int(area_raw)) or int(area_raw) in kd.protected_areas(db,dms.areas(db))):
                raise ValueError("Ungültiger Aktenplanbereich.")
            binding = db.get(KitaModuleBinding,1)
            if binding is None:
                binding = KitaModuleBinding(id=1)
                db.add(binding)
            binding.group_id = int(group_raw) if group_raw else None
            binding.area_id = int(area_raw) if area_raw else None
            binding.ref_no = " ".join(str(form.get("dms_ref_no","")).split())[:60]
            d.pop("dms_area_id",None)
            d.pop("dms_ref_no",None)
        if collection == "anpassung":
            payload = json.loads(row.payload)
            history = dict(payload.get("anpassungen") or {})
            legacy = payload.get("anpassung") or {}
            if legacy.get("jahr"):
                history.setdefault(str(legacy["jahr"]), legacy)
            history[str(d["jahr"])] = dict(cleaned, jahr=d["jahr"])
            payload["anpassungen"] = history
            payload["anpassung"] = history[max(history)]
        else:
            payload = {**d, **cleaned}
        if collection == "testate" and d.get("ausgestellt") and cleaned.get("ausgestellt") and d.get("ausgestellt") != cleaned["ausgestellt"] and (d.get("assetId") or d.get("gueltigBis")):
            prior = {k: d.get(k, "") for k in ("assetId", "assetName", "ausgestellt", "gueltigBis")}
            if prior not in (payload.get("historie") or []):
                payload["historie"] = list(payload.get("historie") or []) + [prior]
        if collection in ("testate", "schulungen", "auflagen"):
            file = form.get("datei")
            if file and getattr(file, "filename", ""):
                content = await file.read(MAX_FILE + 1)
                if len(content) > MAX_FILE:
                    raise ValueError("Datei zu groß (maximal 20 MB).")
                doc = KitaDocument(id=uuid.uuid4().hex, name=str(file.filename).replace("\\", "/").split("/")[-1][:255], media_type=media(content), content=content)
                if d.get("assetId"):
                    prior = {k: d.get(k, "") for k in ("assetId", "assetName", "ausgestellt", "gueltigBis")}
                    if prior not in (payload.get("historie") or []):
                        payload["historie"] = list(payload.get("historie") or []) + [prior]
                payload.update(assetId=doc.id, assetName=doc.name)
                db.add(doc)
                db.flush()
                kd.store(db, user, doc, data_for(db), (payload["kita"], collection, key), paths)
        if collection == "config":
            payload["config_revision"] = uuid.uuid4().hex  # Preserve optimistic locking for binding-only edits.
        payload["geaendert"] = now().isoformat()
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        db.rollback()
        kd.cleanup(paths)
        raise HTTPException(422, "Dokument konnte nicht abgelegt werden." if isinstance(exc, OSError) else str(exc)) from None
    except Exception:
        db.rollback()
        kd.cleanup(paths)
        raise
    if row:
        row.payload = encoded
    else:
        db.add(KitaRecord(collection=real, key=key, payload=encoded))
    audit(db, user, "save", collection + "/" + key, key if real=="kitas" else payload.get("kita",""), ", ".join(label for field,label,_,_ in be.FIELDS[collection] if str(d.get(field,""))!=str(cleaned.get(field,""))) or "Fachvermerk gespeichert")
    if paths:
        kj.record(db,user,"document_added",collection,key,payload.get("kita",""),payload.get("assetName",""))
    try:
        if collection == "kitas" and node is not None:
            db.flush()
            db.add(KitaOrgLink(kita_key=key, org_id=node.id))
        commit(db)
    except Exception:
        db.rollback()
        kd.cleanup(paths)
        raise
    flash(request, "Eintrag gespeichert.")
    if collection=="config":
        from .main import _badge_cache
        _badge_cache.clear()
    back = wf.safe_back(form.get("overview_back"))
    if back:
        return redirect(back)
    kid = key if real == "kitas" else payload.get("kita")
    return redirect(ROOT + ("?kita=" + quote(kid) if kid else "?tab=" + ("kontakte" if real == "kontakte" else "start")))


@app.post(ROOT + "/delete/{collection}/{key}", dependencies=[Depends(check_csrf)])
async def kita_be_delete(request: Request, collection: str, key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True)
    if collection not in ("kontakte", "auflagen", "schulungen"):
        raise HTTPException(403, "Einrichtungen und Testathistorien werden nicht gelöscht.")
    row = db.get(KitaRecord, (collection, key))
    if not row:
        raise HTTPException(404)
    form = await request.form()
    if str(row.version) != form.get("version"):
        raise HTTPException(409)
    d = json.loads(row.payload)
    db.delete(row)
    if d.get("assetId"):
        doc = db.get(KitaDocument, d["assetId"])
        if doc:
            # Do not delete shared legacy assets.
            refs = [r for r in db.scalars(select(KitaRecord)) if r is not row and d["assetId"] in r.payload]
            if not refs and not db.get(KitaDmsLink, doc.id):
                db.delete(doc)
    audit(db, user, "delete", collection + "/" + key,d.get("kita",""))
    commit(db)
    return redirect(wf.safe_back(form.get("overview_back")) or (wf.facility_href(d.get("kita",""),collection,key) if d.get("kita") else ROOT+"?tab=kontakte"))


@app.get(ROOT + "/dokument/{key}")
def kita_be_document(key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user)
    doc = db.get(KitaDocument, key)
    if not doc:
        raise HTTPException(404)
    link=db.get(KitaDmsLink,key)
    audit(db, user, "download", key,link.kita_id if link else "",doc.name)
    commit(db)
    file = kd.destination(db, key)
    if file:
        if "dms" not in enabled_modules():
            raise HTTPException(409, "Die Dokumentenablage ist deaktiviert.")
        return private(redirect(f"/dms/r/{file.record_id}/files/{file.id}"))
    if db.get(KitaDmsLink, key) or not doc.content:
        raise HTTPException(404, "Verknüpfter Nachweis nicht verfügbar.")
    response = Response(doc.content, media_type=ku.DOCX if doc.media_type=="application/docx" else doc.media_type, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(doc.name, safe=""), "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})
    return private(response)


@app.get(ROOT + "/akte/{key}")
def kita_be_dms_record(key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user)
    file = kd.destination(db, key)
    if file and "dms" in enabled_modules():
        return private(redirect(f"/dms/r/{file.record_id}"))
    if db.get(KitaDmsLink, key):
        raise HTTPException(409, "Die Dokumentenablage oder der Nachweis ist nicht verfügbar.")
    return private(redirect(ROOT + "/dokument/" + quote(key, safe="")))


@app.post(ROOT + "/dms-migration", dependencies=[Depends(check_csrf)])
def kita_be_dms_migration(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True, admin=True)
    if "dms" not in enabled_modules():
        raise HTTPException(409,"Bitte zuerst die Dokumentenablage aktivieren.")
    moved, failed = kd.migrate_pending(db,user)
    audit(db,user,"dms_migration",f"{moved}/{failed}")
    commit(db)
    flash(request,f"{moved} Bestandsnachweise in der TAKT-Ablage abgelegt. {failed} fehlgeschlagen; Originaldaten bleiben erhalten.", "error" if failed else "ok")
    return redirect(ROOT + "?tab=dokumente")


@app.get(ROOT + "/mail/{collection}/{key}")
def kita_be_mail(request: Request, collection: str, key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    response=mail_page(request,user,db,collection,key)
    kj.record(db,user,"mail_draft",collection,key)
    commit(db)
    return response


def mail_page(request,user,db,collection,key,values=None,error="",attempted=False):
    from .profiles import email_signature
    access(user)
    data = data_for(db)
    signature = email_signature(user)
    if collection == "testate":
        parts = key.split("__")
        if len(parts) != 2 or parts[0] not in data["kitas"] or parts[1] not in be.TESTATE:
            raise HTTPException(404)
        mail = be.mail_text(data, *parts, signature=signature)
    elif collection == "auflagen" and key in data["auflagen"]:
        mail = be.auflage_mail(data, key, signature)
    else:
        raise HTTPException(404)
    row = db.get(KitaRecord, (collection, key))
    kid=parts[0] if collection=="testate" else data["auflagen"][key]["kita"]
    if values is not None:
        mail = {**mail,"to":str(values.get("recipient",""))[:2000],"subject":str(values.get("subject",""))[:255],"body":str(values.get("body",""))[:30000],"mark":values.get("mark")=="1"}
    cfg=get_settings(db)
    return page(request,user,mode="mail",mail=mail,collection=collection,key=key,mail_source_href=wf.facility_href(kid,collection,key),action_back=wf.safe_back(values.get("back")) if values else wf.safe_back(request.query_params.get("back")),upload_ready="dms" in enabled_modules(),version=row.version if row else 0,signature_present=bool(signature),smtp_ready=notify.mail_configured(cfg),smtp_sender=cfg.get("mail_from",""),reply_choices=km.reply_choices(user),reply_selected=str(values.get("reply_to","")) if values else "",mail_token=uuid.uuid4().hex,mail_error=error,attempted=attempted)


def mark_mail(db,user,collection,key,row,d,recipient,mark):
    if not mark:
        return False
    if collection=="auflagen":
        d.update(beteiligte=recipient,informiert=now().isoformat())
    elif row and d.get("status") in {"Liegt vor","In Konzeption enthalten","Nicht erforderlich"}:
        d["neuBeantragt"]=now().isoformat()
    else:
        d.update(status="Angefragt",anfrageAm=now().isoformat())
    d["geaendert"]=now().isoformat()
    if row:
        row.payload=json.dumps(d,ensure_ascii=False)
    else:
        db.add(KitaRecord(collection=collection,key=key,payload=json.dumps(d,ensure_ascii=False)))
    return True


@app.post(ROOT + "/mail/{collection}/{key}", dependencies=[Depends(check_csrf)])
async def kita_be_mark(request: Request, collection: str, key: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True)
    if collection not in ("testate","auflagen"):
        raise HTTPException(404)
    form=await request.form()
    _,row,d=target(db,collection,key)
    if collection=="auflagen" and not row:
        raise HTTPException(404)
    if str(row.version if row else 0)!=form.get("version"):
        raise HTTPException(409,"Der Fachdatensatz wurde inzwischen geändert.")
    recipient=str(form.get("recipient","")).strip()
    if len(recipient)>2000 or any(ord(c)<32 for c in recipient):
        raise HTTPException(422,"Ungültige Empfängerangabe.")
    if form.get("confirm_sent")!="1":
        return mail_page(request,user,db,collection,key,form,"Bitte bestätigen, dass die E-Mail tatsächlich extern versendet wurde.")
    if mark_mail(db,user,collection,key,row,d,recipient,True):
        audit(db,user,"mail_extern_vermerkt",collection+"/"+key,d["kita"],"Empfänger: "+recipient+" · Betreff: "+str(form.get("subject",""))[:255])
        commit(db)
    flash(request,"Externer Versand als eigene Bestätigung vermerkt. TAKT hat keine E-Mail verschickt.")
    return redirect(wf.safe_back(form.get("back")) or wf.facility_href(d["kita"],collection,key))


@app.post(ROOT + "/mail/{collection}/{key}/send", dependencies=[Depends(check_csrf)])
async def kita_be_send(request: Request, collection: str, key: str, user: User=Depends(current_user), db: Session=Depends(get_db)):
    from starlette.concurrency import run_in_threadpool
    from sqlalchemy import func
    access(user,edit=True)
    if collection not in ("testate","auflagen"):
        raise HTTPException(404)
    form=await request.form()
    _,row,d=target(db,collection,key)
    if collection=="auflagen" and not row:
        raise HTTPException(404)
    kid=d["kita"]
    version=str(row.version if row else 0)
    if version!=form.get("version"):
        raise HTTPException(409,"Der Fachdatensatz wurde inzwischen geändert.")
    cfg=get_settings(db)
    if not notify.mail_configured(cfg):
        return mail_page(request,user,db,collection,key,form,"Der zentrale E-Mail-Versand ist nicht eingerichtet.")
    try:
        recipient,subject,body,reply=km.clean(form,user)
    except ValueError as exc:
        return mail_page(request,user,db,collection,key,form,str(exc))
    token=str(form.get("mail_token",""))
    if not re.fullmatch(r"[a-f0-9]{32}",token):
        raise HTTPException(422,"Ungültiger Versandtoken.")
    # Acquire the SQLite writer lock before checking the per-person quota and token.
    from sqlalchemy import update
    db.execute(update(User).where(User.id==user.id).values(name=User.name))
    if db.get(KitaMailAttempt,token):
        db.rollback()
        return mail_page(request,user,db,collection,key,form,"Dieser Versand wurde bereits ausgelöst. Bitte Versandstatus prüfen; nicht erneut senden.",attempted=True)
    recent=db.scalar(select(func.count(KitaMailAttempt.token)).where(KitaMailAttempt.actor_id==user.id,KitaMailAttempt.at>=utcnow()-timedelta(hours=1))) or 0
    if recent>=20:
        db.rollback()
        return mail_page(request,user,db,collection,key,form,"Versandlimit erreicht (20 Nachrichten je Stunde).")
    db.add(KitaMailAttempt(token=token,actor_id=user.id,collection=collection,item_key=key,status="sending"))
    kj.record(db,user,"mail_send_started",collection,key,kid,"Empfänger: "+recipient+" · Betreff: "+subject)
    commit(db)
    # No DB transaction/lock across the network call. No automatic retry.
    try:
        outcome=await run_in_threadpool(km.send,cfg,recipient,subject,body,reply)
    except Exception:
        outcome="unknown"
    attempt=db.get(KitaMailAttempt,token)
    attempt.status=outcome
    audit(db,user,"mail_"+outcome,collection+"/"+key,kid,"Empfänger: "+recipient+" · Betreff: "+subject)
    commit(db)  # Durable send result, even if the Fachdatensatz changed meanwhile.
    if outcome!="sent":
        messages={"failed":"Der SMTP-Server hat die Nachricht nicht angenommen. Kein Fachvermerk gesetzt. Bitte Versandkonfiguration/Empfänger prüfen.",
                  "partial":"Der SMTP-Server hat nur einen Teil der Empfänger angenommen. Kein Fachvermerk gesetzt. Bitte gesendete Nachrichten prüfen.",
                  "unknown":"Versandstatus unklar (z. B. Verbindungsabbruch). Kein Fachvermerk gesetzt. Bitte vor erneutem Versand den Postausgang prüfen."}
        return mail_page(request,user,db,collection,key,form,messages.get(outcome,messages["unknown"]),attempted=True)
    _,row,d=target(db,collection,key)
    if str(row.version if row else 0)!=version:
        flash(request,"E-Mail vom SMTP-Server angenommen. Fachdatensatz wurde zwischenzeitlich geändert; kein Fachvermerk gesetzt.","error")
    elif form.get("mark")=="1":
        try:
            mark_mail(db,user,collection,key,row,d,recipient,True)
            audit(db,user,"mail_versand_vermerkt",collection+"/"+key)
            commit(db)
            flash(request,"E-Mail versendet (SMTP-Annahme bestätigt) und Fachvermerk gespeichert.")
        except HTTPException:
            flash(request,"E-Mail versendet. Der Fachvermerk konnte wegen einer gleichzeitigen Änderung nicht gespeichert werden.","error")
    else:
        flash(request,"E-Mail versendet (SMTP-Annahme bestätigt). Fachstatus unverändert.")
    return redirect(wf.safe_back(form.get("back")) or wf.facility_href(kid,collection,key))


@app.post(ROOT + "/import", dependencies=[Depends(check_csrf)])
async def kita_be_import(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user, edit=True, admin=True)
    if db.scalar(select(KitaRecord).where(KitaRecord.collection != "config").limit(1)) or db.scalar(select(KitaDocument).limit(1)):
        raise HTTPException(409, "Import nur in eine leere Fachakte möglich.")
    form = await request.form()
    upload = form.get("archive")
    if not getattr(upload, "filename", ""):
        raise HTTPException(422, "ZIP-Datei auswählen.")
    raw = await upload.read(MAX_IMPORT + 1)
    if len(raw) > MAX_IMPORT:
        raise HTTPException(413)
    paths = []
    try:
        from sqlalchemy import text
        db.execute(text("UPDATE kita_be_records SET version=version WHERE collection=''"))
        if db.scalar(select(KitaRecord).where(KitaRecord.collection != "config").limit(1)) or db.scalar(select(KitaDocument).limit(1)):
            raise HTTPException(409, "Import nur in eine leere Fachakte möglich.")
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = z.infolist()
            if len(infos) > 1000 or sum(i.file_size for i in infos) > MAX_IMPORT or len({i.filename for i in infos}) != len(infos):
                raise ValueError("Archiv zu groß oder nicht eindeutig.")
            names = [i.filename for i in infos if i.filename in ("seed.json", "kita-betriebserlaubnis/seed.json")]
            if len(names) != 1:
                raise ValueError("seed.json fehlt oder ist nicht eindeutig.")
            prefix = names[0][:-len("seed.json")]
            source = json.loads(z.read(names[0]))
            if not isinstance(source, dict) or set(source) != set(be.COLLECTIONS):
                raise ValueError("Unbekanntes Datenformat.")
            docs = {}
            for c, records in source.items():
                if not isinstance(records, dict):
                    raise ValueError("Ungültige Sammlung.")
                for key, d in records.items():
                    if not be.ID_RE.fullmatch(key) or not isinstance(d, dict):
                        raise ValueError("Ungültiger Datensatz.")
                    be.clean(c, {**({"vorlaufTestate": 6, "vorlaufSchulungen": 3} if c == "config" else {}), **d})
                    if c in ("testate", "auflagen", "schulungen") and d.get("kita") not in source["kitas"]:
                        raise ValueError("Unbekannte Einrichtung.")
                    if c == "testate" and (d.get("typ") not in be.TESTATE or key != d["kita"] + "__" + d["typ"]):
                        raise ValueError("Ungültiges Testat.")
                    if c == "config" and key != "settings":
                        raise ValueError("Unbekannte Konfiguration.")
                    history = d.get("historie", [])
                    if not isinstance(history, list):
                        raise ValueError("Ungültige Historie.")
                    for ref in [d, *history]:
                        if not isinstance(ref, dict):
                            raise ValueError("Ungültige Dokumentreferenz.")
                        asset = ref.get("assetId")
                        if not asset:
                            continue
                        if not isinstance(asset, str) or not re.fullmatch(r"[a-f0-9]{32}", asset):
                            raise ValueError("Ungültige Dokument-ID.")
                        if asset not in docs:
                            content = z.read(prefix + "seed-uploads/" + asset)
                            if len(content) > MAX_FILE:
                                raise ValueError("Dokument zu groß.")
                            name = str(ref.get("assetName") or "Nachweis")[:255]
                            docs[asset] = KitaDocument(id=asset, name=name, media_type=media(content), content=content)
                    # Existing settings are preserved; never import a hard-coded signature.
                    if c == "config":
                        for private_setting in ("signatur","dms_area_id","dms_ref_no","kita_group_id"):
                            d.pop(private_setting,None)
                        if db.get(KitaRecord, (c, key)):
                            continue
                    db.add(KitaRecord(collection=c, key=key, payload=json.dumps(d, ensure_ascii=False, allow_nan=False)))
            db.add_all(docs.values())
            db.flush()
            refs = kd.refs(source)
            for asset, doc in docs.items():
                kd.store(db, user, doc, source, refs.get(asset, ("", "", "")), paths)
        ko.import_unlinked(db, user)
        audit(db, user, "import", "legacy_seed")
        commit(db)
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, OverflowError, RuntimeError, OSError) as exc:
        db.rollback()
        kd.cleanup(paths)
        raise HTTPException(422, "Import fehlgeschlagen: Archiv, Fachdaten oder DMS prüfen. Originaldaten bleiben erhalten.") from None
    except Exception:
        db.rollback()
        kd.cleanup(paths)
        raise
    flash(request, "Fachdaten und Dokumente importiert.")
    return redirect(ROOT)


@app.get(ROOT + "/audit")
def kita_be_audit(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    access(user)
    data=data_for(db,user)
    kid=request.query_params.get("kita","")
    if kid and kid not in data["kitas"]:raise HTTPException(404)
    offset=min(100000,max(0,int(request.query_params.get("offset","0")))) if request.query_params.get("offset","0").isdigit() else 0
    rows,more=kj.events(db,data,kid,100,offset)
    old=db.scalars(select(KitaAudit).order_by(KitaAudit.id.desc()).limit(100)).all() if user.is_admin and not kid and offset==0 else []
    return page(request,user,mode="audit",journal_rows=rows,journal_more=more,journal_offset=offset,journal_kita=kid,data=data,rows=old)


@app.post(ROOT+"/mail/{collection}/{key}/upload-link",dependencies=[Depends(check_csrf)])
async def kita_upload_link(request:Request,collection:str,key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from .config import settings
    from .main import rate_limit
    access(user,edit=True)
    rate_limit(request,"kita_upload_issue",20,600)
    if collection not in ("testate","auflagen"):raise HTTPException(404)
    form=await request.form()
    _,row,d=target(db,collection,key)
    if str(row.version if row else 0)!=form.get("version"):raise HTTPException(409,"Fachdatensatz geändert.")
    try:
        recipient,subject,body,reply=km.clean(form,user)
        days=int(form.get("upload_days","14"))
        if not 1<=days<=30:raise ValueError("Gültigkeit: 1 bis 30 Tage.")
    except ValueError as exc:
        return mail_page(request,user,db,collection,key,form,str(exc))
    if ROOT+"/upload/" in body:
        return mail_page(request,user,db,collection,key,form,"Im Entwurf befindet sich bereits ein Uploadlink. Bestehende Freigaben können im Prüfeingang widerrufen werden.")
    link,raw=ku.issue(db,user,d["kita"],collection,key,recipient,days)
    commit(db)
    url=settings.portal_base_url.rstrip("/")+ROOT+"/upload/"+raw
    body=body+"\n\nUnterlagen können Sie bis zum "+be.fmt(link.expires_at.date())+" über folgenden geschützten Uploadlink einreichen (PDF oder DOCX):\n"+url+"\n"
    return mail_page(request,user,db,collection,key,{**dict(form),"body":body},"Uploadfreigabe erstellt. Bitte E-Mail jetzt prüfen und versenden.")


def upload_response(request,token,error="",success=False):
    return private(render(request,"kita_be_upload.html",None,token=token,error=error,success=success))


@app.get(ROOT+"/upload/{token}")
def kita_upload_public(request:Request,token:str,db:Session=Depends(get_db)):
    from .main import rate_limit
    rate_limit(request,"kita_upload_view",120,600)
    ku.resolve(db,token)
    return upload_response(request,token)


@app.post(ROOT+"/upload/{token}")
async def kita_upload_public_post(request:Request,token:str,db:Session=Depends(get_db)):
    from .main import rate_limit
    from .security import csrf_valid
    rate_limit(request,"kita_upload_write",20,600)
    ku.resolve(db,token)
    # Bound actual streamed bytes, including multipart overhead, before parsing.
    from starlette.requests import Request as StarletteRequest
    data=bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data)>ku.MAX_FILE+65536:raise HTTPException(413,"Datei zu groß.")
    sent=False
    async def receive():
        nonlocal sent
        if sent:return {"type":"http.disconnect"}
        sent=True
        return {"type":"http.request","body":bytes(data),"more_body":False}
    bounded=StarletteRequest(request.scope,receive)
    async with bounded.form(max_files=1,max_fields=3) as form:
        if not csrf_valid(request.session,form.get("csrf")):raise HTTPException(400,"Ungültige Sitzung.")
        upload=form.get("file")
        if not getattr(upload,"filename",""):return upload_response(request,token,"Bitte Datei auswählen.")
        content=await upload.read(ku.MAX_FILE+1)
        try:
            link=ku.resolve(db,token,lock=True)
            ku.receive(db,link,upload.filename,content)
            commit(db)
        except ValueError as exc:
            db.rollback()
            return upload_response(request,token,str(exc))
    return upload_response(request,token,success=True)


@app.get(ROOT+"/eingang")
def kita_inbox(request:Request,user:User=Depends(current_user),db:Session=Depends(get_db)):
    access(user)
    data=data_for(db,user)
    from sqlalchemy.orm import defer
    kid=request.query_params.get("kita","")
    if kid and kid not in data["kitas"]:raise HTTPException(404)
    state=request.query_params.get("state","pending")
    state=state if state in ("pending","accepted","rejected","all") else "pending"
    q=select(KitaIncoming,KitaUploadRequest).join(KitaUploadRequest,KitaIncoming.request_id==KitaUploadRequest.id).options(defer(KitaIncoming.content))
    lq=select(KitaUploadRequest)
    if kid:q=q.where(KitaUploadRequest.kita_id==kid);lq=lq.where(KitaUploadRequest.kita_id==kid)
    if state!="all":q=q.where(KitaIncoming.status==state)
    rows=list(db.execute(q.order_by(KitaIncoming.at.desc()).limit(200)))
    links=list(db.scalars(lq.order_by(KitaUploadRequest.created_at.desc()).limit(200)))
    return page(request,user,mode="inbox",incoming=rows,upload_links=links,data=data,dms_on="dms" in enabled_modules(),at=utcnow(),inbox_kita=kid,inbox_state=state)


@app.get(ROOT+"/eingang/{key}/download")
def kita_incoming_download(key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    access(user,edit=True)
    row=db.get(KitaIncoming,key)
    if not row or row.status!="pending" or not row.content:raise HTTPException(404)
    link=db.get(KitaUploadRequest,row.request_id)
    kj.record(db,user,"download",link.collection,link.item_key,link.kita_id,"Eingang zur Prüfung: "+row.name)
    commit(db)
    return private(Response(row.content,media_type="application/octet-stream",headers={"Content-Disposition":"attachment; filename*=UTF-8''"+quote(row.name,safe=""),"X-Content-Type-Options":"nosniff","Content-Security-Policy":"sandbox"}))


@app.post(ROOT+"/eingang/{key}/review",dependencies=[Depends(check_csrf)])
async def kita_review(request:Request,key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from sqlalchemy import update
    access(user,edit=True)
    form=await request.form()
    db.execute(update(KitaIncoming).where(KitaIncoming.id==key).values(status=KitaIncoming.status))
    row=db.get(KitaIncoming,key)
    if not row or row.status!="pending":raise HTTPException(409,"Eingang bereits bearbeitet.")
    link=db.get(KitaUploadRequest,row.request_id)
    reason=str(form.get("reason","")).strip()[:1000]
    decision=form.get("decision")
    paths=[]
    try:
        if decision=="reject":
            if not reason:raise ValueError("Bitte Ablehnungsgrund angeben.")
            row.status="rejected"
            row.content=b""
            kj.record(db,user,"upload_rejected",link.collection,link.item_key,link.kita_id,row.name+" · "+reason)
        elif decision=="accept":
            if form.get("checked")!="1":raise ValueError("Bitte fachliche Prüfung bestätigen.")
            _,source,payload=target(db,link.collection,link.item_key)
            if link.collection=="auflagen" and not source:raise ValueError("Auflage nicht mehr vorhanden.")
            if str(source.version if source else 0)!=str(form.get("source_version","")):
                raise ValueError("Fachdatensatz wurde geändert. Bitte Prüfmaske neu öffnen.")
            name,mime=ku.validate(row.name,row.content)
            doc=KitaDocument(id=uuid.uuid4().hex,name=name,media_type="application/docx" if mime==ku.DOCX else mime,content=row.content)
            db.add(doc);db.flush()
            # Preserve the old evidence and its dates. Do not silently mark valid.
            if payload.get("assetId"):
                prior={k:payload.get(k,"") for k in ("assetId","assetName","ausgestellt","gueltigBis")}
                payload["historie"]=list(payload.get("historie") or [])+[prior]
            payload.update(assetId=doc.id,assetName=doc.name,geaendert=now().isoformat())
            if link.collection=="testate":
                payload.update(ausgestellt="",gueltigBis="",status="Liegt vor",neuBeantragt="")
                for field in ("ausgestellt","gueltigBis"):
                    value=str(form.get(field,""))
                    if value and not be.day(value):raise ValueError("Ungültiges Nachweisdatum.")
                    payload[field]=value
                if payload["ausgestellt"] and payload["gueltigBis"] and payload["ausgestellt"]>payload["gueltigBis"]:raise ValueError("Gültigkeit endet vor Ausstellung.")
            if source:source.payload=json.dumps(payload,ensure_ascii=False)
            else:db.add(KitaRecord(collection=link.collection,key=link.item_key,payload=json.dumps(payload,ensure_ascii=False)))
            db.flush()
            kd.store(db,user,doc,data_for(db),(link.kita_id,link.collection,link.item_key),paths)
            row.status="accepted";row.asset_id=doc.id;row.content=b""
            kj.record(db,user,"upload_accepted",link.collection,link.item_key,link.kita_id,name+" · "+reason)
        else:raise ValueError("Ungültige Entscheidung.")
        row.reviewed_by=user.id;row.reviewed_at=utcnow();row.reason=reason
        commit(db)
    except (ValueError,OSError) as exc:
        db.rollback();kd.cleanup(paths);flash(request,str(exc),"error")
        return redirect(ROOT+"/eingang/"+key)
    except Exception:
        db.rollback();kd.cleanup(paths);raise
    flash(request,"Eingang geprüft und bearbeitet.")
    return redirect(ROOT+"/eingang")


@app.get(ROOT+"/eingang/{key}")
def kita_review_page(request:Request,key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    access(user,edit=True)
    row=db.get(KitaIncoming,key)
    if not row or row.status!="pending":raise HTTPException(404)
    link=db.get(KitaUploadRequest,row.request_id)
    source=db.get(KitaRecord,(link.collection,link.item_key))
    return page(request,user,mode="review",incoming_row=row,upload_link=link,source_version=source.version if source else 0,data=data_for(db,user),dms_on="dms" in enabled_modules())


@app.post(ROOT+"/upload-freigabe/{key}/revoke",dependencies=[Depends(check_csrf)])
def kita_revoke(request:Request,key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from sqlalchemy import update
    access(user,edit=True)
    db.execute(update(KitaUploadRequest).where(KitaUploadRequest.id==key).values(token_hash=KitaUploadRequest.token_hash))
    row=db.get(KitaUploadRequest,key)
    if not row:raise HTTPException(404)
    if not row.revoked_at:
        row.revoked_at=utcnow()
        kj.record(db,user,"upload_revoke",row.collection,row.item_key,row.kita_id)
        commit(db)
    return redirect(ROOT+"/eingang")


@app.post(ROOT+"/mail/{collection}/{key}/event",dependencies=[Depends(check_csrf)])
async def kita_mail_event(request:Request,collection:str,key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from .main import rate_limit
    access(user)
    rate_limit(request,"kita_mail_event",60,600)
    if collection not in ("testate","auflagen"):raise HTTPException(404)
    _,row,d=target(db,collection,key)
    form=await request.form()
    action={"copied":"mail_copied","client":"mail_client_opened"}.get(form.get("event"))
    if not action:raise HTTPException(422)
    kj.record(db,user,action,collection,key,d["kita"])
    commit(db)
    return Response(status_code=204)

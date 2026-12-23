"""Source-backed nonholding priority review using the existing waiting record."""
import json,re
from datetime import timedelta,datetime
from hashlib import sha256
from .db import ResourceClub,User,utcnow,to_local

FORM_KEYS={"priority_authority","priority_terms","priority_locator"}


def canonical(raw):
    from .resource_rule_policies import decision_text,locator
    if type(raw) is not dict or set(raw)!={"authority","terms","source_locator"}:
        raise ValueError("Unvollständige Regel zur Vorrangprüfung.")
    return {"authority":decision_text(raw["authority"],160,"Zuständige Stelle"),
            "terms":decision_text(raw["terms"],500,"Belegter Vorrangtatbestand"),
            "source_locator":locator(raw["source_locator"])}


def from_form(data):
    authority,terms,ref=(str(data.get(k) or "").strip() for k in ("priority_authority","priority_terms","priority_locator"))
    if not any((authority,terms,ref)):return None
    return canonical({"authority":authority,"terms":terms,"source_locator":ref})


def form_values(row):
    if row is None:return {}
    row=canonical(row)
    return {"priority_authority":row["authority"],"priority_terms":row["terms"],"priority_locator":row["source_locator"]}


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def quote_snapshot(policy,proof):
    return {"policy":canonical(policy),"sources":[{k:d[k] for k in ("law_id","source_anchor","source_digest","day")} for d in proof]}


def snapshot(w):
    from . import res_wait
    raw=res_wait.data_of(w).get("_priority_review")
    if raw is None:return None
    if (type(raw) is not dict or set(raw)!={"policy","sources"} or canonical(raw["policy"])!=raw["policy"]
            or type(raw["sources"]) is not list or not raw["sources"] or any(type(row) is not dict or set(row)!={"law_id","source_anchor","source_digest","day"} for row in raw["sources"])):
        raise ValueError("Der belegte Vorrangprüfstand ist nicht mehr eindeutig.")
    return raw


def candidate(db,w,*,allow_busy=False,held=False,now=None):
    from . import res_wait,resource_price_rules
    info=snapshot(w)
    if not info or not res_wait.rule_available(db,w.resource,priority=True):raise ValueError("Die Vorrangprüfregel ist nicht mehr verfügbar.")
    club=db.get(ResourceClub,w.club_id) if w.club_id else None
    if not res_wait.rule_owner_matches(w,club):raise ValueError("Die Identität der anfragenden Person ist nicht mehr eindeutig.")
    q=resource_price_rules.quote_rule_booking(db,w.resource,res_wait.data_of(w),club=club,
        allow_busy=allow_busy,request_at=now or utcnow(),wait_token=w.token if held else "")
    if not res_wait.same_scope(w,q) or q.get("priority_review")!=info:
        raise ValueError("Raum, Zeitraum oder Vorrangprüfgrundlage haben sich geändert. Bitte neu prüfen.")
    return q


def context(db,w,actor):
    from . import resources as rs
    if w.status!="priority" or w.starts_at<=utcnow() or not actor.active or rs.level(db,actor,w.resource)<3:
        raise ValueError("Nur die zuständige Verwaltung darf eine offene Vorrangprüfung bearbeiten.")
    info=snapshot(w)
    if not info:raise ValueError("Keine belegte Vorrangprüfung vorhanden.")
    return info


def preview(db,w,actor,raw):
    from .resource_rule_policies import decision_text
    info=context(db,w,actor)
    authority=decision_text(raw.get("authority"),160,"Zuständige Stelle")
    if authority.casefold()!=info["policy"]["authority"].casefold():
        raise ValueError("Die dokumentierte Stelle stimmt nicht mit der belegten Zuständigkeitsregel überein.")
    reference=decision_text(raw.get("reference"),200,"Entscheidungsnachweis")
    reason=decision_text(raw.get("reason"),500,"Begründung")
    try:q=candidate(db,w)
    except ValueError as exc:
        raise ValueError("Der Zeitraum kann noch nicht angeboten werden. Vorhandene Belegungen oder Sperren gesondert klären; es wurde nichts aufgehoben.") from exc
    draft={"v":1,"wait_id":w.id,"actor_id":actor.id,"authority":authority,"reference":reference,"reason":reason,
           "request_digest":digest(info),"quote_revision":q["revision"],"starts_at":w.starts_at.isoformat(),
           "ends_at":w.ends_at.isoformat(),"unit_ids":w.unit_ids,"email":w.email,"name":w.name}
    return draft,digest(draft),q


def decision_current(db,w,q):
    from . import res_wait
    try:
        info=snapshot(w)
        decision=res_wait.data_of(w).get("_priority_decision")
        if type(decision) is not dict or set(decision)!={"draft","revision","at","digest"}:
            return False
        draft=decision["draft"]
        if (decision["digest"]!=digest({k:v for k,v in decision.items() if k!="digest"}) or decision["revision"]!=digest(draft)
            or draft["wait_id"]!=w.id or draft["request_digest"]!=digest(info) or draft["starts_at"]!=w.starts_at.isoformat()
            or draft["ends_at"]!=w.ends_at.isoformat() or draft["unit_ids"]!=w.unit_ids or draft["email"]!=w.email or draft["name"]!=w.name
            or draft["authority"].casefold()!=info["policy"]["authority"].casefold()
            or q.get("priority_review")!=info):
            return False
        if not db.get(User,draft["actor_id"]):return False
        return datetime.fromisoformat(decision["at"])<=utcnow()
    except (ValueError,TypeError,KeyError,AttributeError):return False


def offer(db,w,actor,raw,revision):
    from . import res_wait,mailtpl,notify
    draft,recomputed,q=preview(db,w,actor,raw)
    if revision!=recomputed:raise ValueError("Der geprüfte Vorrangstand hat sich geändert. Bitte erneut prüfen.")
    decision={"draft":draft,"revision":revision,"at":utcnow().isoformat()}
    data=dict(res_wait.data_of(w));data["_priority_decision"]=decision|{"digest":digest(decision)}
    w.data_json=json.dumps(data,ensure_ascii=False,sort_keys=True)
    w.status,w.offered_at="offered",utcnow()
    w.offer_until=min(w.offered_at+timedelta(hours=res_wait.OFFER_HOURS),w.starts_at)
    db.flush()
    subject,body=mailtpl.render(db,"res_priority_offer",{"name":w.name,"ressource":w.resource.name,"zeitraum":res_wait.when(w),
        "frist":to_local(w.offer_until).strftime("%d.%m.%Y, %H:%M Uhr"),"link":res_wait.link(w)})
    if not notify.enqueue(db,w.email,subject,body,"res_priority_offer",guard={"type":"resource_rule_wait_offer","wait_id":w.id,"until":w.offer_until.isoformat()}):
        raise ValueError("Das Angebot konnte nicht vorbereitet werden. Keine Vormerkung gespeichert.")
    return q


def remember_booking(b,w):
    from . import res_wait
    if not res_wait.is_priority(w):return
    info=res_wait.data_of(w).get("_priority_decision")
    if not info:raise ValueError("Kein belegter Vorrangentscheid vorhanden.")
    inputs=json.loads(b.rule_inputs_json or "{}")
    inputs["priority_wait"]={"id":w.id,"decision_digest":info["digest"]}
    b.rule_inputs_json=json.dumps(inputs,ensure_ascii=False,sort_keys=True)


def booking_proof_current(db,b,q):
    from .db import ResourceWait
    from . import res_wait
    try:
        inputs=json.loads(b.rule_inputs_json or "{}")
        info=inputs.get("priority_wait")
        if info is None and not q.get("priority_review"):return True
        from sqlalchemy import select
        linked=[row for row in db.scalars(select(ResourceWait).where(ResourceWait.booking_id==b.id)) if res_wait.is_priority(row)]
        if info is None:return not linked
        if type(info) is not dict or set(info)!={"id","decision_digest"} or len(linked)!=1:return False
        wait=linked[0]
        return wait.id==info["id"] and wait.status=="booked" and info["decision_digest"]==res_wait.data_of(wait)["_priority_decision"]["digest"] and decision_current(db,wait,q)
    except (ValueError,TypeError,KeyError,AttributeError):return False

def close(db,w,actor,raw):
    from . import res_wait,mailtpl,notify
    from .resource_rule_policies import decision_text
    info=context(db,w,actor)
    authority=decision_text(raw.get("authority"),160,"Zuständige Stelle")
    if authority.casefold()!=info["policy"]["authority"].casefold():
        raise ValueError("Die dokumentierte Stelle stimmt nicht mit der belegten Zuständigkeitsregel überein.")
    reference=decision_text(raw.get("reference"),200,"Entscheidungsnachweis")
    reason=decision_text(raw.get("reason"),500,"Begründung")
    decision={"v":1,"wait_id":w.id,"actor_id":actor.id,"authority":authority,"reference":reference,
              "reason":reason,"request_digest":digest(info),"at":utcnow().isoformat()}
    data=dict(res_wait.data_of(w));data["_priority_closure"]=decision|{"digest":digest(decision)}
    w.data_json=json.dumps(data,ensure_ascii=False,sort_keys=True)
    w.status="priority_closed"
    db.flush()
    subject,body=mailtpl.render(db,"res_priority_closed",{"name":w.name,"ressource":w.resource.name,
                "zeitraum":res_wait.when(w),"link":res_wait.link(w)})
    if not notify.enqueue(db,w.email,subject,body,"res_priority_closed",guard={"type":"resource_priority_closed","wait_id":w.id,"digest":digest(decision)}):
        raise ValueError("Die Information konnte nicht vorbereitet werden. Keine Entscheidung gespeichert.")


def closure_current(w,expected):
    from . import res_wait
    try:
        raw=res_wait.data_of(w)["_priority_closure"]
        return w.status=="priority_closed" and raw["digest"]==expected==digest({k:v for k,v in raw.items() if k!="digest"}) and raw["wait_id"]==w.id and raw["request_digest"]==digest(snapshot(w))
    except (ValueError,TypeError,KeyError,AttributeError):return False

def reviewed_for_view(db,b):
    """Internal view of the original decision, never part of the public quote."""
    from .db import ResourceWait
    from . import res_wait
    try:
        inputs=json.loads(b.rule_inputs_json or "{}")
        info=inputs["priority_wait"]
        w=db.get(ResourceWait,info["id"])
        if not w or w.booking_id!=b.id or w.status!="booked" or not booking_proof_current(db,b,{"priority_review":inputs["priority_review"]}):
            return None
        stored=res_wait.data_of(w)["_priority_decision"]
        draft=stored["draft"]
        return {"authority":draft["authority"],"reference":draft["reference"],"reason":draft["reason"],"at":datetime.fromisoformat(stored["at"]),
                "source_locator":snapshot(w)["policy"]["source_locator"]}
    except (ValueError,TypeError,KeyError,AttributeError):return None

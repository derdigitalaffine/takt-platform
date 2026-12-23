"""Vereine und Dauernutzer der Ressourcenbuchung.

Ein Verein meldet sich ohne Passwort an: E-Mail-Adresse eingeben, Link aus der Mail anklicken (30 Minuten gültig),
danach bleibt er 30 Tage angemeldet (eigenes, signiertes Cookie). Angemeldet bucht er ohne erneute Angaben und ohne
Bestätigungsmail, mit seinem Tarif (Tarif gleichen Namens an der Ressource) und seiner Zahlweise:

  instant   wie alle: Zahlung mit Frist nach der Bestätigung
  invoice   Rechnung je Buchung (Überweisung), die Reservierung verfällt nicht bei Verzug
  monthly   Sammelrechnung: Buchungen eines Monats werden gemeinsam abgerechnet (Verwaltung › Vereine)
"""

import hashlib
import json
import re
import secrets
from datetime import date, datetime, time, timedelta, timezone

from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select

from .resource_input_errors import ResourceInputError
from . import links, mailtpl, notify, payments as pay, resources as rs
from .config import settings
from .db import LOCAL_TZ,ResourceBooking, ResourceClub, utcnow
from .planning import EMAIL_RE

COOKIE = "jsm_res_club"
LOGIN_DAYS = 30
LINK_MINUTES = 30
BILLING = {"instant": "sofort (wie alle)", "invoice": "Rechnung je Buchung", "monthly": "Sammelrechnung je Monat"}
_signer = URLSafeTimedSerializer(settings.secret_key, salt="res-club-login")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean(data, club: ResourceClub | None = None) -> tuple[dict, list[str]]:
    text = lambda k, n=255: " ".join(str(data.get(k, "")).split())[:n]  # noqa: E731
    values = {"name": text("club_name", 200), "contact_name": text("contact_name"),
              "email": str(data.get("email", "")).strip().lower()[:255], "phone": text("phone", 60),
              "street": text("street"), "zip": re.sub(r"\D", "", str(data.get("zip", "")))[:10], "city": text("city", 200)}
    errors = []
    if not values["name"]:
        errors.append("Bitte den Namen des Vereins bzw. der Einrichtung angeben.")
    if not EMAIL_RE.match(values["email"] or "-"):
        errors.append("Bitte eine gültige E-Mail-Adresse angeben.")
    return values, errors


def by_email(db, email: str) -> ResourceClub | None:
    return db.scalar(select(ResourceClub).where(ResourceClub.email == email.strip().lower()))


def send_login(db, email: str) -> bool:
    """Anmeldelink verschicken – nur für freigegebene, aktive Vereine. Antwortet nach außen immer gleich."""
    club = by_email(db, email)
    if club is None or not club.active or club.pending:
        return False
    token = secrets.token_urlsafe(32)
    club.token_hash, club.token_expires = _hash(token), utcnow() + timedelta(minutes=LINK_MINUTES)
    subject, body = mailtpl.render(db, "res_club_login", {"name": club.contact_name or club.name, "verein": club.name,
                                                          "link": f"{links.base('resources')}/r/login/{token}"})
    return notify.enqueue(db, club.email, subject, body, "res_club_login")


def consume(db, token: str) -> ResourceClub | None:
    club = db.scalar(select(ResourceClub).where(ResourceClub.token_hash == _hash(token))) if token else None
    if club is None or not club.active or club.pending or not club.token_expires or club.token_expires < utcnow():
        return None
    club.token_hash, club.token_expires, club.last_login_at = None, None, utcnow()
    return club


def set_cookie(response, club: ResourceClub) -> None:
    response.set_cookie(COOKIE, _signer.dumps({"id": club.id, "g": club.login_gen or 0}), max_age=LOGIN_DAYS * 86400, httponly=True,
                        samesite="lax", secure=settings.secure_cookies)


def clear_cookie(response) -> None:
    response.delete_cookie(COOKIE)


def current(request, db) -> ResourceClub | None:
    # Embedding is anonymous even if a same-site browser sends a signed club
    # cookie. The widget token authorizes only the selected public form.
    if getattr(request.state,"resource_widget",None) is not None or request.url.path.startswith("/r-embed"):
        return None
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    try:
        data = _signer.loads(raw, max_age=LOGIN_DAYS * 86400)
    except BadSignature:
        return None
    club = db.get(ResourceClub, data.get("id")) if isinstance(data, dict) else None
    if club is None or not club.active or club.pending or data.get("g", 0) != (club.login_gen or 0):
        return None   # gesperrt, gelöscht oder von der Verwaltung auf allen Geräten abgemeldet
    return club


def logout_everywhere(club: ResourceClub) -> None:
    club.login_gen = (club.login_gen or 0) + 1
    club.token_hash = club.token_expires = None


def contact(club: ResourceClub) -> dict:
    """Kontaktangaben für eine Buchung des Vereins."""
    return {"name": club.contact_name or club.name, "email": club.email, "phone": club.phone, "street": club.street,
            "zip": club.zip, "city": club.city, "organizer": club.name}


def bookings(db, club: ResourceClub, upcoming: bool = True) -> list[ResourceBooking]:
    q = select(ResourceBooking).where(ResourceBooking.club_id == club.id)
    if upcoming:
        q = q.where(ResourceBooking.ends_at > utcnow(), ResourceBooking.status.in_(rs.ACTIVE)).order_by(ResourceBooking.starts_at)
    else:
        q = q.where(ResourceBooking.ends_at <= utcnow()).order_by(ResourceBooking.starts_at.desc()).limit(100)
    return list(db.scalars(q))


# --- Sammelrechnung ---------------------------------------------------------------------------

def month_range(month: str) -> tuple[datetime, datetime] | None:
    m = re.fullmatch(r"(\d{4})-(\d{2})", month or "")
    if not m or not 1900 <= int(m.group(1)) <= 9998 or not 1 <= int(m.group(2)) <= 12:
        return None
    first = date(int(m.group(1)), int(m.group(2)), 1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return rs._utc(datetime.combine(first, time())), rs._utc(datetime.combine(nxt, time()))


def monthly_due(data):
    days=str(data.get("monthly_due_days") or "").strip()
    ref=" ".join(str(data.get("monthly_due_reference") or "").split())
    if not days and not ref:return None,""
    if not re.fullmatch(r"[0-9]{1,4}",days) or not 0<=int(days)<=3650 or not 1<=len(ref)<=500:
        raise ValueError("Bitte die Monatsrechnungs-Fälligkeit in Kalendertagen und den konkreten Beleg vollständig angeben.")
    return int(days),ref


def billing_proof(res,club):
    if club.billing not in BILLING or not club.active or club.pending:
        raise ResourceInputError("Dieses Vereinskonto ist nicht mehr berechtigt.")
    if club.billing in ("invoice","monthly") and "transfer" not in (res.pay_methods or "transfer").split(","):
        raise ResourceInputError("Für diese Rechnung ist Überweisung noch nicht konfiguriert.")
    if club.billing=="monthly" and (type(club.monthly_due_days) is not int or
            not 0<=club.monthly_due_days<=3650 or not (club.monthly_due_reference or "").strip()):
        raise ResourceInputError("Vor einer geprüften Sammelabrechnung muss die Fälligkeit des Vereinskontos ausdrücklich belegt werden.")
    return {"club_id":club.id,"billing":{"invoice":"invoice","monthly":"monthly"}.get(club.billing,""),
            "tariff_name":club.tariff_name,"cost_center":res.cost_center,
            "invoice_due_days":(res.pay_days or 14) if club.billing=="invoice" else None,
            "monthly_due_days":club.monthly_due_days if club.billing=="monthly" else None,
            "monthly_due_reference":club.monthly_due_reference if club.billing=="monthly" else ""}


def _digest(obj):
    return hashlib.sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def _charge(db,b):
    if b.payment_id:
        raise ValueError(f"{b.ref}: Es wurde bereits eine einzelne Zahlungsforderung angelegt.")
    if not 0<=b.deposit_cents<=b.total_cents:
        raise ValueError(f"{b.ref}: Kautionsanteil und Betrag stimmen nicht überein.")
    from . import resource_payment_terms
    if resource_payment_terms.has_terms(b):
        resource_payment_terms.record(db,b)
    separate=b.deposit_payment_id is not None
    if separate:
        p=b.deposit_payment
        if not p or p.kind!="resource_deposit" or p.subject_id!=b.id or p.amount_cents!=b.deposit_cents:
            raise ValueError(f"{b.ref}: Die separat angelegte Kaution ist nicht eindeutig zuordenbar.")
    elif b.deposit_cents and b.pricing_basis in ("rules","native_rules"):
        raise ValueError(f"{b.ref}: Die geprüfte Kautionsforderung fehlt; bitte nicht erneut abrechnen.")
    amount=b.total_cents-(b.deposit_cents if separate else 0)
    sourced=b.pricing_basis in ("rules","native_rules")
    if sourced:
        try:
            inputs=json.loads(b.rule_inputs_json);proof=inputs["club_billing"]
            if (inputs.get("club_billing_digest")!=_digest(proof) or proof["club_id"]!=b.club_id or proof["billing"]!="monthly"
                or type(proof["monthly_due_days"]) is not int or not 0<=proof["monthly_due_days"]<=3650
                or type(proof["monthly_due_reference"]) is not str or not proof["monthly_due_reference"].strip() or type(proof["cost_center"]) is not str):raise ValueError
        except (ValueError,TypeError,KeyError):
            raise ValueError(f"{b.ref}: Die ursprüngliche Abrechnungsgrundlage ist nicht vollständig.") from None
        center,due_days,reference=proof["cost_center"],proof["monthly_due_days"],proof["monthly_due_reference"]
    else:
        # Legacy clients retain their established 14-day invoice policy. Never
        # infer this value for a newly source-backed rule.
        center,due_days,reference=b.resource.cost_center,14,"Bisherige Sammelrechnungsregel"
    return {"booking":b,"cents":amount,"embedded_deposit":0 if separate else b.deposit_cents,
            "cost_center":center,"due_days":due_days,"due_reference":reference,"sourced":sourced}


def _candidates(db,club,month=None):
    query=select(ResourceBooking).where(ResourceBooking.club_id==club.id,
             ResourceBooking.billing=="monthly",ResourceBooking.status=="confirmed",
             ResourceBooking.billed_payment_id.is_(None),ResourceBooking.total_cents>0)
    if month is not None:
        span=month_range(month)
        if span is None:return []
        query=query.where(ResourceBooking.starts_at>=span[0],ResourceBooking.starts_at<span[1])
    return list(db.scalars(query.order_by(ResourceBooking.starts_at,ResourceBooking.id)))


def open_items(db,club,month):
    # Invalid records remain visible to the administrator as blocked groups.
    result=[]
    for b in _candidates(db,club,month):
        try:
            if _charge(db,b)["cents"]:result.append(b)
        except ValueError:result.append(b)
    return result


def months_with_items(db,club):
    result=set()
    for b in _candidates(db,club):
        try:
            if not _charge(db,b)["cents"]:continue
        except ValueError:pass
        result.add(rs.to_local(b.starts_at).strftime("%Y-%m"))
    return sorted(result)


def monthly_groups(db,club,month):
    groups={}
    errors=[]
    for b in _candidates(db,club,month):
        try:row=_charge(db,b)
        except ValueError as exc:
            errors.append(str(exc));continue
        if not row["cents"]:continue
        key=_digest((row["cost_center"],row["due_days"],row["due_reference"],row["sourced"]))
        group=groups.setdefault(key,{"key":key,"cost_center":row["cost_center"],"due_days":row["due_days"],
                  "due_reference":row["due_reference"],"sourced":row["sourced"],"rows":[],"amount":0})
        group["rows"].append(row);group["amount"]+=row["cents"]
    result=[]
    for group in groups.values():
        group["revision"]=_digest((club.id,club.name,club.email,month,group["key"],
             [(r["booking"].id,r["booking"].ref,r["booking"].total_cents,r["booking"].deposit_payment_id,
               r["cents"],r["embedded_deposit"]) for r in group["rows"]]))
        group["error"]="Der Betrag überschreitet die Zahlungsobergrenze; bitte fachlich aufteilen." if group["amount"]>pay.MAX_CENTS else ""
        result.append(group)
    return {"groups":result,"errors":errors}


def bill(db,club,month,user,*,group_key="",revision=""):
    """Serialise an exact invoice batch and charge no separate deposit twice."""
    cid,uid=club.id,user.id
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    from .db import User
    club=db.get(ResourceClub,cid);actor=db.get(User,uid)
    if not club or not actor or not actor.active or not actor.can("resources"):
        raise ValueError("Die Berechtigung für diese Sammelrechnung ist nicht mehr vorhanden.")
    state=monthly_groups(db,club,month)
    groups=state["groups"]
    if not groups:
        if state["errors"]:raise ValueError(" ".join(state["errors"]))
        return None
    if not group_key:
        if len(groups)!=1 or state["errors"]:raise ValueError("Bitte eine eindeutige Abrechnungsgruppe auswählen.")
        group=groups[0]
    else:
        group=next((g for g in groups if g["key"]==group_key),None)
        if not group:raise ValueError("Diese Abrechnungsgruppe ist nicht mehr offen.")
    if group["error"]:raise ValueError(group["error"])
    if (revision and revision!=group["revision"] or not revision and
        any(r["booking"].pricing_basis in ("rules","native_rules") for r in group["rows"])):
        raise ValueError("Der Abrechnungsstand hat sich geändert. Bitte erneut prüfen.")
    label=datetime.strptime(month,"%Y-%m").strftime("%m/%Y")
    rows=group["rows"]
    p=pay.create(db,kind="resource_club",subject_id=club.id,purpose=f"Sammelrechnung {label} {club.name}"[:255],
        lines=[{"label":f'{r["booking"].ref} {r["booking"].resource.name}, {rs.when_text(r["booking"])}',
                "qty":1,"unit_cents":r["cents"]} for r in rows],
        payer_name=club.name,payer_email=club.email,methods="transfer",cost_center=group["cost_center"],
        due_days=group["due_days"],deposit_cents=sum(r["embedded_deposit"] for r in rows))
    if group["sourced"]:
        due=rs.to_local(utcnow()).date()+timedelta(days=group["due_days"])
        p.due_at=datetime.combine(due,time(23,59,59),LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    for r in rows:
        b=r["booking"]
        b.billed_payment_id=p.id
        rs._note(b,f"Abgerechnet mit Sammelrechnung {p.ref} durch {actor.name}. Fälligkeit: {group['due_reference']}.")
    subject,body=mailtpl.render(db,"res_club_statement",{
        "name":club.contact_name or club.name,"verein":club.name,"monat":label,
        "positionen":"\n".join(f'– {r["booking"].ref} {r["booking"].resource.name}, {rs.when_text(r["booking"])}: {pay.money(r["cents"])}' for r in rows),
        "betrag":pay.money(p.amount_cents),"zahl_link":pay.link(p),
        "zahlbar_bis":rs.to_local(p.due_at).strftime("%d.%m.%Y") if p.due_at else ""})
    p._club_mail_queued=bool(notify.enqueue(db,club.email,subject,body,"res_club_statement"))
    return p


def _on_payment(db, p, event: str) -> None:
    if event == "paid":
        for b in db.scalars(select(ResourceBooking).where(ResourceBooking.billed_payment_id == p.id)):
            rs._note(b, f"Sammelrechnung {p.ref} bezahlt.")
            from . import resource_payment_terms
            if resource_payment_terms.has_terms(b):
                rs.sync_dms(db,b,existing_only=True)


pay.register("resource_club", event=_on_payment, can_manage=lambda db, user, p: user.can("resources"),
             link=lambda p: f"/resources/clubs/{p.subject_id}")

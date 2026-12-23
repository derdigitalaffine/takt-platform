"""One atomic native series of individually priced pending requests (not a group invoice)."""
import json,re,secrets
from datetime import date,timedelta
from . import resource_price_rules as prices,resource_periodic_agreements as digest_tools,resources as rs,res_clubs,resource_tariff_proof as proof
from .db import utcnow


def preview(db,res,actor,values,raw,*,request_at=None):
    first=date.fromisoformat(prices.when(values["am"]))
    if values.get("bis") not in ("",None,first.isoformat()) or values.get("folge_nutzung") or values.get("daily_usages"):
        raise ValueError("Eine Serie enthält einzelne Nutzungstage oder Zeitblöcke. Für mehrtägige Veranstaltungen eine eigene geprüfte Anfrage stellen.")
    count=raw.get("series_count","");step=raw.get("series_step","")
    if not re.fullmatch(r"[0-9]{1,2}",count) or not re.fullmatch(r"[1-4]",step) or not 2<=int(count)<=52:
        raise ValueError("Bitte 2 bis 52 Termine im Abstand von 1 bis 4 Wochen wählen.")
    count,step=int(count),int(step)
    if (count-1)*step*7>365:
        raise ValueError("Eine Serie darf sich über höchstens ein Jahr erstrecken.")
    club=prices.quotas.club_by_value(db,values.get("quota_club_id"))
    name=" ".join(raw.get("series_name","").split())
    if not club and not 1<=len(name)<=255:
        raise ValueError("Bitte einen Namen für die Anfragen angeben.")
    contact=res_clubs.contact(club) if club else {"name":name,"email":""}
    rows=[];quota_count={};request_at=request_at or utcnow();paper=None
    for i in range(count):
        try:day=first+timedelta(weeks=i*step)
        except OverflowError:raise ValueError("Die Serie überschreitet den darstellbaren Kalender.") from None
        day=day.isoformat()
        selection=values|{"am":day,"bis":"","folge_nutzung":""}
        try:
            q=prices.quote_native_request(db,res,selection,actor.id,request_at=request_at)
        except ValueError as exc:raise ValueError(f"Termin {i+1} ({day}): {exc}") from None
        if q.get("day_proof"):
            raise ValueError("Mehrere Tage je Termin benötigen gesonderte Mehrtagesentwürfe.")
        candidate_paper=proof.paper_from_form(raw,mandatory=q["tariff"].needs_proof)
        if q["tariff"].needs_proof and not candidate_paper:
            raise ValueError("Bitte den bereits vorliegenden Aktennachweis ausdrücklich für alle Termine bestätigen.")
        if i==0:paper=candidate_paper
        elif paper!=candidate_paper:raise ValueError("Unterschiedliche Tarifnachweise müssen einzeln erfasst werden.")
        if q.get("quota_proof"):
            gid=q["quota_proof"]["grant_id"]
            quota_count[gid]=quota_count.get(gid,0)+1
            if quota_count[gid]>q["quota_summary"]["available"]:
                raise ValueError(f"Termin {i+1}: Das belegte Jahresfreikontingent reicht für die Serie nicht aus.")
        if any(x["quote"]["end"]>q["start"] and x["quote"]["start"]<q["end"] for x in rows):
            raise ValueError("Die Zeiträume der Serie überschneiden sich.")
        rows.append({"selection":selection,"quote":q})
    state={"v":1,"resource_id":res.id,"actor_id":actor.id,"contact":contact,"club_id":club.id if club else None,
        "paper":paper,"items":[{"selection":x["selection"],"revision":x["quote"]["revision"]} for x in rows]}
    return {"rows":rows,"state":state,"revision":digest_tools.digest(state),"club":club,
             "known_total":sum(x["quote"]["total"] for x in rows),
             "deferred":any(x["quote"].get("deferred_extras") for x in rows),
             "periodic":any(x["quote"].get("periodic_proof") for x in rows)}


def save(db,res,actor,values,raw,revision):
    at=utcnow()
    checked=preview(db,res,actor,values,raw,request_at=at)
    if not secrets.compare_digest(checked["revision"],revision):
        raise ValueError("Der geprüfte Preisstand der Serie hat sich geändert. Bitte alle Termine erneut prüfen.")
    if checked["periodic"] and raw.get("series_accept_periodic")!="1":
        raise ValueError("Bitte die separate Vertragsgebühr für die Serie ausdrücklich zur Kenntnis nehmen.")
    if checked["deferred"] and raw.get("series_accept_deferred")!="1":
        raise ValueError("Bitte die späteren Istkosten ausdrücklich zur Kenntnis nehmen.")
    from sqlalchemy import select
    from .db import ResourceBooking
    for _ in range(5):
        series_id=secrets.token_hex(8)
        if not db.scalar(select(ResourceBooking.id).where(ResourceBooking.series_id==series_id).limit(1)):break
    else:raise ValueError("Die neue Serienkennung konnte nicht eindeutig erstellt werden.")
    bookings=[]
    for index,row in enumerate(checked["rows"],1):
        expected=row["quote"]
        q=prices.quote_native_request(db,res,row["selection"],actor.id,request_at=at)
        if q["revision"]!=expected["revision"]:
            raise ValueError("Der Preisstand eines Termins hat sich verändert. Keine Anfrage der Serie gespeichert.")
        contact=checked["state"]["contact"]|{"title":q["usage"],"persons":q["persons"]}
        b=rs.create(db,res,q,contact,{},internal=True,by=actor.name,pending_internal=True,
                    series_id=series_id,club=checked["club"])
        b.created_at=at;b.pricing_basis="native_rules"
        if checked["state"]["paper"]:proof.save_paper(b,actor,checked["state"]["paper"])
        prices.remember_booking_inputs(b,q)
        remember(b,actor,index,len(checked["rows"]),revision,q["revision"])
        for item in prices.native_request_checks(b,q):prices.remember_request_check(db,b,item,actor.id)
        bookings.append(b);db.flush()
    return bookings


def _identity(b,actor_id,index,count,series_revision,quote_revision):
    return {"v":1,"series_id":b.series_id,"booking_id":b.id,"resource_id":b.resource_id,
            "actor_id":actor_id,"index":index,"count":count,"series_revision":series_revision,"quote_revision":quote_revision,
            "mode":b.mode,"start":b.starts_at.isoformat(),"end":b.ends_at.isoformat(),
            "club_id":b.club_id,"name":b.name,"email":b.email,"tariff_id":b.tariff_id}


def remember(b,actor,index,count,series_revision,quote_revision):
    inputs=json.loads(b.rule_inputs_json or "{}")
    payload=_identity(b,actor.id,index,count,series_revision,quote_revision)
    inputs["series_proof"]=payload|{"digest":digest_tools.digest(payload)}
    b.rule_inputs_json=json.dumps(inputs,ensure_ascii=False,sort_keys=True)


def verified(b,actor_id=None,quote_revision=None):
    try:
        inputs=json.loads(b.rule_inputs_json or "{}")
        data=inputs.get("series_proof")
        if not b.series_id:return data is None
        if not b.internal or b.group_ref or not re.fullmatch(r"[a-f0-9]{16}",b.series_id) or not isinstance(data,dict):
            return False
        if (type(data["actor_id"]) is not int or not data["actor_id"]>0 or actor_id is not None and actor_id!=data["actor_id"]
            or type(data["index"]) is not int or type(data["count"]) is not int or not 1<=data["index"]<=data["count"]<=52
            or data["count"]<2 or not re.fullmatch(r"[a-f0-9]{64}",data["series_revision"])
            or not re.fullmatch(r"[a-f0-9]{64}",data["quote_revision"])
            or quote_revision is not None and quote_revision!=data["quote_revision"]):return False
        expected=_identity(b,data["actor_id"],data["index"],data["count"],data["series_revision"],data["quote_revision"])
        return data==expected|{"digest":digest_tools.digest(expected)}
    except (TypeError,ValueError,KeyError,AttributeError):return False

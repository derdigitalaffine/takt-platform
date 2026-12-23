"""Exact dated auxiliary charges; never assume a missing/excluded day or double a flat charge."""
import json,re
import pytest
from sqlalchemy import select
from app import resource_price_rules as rules,resource_rule_policies as policies,resources as rs,notify
from app.db import Resource,ResourceExtra,ResourceBooking,SessionLocal
from app.resource_price_rules import ResourcePriceRule
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session,_native_confirm_form
from test_resource_rule_public import setup_public,revisions
from test_resources import confirm_link


def configured(matrix):
    staff,url,data=session(matrix);setup_public(matrix);rid=matrix[0]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid)
        res.extras.extend([ResourceExtra(name="Fiktive einmalige Küche",price_cents=2550,per="once",max_qty=1),
          ResourceExtra(name="Fiktive Tagesreinigung",price_cents=800,per="day",max_qty=1),
          ResourceExtra(name="Fiktive Tagespersonen",price_cents=500,per="persons",per_n=25,max_qty=1)])
        db.flush();kids,cid,gid=[x.id for x in res.extras[-3:]]
    for use,rent,clean,people in (("Fiktiver Aufbau","35,17","8,00","4,00"),("Fiktive Veranstaltung","90,23","14,50","7,25"),("Fiktiver Abbau","24,11","6,25","")):
        payload=data|{"usage":use,"amount":rent,
            "rule_extra_id_1":str(kids),"rule_extra_mode_1":"required" if use=="Fiktive Veranstaltung" else "excluded",
            "rule_extra_amount_1":"25,50" if use=="Fiktive Veranstaltung" else "",
            "rule_extra_locator_1":f"§ 1 Küche · {use}",
            "rule_extra_id_2":str(cid),"rule_extra_mode_2":"required","rule_extra_amount_2":clean,
            "rule_extra_locator_2":f"§ 2 Reinigung · {use}",
            "rule_extra_id_3":str(gid),"rule_extra_mode_3":"required" if people else "excluded","rule_extra_amount_3":people,
            "rule_extra_locator_3":f"§ 3 Gruppe · {use}","rule_extra_daily_3":"1" if people else ""}
        assert staff.post(url,data=payload).status_code==303
    selection={"am":"2035-09-11","bis":"2035-09-13","usage":"Fiktiver Aufbau",
               "daily_usages":"Fiktive Veranstaltung\nFiktiver Abbau","room_key":"all","tariff_id":data["tariff_id"],"persons":"26"}
    return staff,selection,(kids,cid,gid)


def amounts(q,prefix):
    return [x["cents"] for x in q["lines"] if x["label"].startswith(prefix)]


def test_profile_charges_kitchen_once_and_different_dated_rates(matrix):
    staff,selection,ids=configured(matrix)
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0]);q=rules.quote_rule_booking(db,res,selection)
        assert [x["rent_cents"] for x in q["day_proof"]]==[3517,9023,2411]
        assert amounts(q,"Fiktive einmalige Küche")==[2550]
        assert amounts(q,"Fiktive Tagesreinigung")==[800,1450,625]
        assert amounts(q,"Fiktive Tagespersonen")==[800,1450]
        assert len([x for x in q["extras"] if x["id"] in ids])==3
        assert all(len(x["daily_schedule"])==3 for x in q["extra_rule_evidence"])


@pytest.mark.parametrize("bad",["missing","twice_once","mixed_choice","stock","actual"])
def test_ambiguous_dated_extra_fails_closed(matrix,bad):
    staff,selection,ids=configured(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        row=db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==res.id,ResourcePriceRule.usage=="Fiktiver Aufbau"))
        p=policies.load(row.policy_json);r=p["extra_rules"][0]
        if bad=="missing":p["extra_rules"].pop(0)
        elif bad=="twice_once":r.update(mode="required",unit_cents=2000)
        elif bad=="mixed_choice":p["extra_rules"][1]["mode"]="optional"
        elif bad=="stock":res.extras[-2].stock=2
        else:r.update(mode="required",unit_cents=None,actual={"method":"invoice","rate_cents":None,"unit":""})
        row.policy_json=json.dumps(policies.canonical(p));db.flush()
        with pytest.raises(ValueError):rules.quote_rule_booking(db,res,selection)


def test_dated_extra_public_and_native_evidence(matrix,monkeypatch):
    staff,selection,ids=configured(matrix);rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    c=client();home=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(home.text),"action":"preview"}
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and "§ 1 Küche · Fiktive Veranstaltung" in checked.text
    submit=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":"dated-extra@example.org"}
    assert c.post(f"/r/{slug}/book",data=submit).status_code==303
    assert c.get(confirm_link(submit["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid));bid=b.id
        assert rules.public_rule_evidence_current(db,b) and not b.payment_id
        assert "§ 1 Küche · Fiktive Veranstaltung" in rs._values(db,b)["positionen"]
        evidence=json.loads(b.extra_rule_evidence_json)
        assert evidence[0]["daily_schedule"][0]["mode"]=="excluded"
        evidence[0]["daily_schedule"][0]["mode"]="required";original=b.extra_rule_evidence_json;b.extra_rule_evidence_json=json.dumps(evidence);db.flush()
        assert not rules.public_rule_evidence_current(db,b)
        b.extra_rule_evidence_json=original
        rule=db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==rid,ResourcePriceRule.usage=="Fiktive Veranstaltung"))
        existing=rule.policy_json;p=policies.load(existing);p["extra_rules"][1]["source_locator"]="Fiktive neue Fundstelle, identischer Betrag"
        rule.policy_json=json.dumps(policies.canonical(p));db.flush()
        assert not rules.public_rule_evidence_current(db,b)
        rule.policy_json=existing;b.resource.terms_text=""
    path=f"/resources/{rid}/buchungsanfrage-mit-preis";native=selection|{"am":"2035-09-18","bis":"2035-09-20"}
    _,form=_native_confirm_form(staff,path,native)
    response=staff.post(path,data=form);assert response.status_code==303
    detail=response.headers["location"];page=staff.get(detail+"/uebernehmen")
    assert page.status_code==200
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(detail+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":rev,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid,ResourceBooking.id!=bid))
        assert b.status=="requested" and rules.native_rule_evidence_current(db,b)
        assert len([x for x in rs.lines_of(b) if x["label"].startswith("Fiktive einmalige Küche")])==1


def test_optional_dated_addon_is_not_presumed(matrix):
    staff,selection,ids=configured(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        for row in db.scalars(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==res.id,ResourcePriceRule.usage.in_(["Fiktiver Aufbau","Fiktive Veranstaltung","Fiktiver Abbau"]))):
            p=policies.load(row.policy_json)
            next(x for x in p["extra_rules"] if x["extra_id"]==ids[1])["mode"]="optional"
            row.policy_json=json.dumps(policies.canonical(p))
        db.flush()
        assert amounts(rules.quote_rule_booking(db,res,selection),"Fiktive Tagesreinigung")==[]
        q=rules.quote_rule_booking(db,res,selection|{f"extra_{ids[1]}":"1"})
        assert amounts(q,"Fiktive Tagesreinigung")==[800,1450,625]

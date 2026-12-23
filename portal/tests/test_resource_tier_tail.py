"""Explicit continuation of a finite person tier, with any unpriced gap preserved."""
import json
import pytest
from sqlalchemy import select
from app import resources,resource_price_rules as rules,resource_rule_policies as policy,notify
from app.db import Resource,ResourceExtra,ResourceBooking,SessionLocal
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session,_native_confirm_form
from test_resource_rule_public import setup_public,revisions
from test_resources import confirm_link


def configure(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    with SessionLocal.begin() as db:
        r=db.get(Resource,matrix[0])
        # Synthetic values, with a deliberate hole at the next quantity.
        x=ResourceExtra(name="Fiktive Versorgung",price_cents=0,mandatory=False,per="tier",max_qty=1,
                       tiers_json=json.dumps([{"upto":20,"cents":1234},{"upto":40,"cents":2345},{"upto":59,"cents":3456}]))
        r.extras.append(x);db.flush();eid=x.id
    payload=data|{"usage":"Fiktive Staffel","amount":"112,00",
         "rule_extra_id_1":str(eid),"rule_extra_mode_1":"required","rule_extra_locator_1":"§ 4 fortlaufende Staffel",
         "rule_extra_tail_from_1":"61","rule_extra_tail_until_1":"80","rule_extra_tail_amount_1":"45,67",
         "rule_extra_tail_size_1":"20","rule_extra_tail_increment_1":"11,23"}
    assert staff.post(url,data=payload).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"61"}
    return staff,url,payload,selection,eid


def test_finite_and_progressive_boundaries_match_native_without_extrapolating_the_gap(matrix):
    staff,url,payload,selection,eid=configure(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.max_days=3
        for persons,expected in [(1,1234),(20,1234),(21,2345),(40,2345),(41,3456),(59,3456),(61,4567),(80,4567),(81,5690),(100,5690),(101,6813),(200,11305)]:
            q=rules.quote_rule_booking(db,res,selection|{"persons":str(persons)})
            native=rules.quote_native_request(db,res,selection|{"persons":str(persons)},1)
            assert q["lines"]==native["lines"]
            charged=[ln["cents"] for ln in q["lines"] if ln["label"].startswith("Fiktive Versorgung")]
            assert charged==[expected],(persons,charged,expected)
        with pytest.raises(ValueError,match="keine eindeutige Staffel"):
            rules.quote_rule_booking(db,res,selection|{"persons":"60"})
        q=rules.quote_rule_booking(db,res,selection|{"persons":"81","bis":"2035-09-12","folge_nutzung":selection["usage"]})
        assert [ln["cents"] for ln in q["lines"] if ln["label"].startswith("Fiktive Versorgung")]==[5690]
        rule=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.resource_id==res.id,rules.ResourcePriceRule.usage==payload["usage"]))
        values=policy.form_values(rule.policy_json)
        for key in ("from","until","amount","size","increment"):assert values[f"rule_extra_tail_{key}_1"]==payload[f"rule_extra_tail_{key}_1"]
    assert staff.post(url,data=payload|{"usage":"Fiktive Staffel je Tag","rule_extra_daily_1":"1"}).status_code==303
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0]);q=rules.quote_rule_booking(db,res,selection|{"usage":"Fiktive Staffel je Tag","persons":"81","bis":"2035-09-12","folge_nutzung":"Fiktive Staffel je Tag"})
        assert [ln["cents"] for ln in q["lines"] if ln["label"].startswith("Fiktive Versorgung")]==[11380]


@pytest.mark.parametrize("changes",[{"rule_extra_tail_from_1":"59"},{"rule_extra_tail_until_1":"60"},{"rule_extra_tail_size_1":"0"},
    {"rule_extra_tail_increment_1":"0,00"},{"rule_extra_tail_from_1":""},{"rule_extra_amount_1":"2,00"},{"rule_extra_mode_1":"excluded"}])
def test_invalid_tail_is_not_saved(matrix,changes):
    staff,url,payload,_,eid=configure(matrix)
    assert staff.post(url,data=payload|{"usage":"Unzulässig"}|changes).status_code!=303
    with SessionLocal() as db:assert db.scalar(select(rules.ResourcePriceRule.id).where(rules.ResourcePriceRule.usage=="Unzulässig")) is None


def test_existing_catchall_or_changed_finite_band_prevents_automatic_tail(matrix):
    staff,url,payload,selection,eid=configure(matrix)
    with SessionLocal.begin() as db:
        ex=db.get(ResourceExtra,eid)
        rows=json.loads(ex.tiers_json);ex.tiers_json=json.dumps(rows+[{"upto":0,"cents":1000}])
        res=db.get(Resource,matrix[0])
        with pytest.raises(ValueError,match="Auffangpreis"):rules.quote_rule_booking(db,res,selection)
    assert staff.post(url,data=payload|{"usage":"Unzulässige Überschneidung"}).status_code!=303


def test_public_application_rechecks_tail_and_preserves_source(matrix,monkeypatch):
    staff,url,payload,selection,eid=configure(matrix)
    rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    c=client();page=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","persons":"81"}
    no=c.post(f"/r/{slug}/book",data=raw|{"persons":"60"})
    assert 'name="revision"' not in no.text
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and "56,90" in checked.text and "§ 4 fortlaufende Staffel" in checked.text
    form=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":"tail@example.org"}
    assert c.post(f"/r/{slug}/book",data=form|{"persons":"60"}).status_code==422
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
        e=json.loads(b.extra_rule_evidence_json)
        assert e[0]["tier_tail"]["increment_cents"]==1123
        row=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.resource_id==rid,rules.ResourcePriceRule.usage==payload["usage"]))
        p=policy.load(row.policy_json);p["extra_rules"][0]["tier_tail"]["increment_cents"]=1124
        row.policy_json=json.dumps(policy.canonical(p));db.flush()
        assert not rules.public_rule_evidence_current(db,b)

import json
import pytest
from sqlalchemy import select

from app import resource_price_rules as rules, resource_rule_policies as policies, resources
from app.db import Resource, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourcePriceRule, ResourceBundlePriceRule
from test_resource_price_rules import matrix, session, _native_request_setup, _native_confirm_form
from conftest import csrf_of


@pytest.mark.parametrize("method,amount,size,persons,expected,qty",[
    ("event_fixed","250,50","","17",25050,1),
    ("event_person","3,25","","17",5525,17),
    ("event_group","8,10","6","17",2430,3)])
@pytest.mark.parametrize("bundle",[False,True])
def test_event_once_prices_share_native_and_public_plan(matrix,method,amount,size,persons,expected,qty,bundle):
    _native_request_setup(matrix)
    staff,url,data=session(matrix)
    rid,slug,_,rooms,tariffs,*_=matrix
    payload=data|{"state":method,"usage":"Fest","amount":amount,"event_group_size":size}
    model=ResourcePriceRule
    if bundle:
        model=ResourceBundlePriceRule
        url=f"/resources/{rid}/raumbuendelpreise"
        payload.pop("room_key");payload["rooms"]=list(map(str,rooms))
        payload["csrf"]=csrf_of(staff.get(url).text)
    assert staff.post(url,data=payload).status_code==303
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.mode="request";res.price_rule_mode="rules";res.online_price_review=True;res.max_advance_days=5000
        row=db.scalars(select(model).where(model.resource_id==rid,model.usage=="Fest")).one()
        assert (row.state,row.amount_cents)==("manual",None)
        values={"room_key":row.room_key,"tariff_id":str(tariffs[0]),"usage":"Fest","am":"2035-09-10",
                "bis":"2035-09-11","folge_nutzung":"Fest","persons":persons}
        q=rules.quote_rule_booking(db,res,values)
        native=rules.quote_native_request(db,res,values,1)
        assert q["lines"]==native["lines"] and q["day_proof"]==native["day_proof"]
        assert q["rent_cents"]==expected
        rents=[x for x in q["lines"] if x["kind"]=="rent"]
        assert [(x["qty"],x["cents"]) for x in rents]==[(qty,expected),(1,0)]
        assert "enthalten" in rents[1]["label"] and q["day_proof"][1]["event_included"]
        single=values|{"bis":values["am"],"folge_nutzung":""}
        assert rules.quote_native_request(db,res,single,1)["rent_cents"]==expected
        assert rules.quote_rule_booking(db,res,single)["rent_cents"]==expected
        if method!="event_fixed":
            with pytest.raises(ValueError,match="Personenzahl"):
                rules.quote_rule_booking(db,res,values|{"persons":"0"})
        with pytest.raises(ValueError):
            rules.quote_rule_booking(db,res,values|{"folge_nutzung":"Kurs"})
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid)) is None


@pytest.mark.parametrize("state,amount,size",[("event_group","5","0"),("event_group","5","100001"),
   ("event_fixed","0",""),("event_person","-5",""),("event_fixed","4","5")])
def test_invalid_event_rules(state,amount,size):
    with pytest.raises(ValueError):
        policies.event_from_form({"state":state,"amount":amount,"event_group_size":size})


def test_event_quantity_and_revision_rechecked_on_native_approval(matrix,monkeypatch):
    staff,path,selection=_native_request_setup(matrix)
    staff,price_url,data=session(matrix)
    assert staff.post(price_url,data=data|{"state":"event_person","usage":"Eintritt","amount":"2,50"}).status_code==303
    selection=selection|{"usage":"Eintritt","persons":"15","room_key":"all","tariff_id":data["tariff_id"]}
    _,form=_native_confirm_form(staff,path,selection)
    response=staff.post(path,data=form)
    assert response.status_code==303
    detail=response.headers["location"]
    bid=int(detail.rsplit("/",1)[1])
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert sum(x["cents"] for x in resources.lines_of(b) if x["kind"]=="rent")==3750
        assert rules.native_rule_evidence_current(db,b)
        b.persons=16
    monkeypatch.setattr(resources,"_finalize",lambda *a:pytest.fail("Stale person count must not settle"))
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(staff.get(detail).text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        assert db.get(ResourceBooking,bid).status=="requested"


def choice_payload(data):
    return data|{"state":"event_choice","usage":"Wahlveranstaltung","amount":"45,00","choice_person_amount":"1,00",
                 "choice_person_min":"45"}


def test_explicit_choice_has_its_own_limits_and_revision(matrix):
    _native_request_setup(matrix)
    staff,url,data=session(matrix)
    assert staff.post(url,data=choice_payload(data)).status_code==303
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.mode="request";res.max_advance_days=5000
        values={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Wahlveranstaltung","am":"2035-09-10","persons":"44"}
        with pytest.raises(ValueError,match="ausdrücklich"):
            rules.quote_rule_booking(db,res,values)
        flat=rules.quote_rule_booking(db,res,values|{"price_choice":"flat"})
        assert flat["rent_cents"]==4500
        with pytest.raises(ValueError,match="Personengrenze"):
            rules.quote_rule_booking(db,res,values|{"price_choice":"person"})
        options=[rules.quote_rule_booking(db,res,values|{"persons":"45","price_choice":choice}) for choice in ("flat","person")]
        assert all(q["rent_cents"]==4500 for q in options)
        assert options[0]["revision"]!=options[1]["revision"]
        assert options[0]["event_component"]["price_choice"]=="flat"
        assert options[1]["event_component"]["price_choice"]=="person"


def test_public_choice_snapshot_cannot_be_substituted_at_same_total(matrix,monkeypatch):
    from app import notify
    from conftest import client,settings
    from test_resource_rule_public import revisions,setup_public
    from test_resources import confirm_link
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    staff,url,data=session(matrix)
    setup_public(matrix)
    assert staff.post(url,data=choice_payload(data)).status_code==303
    rid,slug=matrix[:2]
    with client() as c:
        page=c.get(f"/r/{slug}")
        form={"csrf":csrf_of(page.text),"room_key":"all","tariff_id":data["tariff_id"],"usage":"Wahlveranstaltung",
              "am":"2035-09-10","persons":"45","price_choice":"flat","action":"preview"}
        checked=c.post(f"/r/{slug}/book",data=form)
        assert checked.status_code==200
        submit=form|revisions(checked.text)|{"name":"Synthetische Anfrage","title":"Fest","email":"wahlpreis@example.org",
                                             "action":"book","accept_price":"1","terms":"1"}
        assert c.post(f"/r/{slug}/book",data=submit|{"price_choice":"person"}).status_code==409
        assert c.post(f"/r/{slug}/book",data=submit).status_code==303
        assert c.get(confirm_link(submit["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
        bid=b.id
        assert json.loads(b.rule_inputs_json)=={"price_choice":"flat"}
        assert rules.public_rule_evidence_current(db,b)
        b.rule_inputs_json=json.dumps({"price_choice":"person"})
    monkeypatch.setattr(resources,"_finalize",lambda *a:pytest.fail("Same sum is not the same choice"))
    assert staff.post(f"/resources/bookings/{bid}/decide",
                      data={"csrf":csrf_of(staff.get(f"/resources/bookings/{bid}").text),"accept":"1"}).status_code==303
    with SessionLocal() as db: assert db.get(ResourceBooking,bid).status=="requested"

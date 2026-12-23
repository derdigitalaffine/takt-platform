import json
import re
import pytest
from app import resource_price_rules as rules, resource_rule_policies as policies, resources
from app.db import Resource, ResourceBooking, SessionLocal, User
from sqlalchemy import select
from conftest import csrf_of
from test_resource_price_rules import matrix, session, _native_request_setup
from test_resource_deposit_policy import deposit_fields


def setup_order(matrix):
    staff,path,selection=_native_request_setup(matrix)
    staff,url,data=session(matrix)
    payload=data|{"usage":"Kaution auf Anordnung","amount":"101,01"}|deposit_fields()|{"deposit_authority_1":"Ortsbürgermeister"}
    assert staff.post(url,data=payload).status_code==303
    selection|={"usage":"Kaution auf Anordnung","room_key":"all","tariff_id":data["tariff_id"],"am":"2035-12-20"}
    return staff,path,selection


def decision(order="ordered"):
    return {"deposit_order":order,"deposit_authority":"Ortsbürgermeister","deposit_reference":"Fiktive Anordnung 1","deposit_reason":"Fiktive konkrete Einzelfallprüfung"}


@pytest.mark.parametrize("order,amount",[("ordered",3300),("not_ordered",0)])
def test_native_conditional_deposit_explicit_and_saved(matrix,monkeypatch,order,amount):
    staff,path,selection=setup_order(matrix)
    first=staff.get(path,params=selection)
    assert first.status_code==200 and "Kaution auf Anordnung dokumentieren" in first.text and 'name="revision"' not in first.text
    raw=decision(order)
    bad=staff.post(path+"/pruefen",data=selection|raw|{"csrf":csrf_of(first.text),"deposit_authority":"Falsche Stelle"})
    assert bad.status_code==422 and "Entscheidungsstelle" in bad.text
    checked=staff.post(path+"/pruefen",data=selection|raw|{"csrf":csrf_of(first.text)})
    assert checked.status_code==200 and "Fiktive Anordnung 1" in checked.text
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    form=selection|raw|{"csrf":csrf_of(checked.text),"revision":revision,"name":"Fiktiver Nutzer"}
    assert staff.post(path,data=form|{"deposit_reason":"Andere Begründung"}).status_code==409
    assert staff.post(path,data=form).status_code==303
    with SessionLocal() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])).one()
        bid=b.id
        assert b.status=="requested" and b.deposit_cents==amount and not b.payment_id
        assert rules.native_rule_evidence_current(db,b)
        assert json.loads(b.deposit_evidence_json)["decision"]["state"]==order
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    detail=staff.get(f"/resources/bookings/{bid}")
    assert "Fiktive Anordnung 1" in detail.text
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1"}).status_code==303
    assert calls==[bid]


def test_public_must_not_supply_a_deposit_decision_and_later_unconditional_date_works(matrix):
    staff,path,selection=setup_order(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        res.mode="request";res.max_advance_days=5000
        with pytest.raises(policies.DepositDecisionRequired):
            rules.quote_rule_booking(db,res,selection)
        with pytest.raises(ValueError):
            rules.quote_rule_booking(db,res,selection|decision())
        q=rules.quote_rule_booking(db,res,selection|{"am":"2036-01-02"})
        assert q["deposit"]==5051


def test_order_requires_a_concrete_amount_and_authority():
    with pytest.raises(ValueError):
        policies.deposit_from_form(deposit_fields()|{"deposit_kind_1":"free","deposit_value_1":"","deposit_authority_1":"A"},"2030-01-01","2040-01-01")
    rows=policies.deposit_from_form(deposit_fields()|{"deposit_authority_2":"A"},"2030-01-01","2040-01-01")
    assert policies.deposit_on_day(rows,"2036-01-02",10101,decision=policies.deposit_decision_from_form(decision()|{"deposit_authority":"A"},1),actor_id=1)["amount_cents"]==5051


def test_individual_rent_and_ordered_deposit_are_two_independent_decisions(matrix):
    from test_resource_individual_decision import decision as rent_decision
    staff,path,selection=_native_request_setup(matrix)
    staff,url,data=session(matrix)
    payload=data|{"usage":"Individuelle Miete","state":"individual","amount":"","individual_authority":"Zuständiger Ausschuss",
                  "individual_terms":"Fiktive Einzelfallentscheidung"}|deposit_fields()|{"deposit_authority_1":"Ortsbürgermeister"}
    assert staff.post(url,data=payload).status_code==303
    selection|={"usage":"Individuelle Miete","room_key":"all","tariff_id":data["tariff_id"],"am":"2035-12-20"}
    first=staff.get(path,params=selection)
    assert "Belegte Einzelfallentscheidung dokumentieren" in first.text
    second=staff.post(path+"/pruefen",data=selection|rent_decision()|{"csrf":csrf_of(first.text)})
    assert second.status_code==200 and "Kaution auf Anordnung dokumentieren" in second.text and 'name="revision"' not in second.text
    final=staff.post(path+"/pruefen",data=selection|rent_decision()|decision()|{"csrf":csrf_of(second.text)})
    assert final.status_code==200 and "Fiktive Anordnung 1" in final.text and "Beschluss ABC/1" in final.text
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',final.text)[1]
    result=staff.post(path,data=selection|rent_decision()|decision()|{"csrf":csrf_of(final.text),"revision":revision,"name":"Fiktiver Nutzer"})
    assert result.status_code==303
    with SessionLocal() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])).one()
        assert b.deposit_cents==3300 and rules.native_rule_evidence_current(db,b)
        assert json.loads(b.individual_evidence_json)["decision"]["reference"]=="Beschluss ABC/1"
        assert json.loads(b.deposit_evidence_json)["decision"]["reference"]=="Fiktive Anordnung 1"


@pytest.mark.parametrize("order, amount",[("ordered",3300),("not_ordered",0)])
def test_public_deposit_only_offer_uses_same_booking_and_exact_acceptance(matrix,monkeypatch,order,amount):
    from app import notify
    from conftest import client,settings
    from test_resources import mails
    staff,path,selection=setup_order(matrix)
    rid,slug=matrix[:2]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.mode="request";res.price_rule_mode="rules";res.online_price_review=True;res.max_advance_days=5000
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    with client() as c:
        home=c.get(f"/r/{slug}")
        endpoint=f"/r/{slug}/einzelfallanfrage"
        assert endpoint in home.text
        page=c.get(endpoint)
        data=selection|{"name":"Fiktive Person","title":"Test","email":f"deposit-offer-{order}@example.org","request_offer":"1","csrf":csrf_of(page.text)}
        submitted=c.post(endpoint,data=data)
        assert submitted.status_code==303,submitted.text[-3000:]
        verify=re.search(r"/r/i/[^\s]+/confirm/[^\s]+",mails(data["email"],"res_individual_verify")[0].body)[0]
        confirmed=c.get(verify)
        assert confirmed.status_code==303
        status_url=confirmed.headers["location"]
        with SessionLocal() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            bid=b.id
            assert b.status=="price_inquiry" and b.total_cents==b.deposit_cents==0 and not b.payment_id
        staff_url=f"/resources/bookings/{bid}/einzelfallangebot"
        staff_page=staff.get(staff_url)
        assert "Kautionsanordnung" in staff_page.text and 'name="decision_amount"' not in staff_page.text
        raw=decision(order)
        checked=staff.post(staff_url+"/pruefen",data=raw|{"csrf":csrf_of(staff_page.text)})
        assert checked.status_code==200 and "Fiktive Anordnung 1" in checked.text
        revision=re.search(r'name="offer_revision" value="([a-f0-9]{64})"',checked.text)[1]
        offer=raw|{"csrf":csrf_of(checked.text),"offer_revision":revision,"confirm_offer":"1"}
        assert staff.post(staff_url+"/senden",data=offer|{"deposit_reason":"Andere Begründung"}).status_code==409
        assert staff.post(staff_url+"/senden",data=offer).status_code==303
        offered=c.get(status_url)
        assert ("33,00" in offered.text if amount else "keine Kaution angeordnet" in offered.text)
        assert raw["deposit_reference"] not in offered.text and raw["deposit_reason"] not in offered.text
        rev=re.search(r'name="offer_revision" value="([a-f0-9]{64})"',offered.text)[1]
        assert c.post(status_url+"/annehmen",data={"csrf":csrf_of(offered.text),"offer_revision":rev,"accept_price":"1"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="requested" and b.total_cents>=amount and b.deposit_cents==amount and not b.payment_id
            assert rules.public_rule_evidence_current(db,b)
            saved=b.deposit_evidence_json
            evidence=json.loads(saved)
            assert evidence["decision"]["reference"]==raw["deposit_reference"]
            evidence["decision"]["reference"]="Manipulierter Beleg"
            b.deposit_evidence_json=json.dumps(evidence)
            assert not rules.public_rule_evidence_current(db,b)
            b.deposit_evidence_json=saved
            assert len(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).all())==1
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    detail=staff.get(f"/resources/bookings/{bid}")
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1"}).status_code==303
    assert calls==[bid]


def test_public_offer_combines_individual_rent_and_percentage_deposit(matrix):
    from app import resource_individual_requests as ind
    from test_resource_individual_decision import decision as rent_decision
    staff,path,selection=_native_request_setup(matrix)
    staff,url,data=session(matrix)
    payload=data|{"usage":"Individuelle Miete","state":"individual","amount":"","individual_authority":"Zuständiger Ausschuss",
                  "individual_terms":"Fiktive Einzelfallentscheidung"}|deposit_fields()|{"deposit_authority_2":"Ortsbürgermeister"}
    assert staff.post(url,data=payload).status_code==303
    selection|={"usage":"Individuelle Miete","room_key":"all","tariff_id":data["tariff_id"],"am":"2036-01-02"}
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.mode="request";res.price_rule_mode="rules";res.online_price_review=True;res.max_advance_days=5000
        b=ind.create_inquiry(db,res,selection,{"name":"Fiktiv","email":"both@example.org","title":"Test","persons":1},{})
        assert ind.verify_email(b,b.confirm_code)
        rent=policies.decision_from_form(rent_decision(),1)
        deposit=policies.deposit_decision_from_form(decision(),1)
        with pytest.raises(policies.DepositDecisionRequired):
            ind.prepare_offer(db,b,rent,1)
        with pytest.raises(rules.IndividualDecisionRequired):
            ind.prepare_offer(db,b,None,1,deposit_decision=deposit)
        draft,q=ind.prepare_offer(db,b,rent,1,deposit_decision=deposit)
        assert q["deposit"]==3875 and q["rent_cents"]==7750 and b.total_cents==0
        offer,_=ind.record_offer(db,b,rent,1,ind.draft_revision(draft),deposit_decision=deposit)
        ind.accept_offer(db,b,offer["digest"])
        assert b.deposit_cents==3875 and rules.public_rule_evidence_current(db,b)


def test_public_deposit_offer_preserves_explicit_event_price_variant(matrix):
    from app import resource_individual_requests as ind
    from test_resource_event_pricing import choice_payload
    staff,path,selection=_native_request_setup(matrix)
    staff,url,data=session(matrix)
    assert staff.post(url,data=choice_payload(data)|deposit_fields()|{"deposit_authority_1":"Ortsbürgermeister"}).status_code==303
    selection|={"usage":"Wahlveranstaltung","room_key":"all","tariff_id":data["tariff_id"],"am":"2035-09-10","persons":"45","price_choice":"flat"}
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.mode="request";res.price_rule_mode="rules";res.online_price_review=True;res.max_advance_days=5000
        b=ind.create_inquiry(db,res,selection,{"name":"Fiktiv","title":"Test","email":"choice-deposit@example.org","persons":45},{})
        assert ind.verify_email(b,b.confirm_code)
        deposit=policies.deposit_decision_from_form(decision(),1)
        draft,q=ind.prepare_offer(db,b,None,1,deposit_decision=deposit)
        assert q["event_component"]["price_choice"]=="flat"
        assert q["rent_cents"]==4500
        offer,_=ind.record_offer(db,b,None,1,ind.draft_revision(draft),deposit_decision=deposit)
        ind.accept_offer(db,b,offer["digest"])
        assert rules.public_rule_evidence_current(db,b)
        assert json.loads(b.rule_inputs_json)["price_choice"]=="flat"

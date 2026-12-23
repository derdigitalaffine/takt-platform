"""Duration tariffs share the same exact rule-backed booking path."""
import json,re
import pytest
from app import resource_price_rules as rules, resource_rule_policies as policies, resources
from app.db import Resource,ResourceBooking,SessionLocal
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session,_native_request_setup
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link
from sqlalchemy import select


def configure(matrix,public=True):
    staff,url,data=session(matrix)
    if public:setup_public(matrix)
    else:_native_request_setup(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.units="day,hour,block";res.slot_minutes=15;res.min_minutes=15
        res.blocks_json=json.dumps([{"id":"a","start":"09:00","end":"11:00","name":"Vormittag"},{"id":"b","start":"11:00","end":"13:00","name":"Mittag"},
                                    {"id":"c","start":"15:00","end":"17:00","name":"Nachmittag"}])
    hour=data|{"state":"duration","amount":"","usage":"Stundennutzung","duration_mode":"hour",
         "duration_upto_1":"360","duration_method_1":"hour_started","duration_amount_1":"20,00","duration_locator_1":"§ 5 bis sechs Stunden",
         "duration_method_2":"flat","duration_amount_2":"150,00","duration_locator_2":"§ 5 über sechs Stunden"}
    block=data|{"state":"duration","amount":"","usage":"Blocknutzung","duration_mode":"block",
         "duration_method_1":"block_count","duration_amount_1":"30,00","duration_locator_1":"§ 6 Zeitblöcke"}
    assert staff.post(url,data=hour).status_code==303
    assert staff.post(url,data=block).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Stundennutzung","am":"2035-09-11","persons":"2",
               "mode":"hour","time_from":"09:00","time_to":"15:00"}
    return staff,url,selection,hour,block


def test_duration_threshold_and_block_selection_are_exact(matrix):
    staff,url,selection,hour,block=configure(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        assert rules.quote_rule_booking(db,res,selection)["rent_cents"]==12000
        assert rules.quote_rule_booking(db,res,selection|{"time_to":"15:15"})["rent_cents"]==15000
        q=rules.quote_rule_booking(db,res,selection|{"time_to":"14:15"})
        assert q["duration_component"]["qty"]==6 and q["rent_cents"]==12000
        assert q["start"]!=q["end"] and q["mode"]=="hour"
        with pytest.raises(ValueError):
            rules.quote_rule_booking(db,res,selection|{"mode":"day","time_from":"","time_to":""})
        vals=selection|{"usage":"Blocknutzung","mode":"block","time_from":"","time_to":"","block_ids":'["a","b"]'}
        q=rules.quote_rule_booking(db,res,vals)
        assert q["rent_cents"]==6000 and q["duration_component"]["blocks"]==2
        with pytest.raises(ValueError):
            rules.quote_rule_booking(db,res,vals|{"block_ids":'["b","c"]'})
        with pytest.raises(ValueError):
            rules.quote_rule_booking(db,res,vals|{"block_ids":'["a","b","b"]'})
    manual=hour|{"usage":"Grenzfall","duration_upto_1":"359","duration_upto_2":"360",
                 "duration_method_2":"manual","duration_amount_2":"","duration_locator_2":"Grenze offen",
                 "duration_method_3":"flat","duration_amount_3":"150,00","duration_locator_3":"Über sechs Stunden"}
    assert staff.post(url,data=manual).status_code==303
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        with pytest.raises(ValueError,match="Dauer"):
            rules.quote_rule_booking(db,res,selection|{"usage":"Grenzfall"})
        assert rules.quote_rule_booking(db,res,selection|{"usage":"Grenzfall","time_to":"15:15"})["rent_cents"]==15000


def test_exact_minute_price_and_block_rules():
    rows=[{"upto_minutes":None,"method":"hour_exact","cents":99,"source_locator":"§ 1"}]
    p=policies.canonical_duration({"v":1,"kind":"duration","mode":"hour","rows":rows})
    assert policies.duration_component(p,30)["amount_cents"]==50
    assert policies.duration_component(p,15)["amount_cents"]==25
    with pytest.raises(ValueError):
        policies.canonical_duration({"v":1,"kind":"duration","mode":"hour","rows":[rows[0]|{"method":"block_count"}]})


def test_public_hour_preview_save_and_shifted_same_price_rejected(matrix,cleanup_actual_payments,monkeypatch):
    from app import notify
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    staff,url,selection,hour,block=configure(matrix)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    rid,slug=matrix[:2]
    endpoint=f"/r/{slug}/book"
    selection|={"time_to":"09:30"}
    with client() as c:
        home=c.get(f"/r/{slug}")
        assert "Stunden" in home.text and 'name="time_from"' in home.text
        check=c.post(endpoint,data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        assert check.status_code==200 and "20,00" in check.text
        data=selection|revisions(check.text)|{"csrf":csrf_of(check.text),"action":"book","accept_price":"1","terms":"1",
            "name":"Fiktiv","title":"Test","email":"duration-test@example.org"}
        assert c.post(endpoint,data=data|{"time_from":"09:15","time_to":"09:45"}).status_code==409
        assert c.post(endpoint,data=data).status_code==303
        assert c.get(confirm_link(data["email"])).status_code==303
        with SessionLocal() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            bid=b.id
            assert b.mode=="hour" and b.status=="requested" and rules.public_rule_evidence_current(db,b)
            assert json.loads(b.rule_inputs_json)["duration_selection"]["time_from"]=="09:00"
        page=staff.get(f"/resources/bookings/{bid}")
        calls=[]
        monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
        assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
        assert calls==[bid]


def test_native_block_request_revalidates_saved_exact_span(matrix):
    staff,url,selection,hour,block=configure(matrix,public=False)
    path=f"/resources/{matrix[0]}/buchungsanfrage-mit-preis"
    selection|={"mode":"block","usage":"Blocknutzung","time_from":"","time_to":"","block_ids":'["a","b"]'}
    page=staff.get(path,params=selection)
    assert page.status_code==200 and "60,00" in page.text
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    result=staff.post(path,data=selection|{"csrf":csrf_of(page.text),"revision":revision,"name":"Fiktiv"})
    assert result.status_code==303
    with SessionLocal.begin() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])).one()
        assert b.mode=="block" and b.status=="requested" and rules.native_rule_evidence_current(db,b)
        data=json.loads(b.rule_inputs_json);data["duration_selection"]["block_ids"]='["a"]'
        b.rule_inputs_json=json.dumps(data)
        assert not rules.native_rule_evidence_current(db,b)


def test_duration_deposit_and_ambiguous_time_are_checked(matrix):
    from datetime import date,timedelta
    staff,url,selection,hour,block=configure(matrix)
    payload=hour|{"usage":"Stunden mit Kaution","deposit_from_1":"2030-01-01","deposit_until_1":"2040-01-01",
          "deposit_kind_1":"percent","deposit_value_1":"50","deposit_locator_1":"§ 7 Kaution"}
    assert staff.post(url,data=payload).status_code==303
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        q=rules.quote_rule_booking(db,res,selection|{"usage":"Stunden mit Kaution","time_to":"10:15"})
        assert q["rent_cents"]==4000 and q["deposit"]==2000
        mar=date(2035,3,31)-timedelta(days=(date(2035,3,31).weekday()+1)%7)
        octo=date(2035,10,31)-timedelta(days=(date(2035,10,31).weekday()+1)%7)
        with pytest.raises(ValueError,match="Zeitumstellung"):
            rules.quote_rule_booking(db,res,selection|{"am":mar.isoformat(),"time_from":"01:30","time_to":"03:30"})
        with pytest.raises(ValueError,match="Zeitumstellung"):
            rules.quote_rule_booking(db,res,selection|{"am":octo.isoformat(),"time_from":"02:15","time_to":"03:15"})


def test_duration_public_offer_on_ordered_deposit_preserves_exact_time(matrix):
    from app import resource_individual_requests as ind
    from test_resource_deposit_order import decision
    staff,url,selection,hour,block=configure(matrix)
    payload=hour|{"usage":"Stunden mit Anordnung","deposit_from_1":"2030-01-01","deposit_until_1":"2040-01-01",
          "deposit_kind_1":"fixed","deposit_value_1":"50,00","deposit_locator_1":"§ 7 Kaution","deposit_authority_1":"Ortsbürgermeister"}
    assert staff.post(url,data=payload).status_code==303
    vals=selection|{"usage":"Stunden mit Anordnung","time_to":"09:30"}
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        with pytest.raises(policies.DepositDecisionRequired):
            rules.quote_rule_booking(db,res,vals)
        b=ind.create_inquiry(db,res,vals,{"name":"Fiktiv","email":"hour-offer@example.org","title":"Test","persons":2},{})
        assert b.mode=="hour" and b.total_cents==0 and not b.payment_id
        assert ind.verify_email(b,b.confirm_code)
        depo=policies.deposit_decision_from_form(decision(),1)
        draft,q=ind.prepare_offer(db,b,None,1,deposit_decision=depo)
        assert q["rent_cents"]==2000 and q["deposit"]==5000
        offer,_=ind.record_offer(db,b,None,1,ind.draft_revision(draft),deposit_decision=depo)
        ind.accept_offer(db,b,offer["digest"])
        assert b.mode=="hour" and b.status=="requested" and rules.public_rule_evidence_current(db,b)


def test_hour_only_resource_has_no_day_fallback(matrix):
    staff,url,selection,hour,block=configure(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.units="hour"
        q=rules.quote_rule_booking(db,res,selection)
        assert q["mode"]=="hour" and q["rent_cents"]==12000
        with pytest.raises(ValueError):
            rules.quote_rule_booking(db,res,selection|{"mode":"day","time_from":"","time_to":""})
    with client() as c:
        home=c.get(f"/r/{matrix[1]}")
        assert home.status_code==200 and "Stunden" in home.text and 'name="time_from"' in home.text
        check=c.post(f"/r/{matrix[1]}/book",data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        assert check.status_code==200 and "120,00" in check.text

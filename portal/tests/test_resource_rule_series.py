"""Series store separate, exact native requests in one writer transaction."""
import re
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import select
from app import resources as rs,resource_price_rules as rules,resource_rule_series as series
from app.db import Resource,ResourceBooking,SessionLocal
from app.resource_price_rules import ResourcePriceRule
from conftest import csrf_of,login
from test_resource_price_rules import matrix,session,_native_request_setup,_native_confirm_form,ADMIN
from test_resource_season_intervals import fields


def seasonal(matrix):
    staff,path,_=_native_request_setup(matrix);staff,url,data=session(matrix)
    assert staff.post(url,data=data|fields()|{"usage":"Serien-Saison"}).status_code==303
    selection={"am":"2035-10-30","tariff_id":data["tariff_id"],"room_key":"all","usage":"Serien-Saison","persons":"2"}
    return staff,path,selection


def form_for(staff,path,selection,**extra):
    page=staff.get(path,params=selection)
    assert page.status_code==200 and "Weitere Termine als Serie prüfen" in page.text
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","series_count":"2","series_step":"1","series_name":"Fiktive Serie"}|extra
    checked=staff.post(path+"/serie",data=raw)
    assert checked.status_code==200,checked.text[-3500:]
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    return raw|{"csrf":csrf_of(checked.text),"action":"save","revision":rev,"confirm_series":"1"},checked


def test_series_cross_season_exact_atomic_no_payment(matrix,monkeypatch):
    staff,path,selection=seasonal(matrix)
    for f in ("_mail","_staff_mail","_finalize","new_payment","sync_dms"):
        monkeypatch.setattr(rs,f,lambda *a,**kw: (_ for _ in ()).throw(AssertionError("No settlement")))
    form,checked=form_for(staff,path,selection)
    assert "Anlage S Zeile 1" in checked.text and "Anlage S Zeile 2" in checked.text
    assert staff.post(path+"/serie",data=form|{"revision":"0"*64}).status_code==409
    assert staff.post(path+"/serie",data=form).status_code==303
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0]).order_by(ResourceBooking.starts_at)))
        assert len(rows)==2 and len({r.series_id for r in rows})==1 and len(rows[0].series_id)==16
        assert [r.status for r in rows]==["requested","requested"] and all(r.pricing_basis=="native_rules" and not r.payment_id for r in rows)
        assert [sum(x["cents"] for x in rs.lines_of(r) if x["kind"]=="rent") for r in rows]==[12005,9007]
        assert all(rules.native_rule_evidence_current(db,r) for r in rows)
    assert staff.post(path+"/serie",data=form).status_code==409


def test_series_changed_rule_or_second_conflict_never_partial(matrix):
    staff,path,selection=seasonal(matrix);form,checked=form_for(staff,path,selection)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        q=rules.quote_native_request(db,res,selection|{"am":"2035-11-06"},1)
        b=ResourceBooking(resource_id=res.id,ref="RB-FIKTIV-SERIES-CONFLICT",token="series-conflict",status="confirmed",name="Fiktiv",
            mode="day",starts_at=q["start"],ends_at=q["end"],unit_ids="")
        db.add(b)
    assert staff.post(path+"/serie",data=form).status_code==409
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])))
        assert len(rows)==1 and not rows[0].series_id


def test_concurrent_series_one_winner_and_stale_config(matrix):
    staff,path,selection=seasonal(matrix);other=login(*ADMIN)
    data,_=form_for(staff,path,selection);data2,_=form_for(other,path,selection)
    with ThreadPoolExecutor(2) as pool:
        a=pool.submit(staff.post,path+"/serie",data=data);b=pool.submit(other.post,path+"/serie",data=data2)
        result=sorted([a.result().status_code,b.result().status_code])
    assert result==[303,409]
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])))
        assert len(rows)==2 and len({r.series_id for r in rows})==1


def test_series_atomic_rollback_if_second_request_fails(matrix,monkeypatch):
    staff,path,selection=seasonal(matrix);form,_=form_for(staff,path,selection)
    original=rs.create;calls=[]
    def fail(*args,**kw):
        calls.append(1)
        if len(calls)==2:raise ValueError("Fiktiver Ausfall")
        return original(*args,**kw)
    monkeypatch.setattr(rs,"create",fail)
    assert staff.post(path+"/serie",data=form).status_code==409
    with SessionLocal() as db:
        assert len(calls)==2 and not list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])))


def test_series_seal_and_individual_approval(matrix,monkeypatch):
    import json
    staff,path,selection=seasonal(matrix);form,_=form_for(staff,path,selection)
    assert staff.post(path+"/serie",data=form).status_code==303
    with SessionLocal.begin() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0]).order_by(ResourceBooking.id)))
        first,second=rows
        first_id,second_id=first.id,second.id
        payload=json.loads(second.rule_inputs_json);payload["series_proof"]["index"]=8
        second.rule_inputs_json=json.dumps(payload)
        assert rules.native_rule_evidence_current(db,first) and not rules.native_rule_evidence_current(db,second)
    finalized=[]
    monkeypatch.setattr(rs,"_finalize",lambda db,b:finalized.append(b.id))
    for bid in (first_id,second_id):
        detail=f"/resources/bookings/{bid}";page=staff.get(detail)
        assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        assert db.get(ResourceBooking,first_id).status=="confirmed"
        assert db.get(ResourceBooking,second_id).status=="requested" and finalized==[first_id]


def test_series_stale_season_rule_fails_before_any_reservation(matrix):
    staff,path,selection=seasonal(matrix);form,_=form_for(staff,path,selection)
    with SessionLocal.begin() as db:
        from app import resource_rule_policies as policies
        import json
        row=db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==matrix[0],ResourcePriceRule.usage=="Serien-Saison"))
        policy=policies.load(row.policy_json)
        policy["rows"][0]["amount_cents"]+=1
        row.policy_json=json.dumps(policies.canonical(policy))
    assert staff.post(path+"/serie",data=form).status_code==409
    with SessionLocal() as db:assert not list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])))


from test_resource_annual_quota import quota_setup,grant
from test_resource_deferred_actual import cleanup_actual_payments


def test_series_quota_reserves_only_verified_remaining_allowances(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup;rid=matrix[0]
    grant(staff,rid,ids[0],used=0)
    selection=selection|{"quota_club_id":str(ids[0])}
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    page=staff.get(path,params=selection)
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","series_count":"3","series_step":"1","series_name":""}
    checked=staff.post(path+"/serie",data=raw)
    assert checked.status_code==422 and "freikontingent reicht" in checked.text, re.findall(r"role=\"alert\">(.*?)<",checked.text)
    form,_=form_for(staff,path,selection,series_name="")
    assert staff.post(path+"/serie",data=form).status_code==303
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)))
        assert len(rows)==2 and all(x.annual_quota_id and x.club_id==ids[0] and not x.payment_id for x in rows)
        assert all(rules.native_rule_evidence_current(db,x) for x in rows)


from test_resource_periodic_agreements import periodic_setup
from test_resource_periodic_booking import contract


def test_contract_series_has_separate_fee_each_request_only(matrix,contract):
    staff,selection,cid,aid=contract;rid=matrix[0];path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection=selection|{"quota_club_id":str(cid)}
    form,checked=form_for(staff,path,selection,series_name="")
    assert "Vertragsgebühr separat" in checked.text
    assert staff.post(path+"/serie",data=form).status_code==409
    assert staff.post(path+"/serie",data=form|{"series_accept_periodic":"1"}).status_code==303
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)))
        assert len(rows)==2 and all(b.periodic_agreement_id==aid and not b.payment_id for b in rows)
        assert all(sum(x["cents"] for x in rs.lines_of(b) if x["kind"]=="rent")==0 and rules.native_rule_evidence_current(db,b) for b in rows)


def test_series_paper_proof_must_be_confirmed_and_receipt_bound(matrix):
    from app import resource_tariff_proof as proof
    staff,path,selection=seasonal(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.tariffs[0].needs_proof=True
    page=staff.get(path,params=selection)
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","series_count":"2","series_step":"1","series_name":"Fiktiv"}
    assert staff.post(path+"/serie",data=raw).status_code==422
    form,_=form_for(staff,path,selection,proof_mode="paper",proof_reference="Fiktive Akte",proof_description="Nachweis für alle Fiktivtermine",proof_paper_confirm="1")
    assert staff.post(path+"/serie",data=form).status_code==303
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])))
        assert len(rows)==2 and all(proof.required(r) and proof.current_receipt(r) and rules.native_rule_evidence_current(db,r) for r in rows)
        assert len({proof.current_receipt(r)["digest"] for r in rows})==2


import pytest
@pytest.mark.parametrize("mode",["hour","block"])
def test_series_exact_duration_scope(matrix,mode):
    from test_resource_duration_rules import configure
    staff,url,selection,hour,block=configure(matrix,public=False)
    path=f"/resources/{matrix[0]}/buchungsanfrage-mit-preis"
    if mode=="block":
        selection=selection|{"mode":"block","usage":"Blocknutzung","time_from":"","time_to":"","block_ids":'["a","b"]'}
    form,_=form_for(staff,path,selection)
    assert staff.post(path+"/serie",data=form).status_code==303
    with SessionLocal() as db:
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])))
        assert len(rows)==2 and all(r.mode==mode and r.series_id and rules.native_rule_evidence_current(db,r) for r in rows)
        assert all(not r.payment_id for r in rows)

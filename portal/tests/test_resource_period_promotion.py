import json
import re
import pytest
from app import resource_period_promotion as promotion, resource_price_rules as rules, resources
from app.db import ResourceBooking, SessionLocal, User
from conftest import csrf_of
from test_resource_native_multiday import _saved_period
from test_resource_price_rules import matrix


def setup(matrix):
    staff,detail,bid=_saved_period(matrix)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        b.resource.max_advance_days=5000
    return staff,detail,bid


def test_explicit_multiday_promotion_then_separate_approval(matrix,monkeypatch):
    staff,detail,bid=setup(matrix)
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert not resources.conflicts(db,b.resource,resources.unit_ids(b),b.starts_at,b.ends_at)
        assert not resources.decide(db,b,db.get(User,1),True)
    page=staff.get(detail+"/uebernehmen")
    assert page.status_code==200 and "376,95" in page.text and "Anlage A, Zeile 3" in page.text
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    form={"csrf":csrf_of(page.text),"revision":revision,"confirm_promotion":"1"}
    assert staff.post(detail+"/uebernehmen",data=form|{"confirm_promotion":""}).status_code==422
    assert staff.post(detail+"/uebernehmen",data=form|{"revision":"a"*64}).status_code==303
    with SessionLocal() as db:
        assert db.get(ResourceBooking,bid).status==resources.PRICE_DRAFT
    assert staff.post(detail+"/uebernehmen",data=form).status_code==303 and not calls
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="requested" and not b.payment_id and b.total_cents==37695
        assert resources.conflicts(db,b.resource,resources.unit_ids(b),b.starts_at,b.ends_at)
        assert rules.native_rule_evidence_current(db,b)
        saved=b.period_promotion_json
        record=json.loads(saved);record["actor_id"]=99;b.period_promotion_json=json.dumps(record)
        assert not rules.native_rule_evidence_current(db,b)
        b.period_promotion_json=saved
    assert staff.post(detail+"/uebernehmen",data=form).status_code==303 and not calls
    page=staff.get(detail)
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    assert calls==[bid]


def test_multiday_promotion_rechecks_conflict_and_source(matrix):
    staff,detail,bid=setup(matrix)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        state,revision,q=promotion.preview(db,b)
        other=resources.create(db,b.resource,q,{"name":"Fiktiv","title":"Konflikt","persons":1},{},internal=True)
        assert other.status=="confirmed"
        with pytest.raises(ValueError):
            promotion.promote(db,b,db.get(User,1),revision)
        assert b.status==resources.PRICE_DRAFT and not b.payment_id


def test_multiday_draft_outside_horizon_and_direct_status_change_fail(matrix):
    staff,detail,bid=setup(matrix)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        b.resource.max_advance_days=365
        with pytest.raises(ValueError,match="Buchungsvorlauf"):
            promotion.preview(db,b)
        b.status="requested"
        assert not rules.native_rule_evidence_current(db,b)


def test_period_source_change_after_preview_blocks_promotion(matrix):
    from app.db import LawText
    staff,detail,bid=setup(matrix)
    page=staff.get(detail+"/uebernehmen")
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    with SessionLocal.begin() as db:
        db.get(LawText,matrix[2]).body_md+="\nGeänderte Testgrundlage"
    assert staff.post(detail+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":rev,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status==resources.PRICE_DRAFT and not b.payment_id and b.period_promotion_json=="{}"

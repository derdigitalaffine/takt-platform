"""Reviewed period settlements never charge a booking or duplicate an invoice."""
from datetime import datetime
import re
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select,delete

from app import resource_periodic_assessments as assess,resource_periodic_agreements as agreements,dms,notify
from app.db import Resource,ResourceBooking,ResourceClub,Payment,DmsArea,DmsRecord,SessionLocal
from conftest import csrf_of,login,settings
from test_resource_price_rules import matrix,ADMIN
from test_resource_periodic_agreements import periodic_setup,form


@pytest.fixture
def setup(matrix,periodic_setup,monkeypatch):
    staff,url,policy,key,cid=periodic_setup;rid=matrix[0]
    endpoint,payload=form(staff,rid,key,cid);assert staff.post(endpoint,data=payload).status_code==303
    monkeypatch.setattr(assess,"utcnow",lambda:datetime(2035,2,2,12))
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    with SessionLocal.begin() as db:
        a=db.scalar(select(agreements.ResourcePeriodicAgreement));aid=a.id
        res=db.get(Resource,rid);res.pay_methods="transfer"
        area=DmsArea(name="Fiktiver Periodenbereich");db.add(area);db.flush();res.dms_area_id=area.id
        area_id=area.id
    settings(module_dms="1")
    path=f"/resources/nutzungsvertraege/{aid}/abrechnung"
    yield staff,path,aid,area_id
    with SessionLocal.begin() as db:
        rows=list(db.scalars(select(assess.ResourcePeriodicAssessment).where(assess.ResourcePeriodicAssessment.agreement_id==aid)))
        for row in rows:
            pid=row.payment_id;did=row.dms_record_id
            db.delete(row);db.flush()
            if pid:db.delete(db.get(Payment,pid))
            if did:
                import shutil
                shutil.rmtree(dms.files_dir(did),ignore_errors=True)
                db.delete(db.get(DmsRecord,did))
        db.get(Resource,rid).dms_area_id=None
        db.flush()
        db.delete(db.get(DmsArea,area_id))


def preview(staff,path,**extra):
    page=staff.get(path)
    assert page.status_code==200
    data={"csrf":csrf_of(page.text),"action":"preview","period_start":"2035-01-01","credit_days":"2035-01-03\n2035-01-04",
          "reference":"Fiktive Prüfung Januar","reason":"Alle tatsächlichen Dienste überprüft","complete":"1"}|extra
    r=staff.post(path,data=data)
    assert r.status_code==200,r.text[-3000:]
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',r.text)[1]
    return data|{"csrf":csrf_of(r.text),"action":"settle","revision":revision,"confirm_assessment":"1"}


def test_period_payment_due_pdf_and_optional_dms(matrix,setup):
    staff,path,aid,area_id=setup
    data=preview(staff,path,archive="1")
    assert staff.post(path,data=data|{"revision":"0"*64}).status_code==409
    final=staff.post(path,data=data);assert final.status_code==303,final.text[-3000:]
    assert staff.post(path,data=data).status_code==409
    link=final.headers["location"]
    assert staff.get(link).status_code==200
    pdf=staff.get(link+"/pdf");assert pdf.status_code==200,pdf.text[:500]
    with SessionLocal() as db:
        row=db.scalar(select(assess.ResourcePeriodicAssessment))
        state=assess.assessment_of(row)
        p=assess.payment_for(db,row)
        assert p.kind=="resource_periodic" and p.amount_cents==23025 and state["due_date"]=="2035-02-11"
        assert sha256(pdf.content).hexdigest()==row.pdf_sha256
        record=db.get(DmsRecord,row.dms_record_id)
        assert record.area_id==area_id and len(record.files)==1
        assert record.files[0].sha256==row.pdf_sha256
        assert db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id==matrix[0])) is None


def test_parallel_finalization_single_payment_and_period_credit_bounds(setup):
    staff,path,aid,area_id=setup
    c2=login(*ADMIN)
    forms=[preview(c,path) for c in (staff,c2)]
    with ThreadPoolExecutor(2) as pool:
        out=list(pool.map(lambda p:p[0].post(path,data=p[1]).status_code,zip((staff,c2),forms)))
    assert sorted(out)==[303,409],out
    with SessionLocal() as db:
        rows=list(db.scalars(select(assess.ResourcePeriodicAssessment)))
        assert len(rows)==1 and rows[0].payment_id


def test_period_not_yet_complete_and_invalid_credit_days(setup):
    staff,path,aid,area_id=setup
    page=staff.get(path);base={"csrf":csrf_of(page.text),"action":"preview","reference":"Fiktiv","reason":"Fiktiv","complete":"1"}
    assert staff.post(path,data=base|{"period_start":"2035-02-01","credit_days":""}).status_code==422
    assert staff.post(path,data=base|{"period_start":"2035-01-01","credit_days":"2035-02-01"}).status_code==422
    assert staff.post(path,data=base|{"period_start":"2035-01-01","credit_days":"2035-01-01\n2035-01-01"}).status_code==422


def test_dms_failure_rolls_back_payment_assessment_and_pdf(setup,monkeypatch):
    staff,path,aid,area_id=setup
    data=preview(staff,path,archive="1")
    original=dms._store;stored=[]
    def broken(*args,**kwargs):
        original(*args,**kwargs)
        stored.extend(kwargs["written_paths"])
        raise OSError("Fiktiver Schreibfehler")
    monkeypatch.setattr(dms,"_store",broken)
    assert staff.post(path,data=data).status_code==409
    assert stored and all(not p.exists() for p in stored)
    with SessionLocal() as db:
        assert db.scalar(select(assess.ResourcePeriodicAssessment.id)) is None
        assert db.scalar(select(Payment.id).where(Payment.kind=="resource_periodic")) is None
        assert db.scalar(select(DmsRecord.id).where(DmsRecord.area_id==area_id)) is None


def test_exact_zero_period_does_not_create_payment(matrix,periodic_setup,monkeypatch):
    import json
    from app import resource_price_rules as rules,resource_rule_policies as policies
    key=periodic_setup[3]
    with SessionLocal.begin() as db:
        row=db.get(rules.ResourcePriceRule,int(key.split(":")[1]))
        p=policies.load(row.policy_json);p["amount_cents"]=2050
        row.policy_json=json.dumps(policies.canonical(p))
    g=setup.__wrapped__(matrix,periodic_setup,monkeypatch)
    staff,path,aid,area_id=next(g)
    try:
        data=preview(staff,path,zero_confirm="1")
        final=staff.post(path,data=data)
        assert final.status_code==303
        with SessionLocal() as db:
            row=db.scalar(select(assess.ResourcePeriodicAssessment))
            assert assess.assessment_of(row)["amount_cents"]==0 and assess.payment_for(db,row) is None
            assert db.scalar(select(Payment.id).where(Payment.kind=="resource_periodic")) is None
    finally:
        try:next(g)
        except StopIteration:pass


def test_period_payment_visible_only_to_own_authenticated_club(setup):
    from test_resource_annual_quota import club_client
    staff,path,aid,area_id=setup
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    data=preview(staff,path)
    assert staff.post(path,data=data).status_code==303
    with SessionLocal.begin() as db:
        row=db.scalar(select(assess.ResourcePeriodicAssessment));token=assess.payment_for(db,row).token
        second=ResourceClub(name="Anderer fiktiver Verein",email="periodic-other@example.org")
        db.add(second);db.flush();second_id=second.id
    try:
        own=club_client("periodic-test@example.org")
        assert f"/pay/{token}" in own.get("/r/mein").text
        other=club_client("periodic-other@example.org")
        assert f"/pay/{token}" not in other.get("/r/mein").text
        assert own.post("/r/logout",data={"csrf":csrf_of(own.get("/r/mein").text)}).status_code==303
        assert own.get("/r/mein").status_code==303
    finally:
        with SessionLocal.begin() as db:db.delete(db.get(ResourceClub,second_id))


def test_separate_annual_report_deadline_and_actual_report_with_lateness_decision(matrix,periodic_setup,monkeypatch):
    from app import resource_price_rules as rules,resource_rule_policies as policies
    staff,url,policy,key,cid=periodic_setup
    annual=policy|{"usage":"Fiktive Jahresmeldung","periodic_unit":"year","periodic_amount":"410,00",
        "periodic_credit":"90,25","periodic_due_basis":"","periodic_due_days":"","periodic_due_locator":"",
        "periodic_report_days":"31","periodic_report_locator":"§ 9 Meldefrist"}
    assert staff.post(url,data=annual).status_code==303
    with SessionLocal() as db:
        rule=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.resource_id==matrix[0],rules.ResourcePriceRule.usage==annual["usage"]))
        assert rule is not None and policies.load(rule.policy_json)["report_days"]==31
        key=f"rule:{rule.id}"
    editor=staff.get(url,params={"regel":key.split(":")[1]})
    assert 'name="periodic_report_days"' in editor.text and 'value="31"' in editor.text
    fixture=setup.__wrapped__(matrix,(staff,url,annual,key,cid),monkeypatch)
    staff,path,aid,area=next(fixture)
    monkeypatch.setattr(assess,"utcnow",lambda:datetime(2036,2,5,12))
    try:
        page=staff.get(path);assert "Gesonderte Meldefrist" in page.text
        base={"csrf":csrf_of(page.text),"action":"preview","period_start":"2035-01-01",
              "credit_days":"2035-03-04\n2035-11-20","reference":"Fiktive Abrechnung","reason":"Teilnahmen vollständig belegt",
              "complete":"1","due_date":"2036-03-01","due_reason":"Fiktiver Fälligkeitsbescheid",
              "report_confirm":"1","report_reference":"Fiktiver Jahresbericht"}
        assert staff.post(path,data=base).status_code==422
        assert staff.post(path,data=base|{"report_received":"2035-12-31"}).status_code==422
        assert staff.post(path,data=base|{"report_received":"2036-02-06"}).status_code==422
        assert staff.post(path,data=base|{"report_received":"2036-02-01"}).status_code==422
        timely=staff.post(path,data=base|{"report_received":"2036-01-31"})
        assert timely.status_code==200 and "fristgerecht" in timely.text and "2036-03-01" in timely.text
        rev=re.search(r'name="revision" value="([a-f0-9]{64})"',timely.text)[1]
        late=base|{"report_received":"2036-02-01","report_late_reason":"Fiktive Entscheidung: kein belegter Abzugsverlust"}
        assert staff.post(path,data=late|{"action":"settle","confirm_assessment":"1","revision":rev}).status_code==409
        checked=staff.post(path,data=late);assert checked.status_code==200 and "verspätet" in checked.text
        with SessionLocal() as db:
            assert db.scalar(select(assess.ResourcePeriodicAssessment.id)) is None
        rev2=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
        done=staff.post(path,data=late|{"action":"settle","confirm_assessment":"1","revision":rev2})
        assert done.status_code==303
        detail=staff.get(done.headers["location"]);assert "Geprüfte Folgen" in detail.text and "2036-01-31" in detail.text
        pdf=staff.get(done.headers["location"]+"/pdf")
        with SessionLocal() as db:
            row=db.scalar(select(assess.ResourcePeriodicAssessment));state=assess.assessment_of(row);payment=assess.payment_for(db,row)
            assert state["amount_cents"]==22950 and state["report"]["late"] and state["report"]["deadline"]=="2036-01-31"
            assert state["report"]["received"]=="2036-02-01" and state["due_date"]=="2036-03-01"
            assert payment.amount_cents==22950 and sha256(pdf.content).hexdigest()==row.pdf_sha256
    finally:
        try:next(fixture)
        except StopIteration:pass


def test_report_policy_optional_and_requires_source_and_credit():
    from app import resource_rule_policies as policies
    base={"v":1,"kind":"periodic","unit":"year","amount_cents":10100,"source_locator":"§ 1",
          "credit_cents":1000,"credit_locator":"§ 2","due_basis":"","due_days":None,"due_locator":""}
    assert policies.canonical_periodic(base)==base
    for update in ({"report_days":31},{"report_days":0,"report_locator":"§ 3"},{"report_days":31,"report_locator":""},
                   {"report_days":31,"report_locator":"§ 3","credit_cents":None,"credit_locator":""}):
        with pytest.raises(ValueError):policies.canonical_periodic(base|update)
    assert policies.canonical_periodic(base|{"report_days":31,"report_locator":"§ 3"})["report_days"]==31

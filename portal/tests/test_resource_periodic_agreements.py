"""Calendar-period agreements are not transactions or zero-price bookings."""
from datetime import date
from concurrent.futures import ThreadPoolExecutor
import json,re
import pytest
from sqlalchemy import select,delete

from app import resource_periodic_agreements as agreements,resource_price_rules as rules,resource_rule_policies as policies
from app.db import Resource,ResourceClub,ResourceBooking,LawText,SessionLocal,Payment
from conftest import client,csrf_of,login
from test_resource_price_rules import matrix,session,ADMIN
from test_resource_rule_public import setup_public


@pytest.fixture
def periodic_setup(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    rid=matrix[0]
    with SessionLocal.begin() as db:
        club=ResourceClub(name="Fiktiver Vertragsverein",email="periodic-test@example.org")
        db.add(club);db.flush();cid=club.id
    policy=data|{"state":"periodic","amount":"","usage":"Monatliche Nutzung","periodic_unit":"month",
                 "periodic_amount":"250,75","periodic_locator":"§ 5 Monatsgebühr","periodic_credit":"10,25",
                 "periodic_credit_locator":"§ 5 nachgewiesene Dienste","periodic_due_basis":"end",
                 "periodic_due_days":"10","periodic_due_locator":"§ 6 Fälligkeit"}
    assert staff.post(url,data=policy).status_code==303
    with SessionLocal() as db:
        row=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.resource_id==rid,
                                                       rules.ResourcePriceRule.usage=="Monatliche Nutzung"))
        key=f"rule:{row.id}"
    yield staff,url,policy,key,cid
    with SessionLocal.begin() as db:
        db.execute(delete(agreements.ResourcePeriodicAgreement).where(agreements.ResourcePeriodicAgreement.resource_id==rid))
        db.execute(delete(ResourceClub).where(ResourceClub.id==cid))


def form(staff,rid,key,cid,**values):
    url=f"/resources/{rid}/nutzungsvertraege"
    page=staff.get(url)
    assert page.status_code==200 and "Fiktiver Vertragsverein" in page.text
    return url,{"csrf":csrf_of(page.text),"rule_key":key,"club_id":str(cid),"starts_on":"2035-01-01",
                "ends_before":"2036-01-01","reference":"Fiktiver Vertragsnachweis","confirmed":"1"}|values


def test_periodic_editor_preserves_policy_and_contract_is_not_booking(matrix,periodic_setup):
    staff,url,policy,key,cid=periodic_setup;rid=matrix[0]
    page=staff.get(url,params={"regel":key.split(":")[1]})
    assert page.status_code==200 and 'name="periodic_amount"' in page.text and "250,75" in page.text
    data={"am":"2035-01-01","room_key":"all","tariff_id":policy["tariff_id"],"usage":policy["usage"],"persons":"1"}
    with SessionLocal() as db:
        res=db.get(Resource,rid)
        with pytest.raises(ValueError):rules.quote_rule_booking(db,res,data)
        before=list(db.scalars(select(Payment.id)))
    endpoint,payload=form(staff,rid,key,cid)
    assert staff.post(endpoint,data=payload).status_code==303
    page=staff.get(endpoint)
    assert "Fiktiver Vertragsnachweis" in page.text and "250,75" in page.text
    with SessionLocal() as db:
        a=db.scalar(select(agreements.ResourcePeriodicAgreement).where(agreements.ResourcePeriodicAgreement.resource_id==rid))
        state=agreements.current_snapshot(db,a)
        assert state["period_count"]==12 and state["room_key"]=="all" and state["club_id"]==cid
        assert list(db.scalars(select(Payment.id)))==before
        assert db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id==rid)) is None
        fee=agreements.period_fee(state["policy"],date(2035,2,1),[date(2035,2,2),date(2035,2,7)])
        assert fee["amount_cents"]==23025 and fee["ends_before"]=="2035-03-01"


def test_invalid_partial_contract_and_overlap_and_scope(matrix,periodic_setup):
    staff,url,policy,key,cid=periodic_setup;rid=matrix[0]
    endpoint,payload=form(staff,rid,key,cid,starts_on="2035-01-02")
    assert staff.post(endpoint,data=payload).status_code==303
    assert "vollständigen" in staff.get(endpoint).text
    endpoint,payload=form(staff,rid,key,cid)
    assert staff.post(endpoint,data=payload).status_code==303
    assert staff.post(endpoint,data=payload|{"starts_on":"2035-11-01","ends_before":"2036-02-01"}).status_code==303
    assert "überlappender" in staff.get(endpoint).text
    with SessionLocal.begin() as db:
        other_resource=db.scalar(select(Resource).where(Resource.slug=="test-andere-matrix"))
        a=db.scalar(select(agreements.ResourcePeriodicAgreement))
        assert a.resource_id==rid
        with pytest.raises(ValueError):
            agreements.create(db,other_resource,db.get(ResourceClub,cid),key,date(2038,1,1),date(2039,1,1),"Fiktiv",1)
        assert len(list(db.scalars(select(agreements.ResourcePeriodicAgreement))))==1
    assert client().get(endpoint).status_code in (303,401,403)


def test_periodic_source_change_and_grant_tamper_are_detected(matrix,periodic_setup):
    staff,url,policy,key,cid=periodic_setup;rid=matrix[0]
    endpoint,payload=form(staff,rid,key,cid);assert staff.post(endpoint,data=payload).status_code==303
    with SessionLocal.begin() as db:
        a=db.scalar(select(agreements.ResourcePeriodicAgreement))
        assert agreements.current_snapshot(db,a)
        original=a.snapshot_json
        obj=json.loads(original);obj["usage"]="Manipuliert";a.snapshot_json=json.dumps(obj)
        with pytest.raises(ValueError):agreements.current_snapshot(db,a)
        a.snapshot_json=original
        db.get(LawText,matrix[2]).body_md+="\nGeänderte Grundlage"
        with pytest.raises(ValueError):agreements.current_snapshot(db,a)
    assert "nicht für diese Ressource verfügbar" in staff.get(endpoint).text


def test_simultaneous_contracts_not_duplicated(matrix,periodic_setup):
    staff,url,policy,key,cid=periodic_setup;rid=matrix[0]
    clients=[staff,login(*ADMIN)]
    forms=[form(c,rid,key,cid) for c in clients]
    with ThreadPoolExecutor(2) as pool:
        out=list(pool.map(lambda p:p[0].post(p[1][0],data=p[1][1]).status_code,zip(clients,forms)))
    assert out==[303,303]
    with SessionLocal() as db:
        assert len(list(db.scalars(select(agreements.ResourcePeriodicAgreement))))==1


def test_every_calendar_month_1900_2099_and_exact_credits():
    import calendar
    for year in range(1900,2100):
        for month in range(1,13):
            first,until=agreements.period_bounds(date(year,month,1),"month")
            assert (until-first).days==calendar.monthrange(year,month)[1]
    policy=policies.canonical_periodic({"v":1,"kind":"periodic","unit":"year","amount_cents":10000,
           "source_locator":"§ 1","credit_cents":1000,"credit_locator":"§ 2","due_basis":"end","due_days":0,"due_locator":"§ 3"})
    assert agreements.period_fee(policy,date(2036,1,1),[date(2036,2,29)])["amount_cents"]==9000
    with pytest.raises(ValueError):agreements.period_fee(policy,date(2036,1,1),[date(2036,2,29)]*2)
    with pytest.raises(ValueError):agreements.period_fee(policy,date(2036,1,1),[date(2037,1,1)])
    with pytest.raises(ValueError):agreements.period_fee(policy,date(2036,1,1),[date(2036,1,d) for d in range(1,12)])
    with pytest.raises(ValueError):agreements.period_count(date(2036,2,1),date(2037,1,1),"year")


def test_scope_change_invalidates_whole_resource_agreement(matrix,periodic_setup):
    from app.db import ResourceUnit
    staff,url,policy,key,cid=periodic_setup;rid=matrix[0]
    endpoint,payload=form(staff,rid,key,cid);assert staff.post(endpoint,data=payload).status_code==303
    with SessionLocal.begin() as db:
        a=db.scalar(select(agreements.ResourcePeriodicAgreement))
        assert agreements.current_snapshot(db,a)["room_ids"]==sorted(matrix[3])
        res=db.get(Resource,rid);res.parts.append(ResourceUnit(name="Fiktiver neuer Raum"))
        db.flush()
        with pytest.raises(ValueError,match="geändert"):
            agreements.current_snapshot(db,a)

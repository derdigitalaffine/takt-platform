"""One calendar-year allowance on a real club account, no anonymous zero price."""
import json,re
from datetime import datetime,timedelta
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select,delete

from app import resource_annual_quota as quota,resource_rule_policies as policies,resource_price_rules as rules,resources,res_clubs
from app.db import Resource,ResourceClub,ResourceBooking,SessionLocal,User,utcnow
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session,_native_confirm_form
from test_resources import confirm_link,mails
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments


@pytest.fixture
def quota_setup(matrix,cleanup_actual_payments,monkeypatch):
    from app import notify
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    staff,url,data=session(matrix)
    setup_public(matrix)
    rid,slug=matrix[:2]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.max_advance_days=5000;res.max_days=4;res.terms_text=""
        clubs=[ResourceClub(name="Fiktiver Verein A",email="quota-a@example.org"),
               ResourceClub(name="Fiktiver Verein B",email="quota-b@example.org")]
        db.add_all(clubs);db.flush();ids=[c.id for c in clubs]
    rule=data|{"state":"free","amount":"","usage":"Jahresfreinutzung",
               "quota_key":"jahresfrei","quota_allowance":"2","quota_locator":"§ 7 Freinutzung"}
    assert staff.post(url,data=rule).status_code==303
    assert staff.post(url,data=rule|{"usage":"Weitere freie Nutzung","room_key":str(matrix[3][0])}).status_code==303
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Jahresfreinutzung","am":"2035-09-11","persons":"2"}
    yield staff,url,selection,rule,ids
    with SessionLocal.begin() as db:
        db.execute(delete(ResourceBooking).where(ResourceBooking.resource_id==rid))
        db.execute(delete(quota.ResourceAnnualQuota).where(quota.ResourceAnnualQuota.resource_id==rid))
        db.execute(delete(ResourceClub).where(ResourceClub.id.in_(ids)))


def grant(staff,rid,cid,year=2035,used=1,identity="verein-a"):
    url=f"/resources/{rid}/jahreskontingente?year={year}"
    page=staff.get(url)
    assert page.status_code==200 and "§ 7 Freinutzung" in page.text
    r=staff.post(url.split("?")[0],data={"csrf":csrf_of(page.text),"year":str(year),"club_id":str(cid),
       "quota_key":"jahresfrei","external_used":str(used),"identity":identity,
       "reference":"Fiktiver Nachweis Berechtigung und Vorverbrauch","confirmed":"1"})
    assert r.status_code==303


def club_client(email):
    c=client();page=c.get("/r/login")
    assert c.post("/r/login/send",data={"csrf":csrf_of(page.text),"email":email}).status_code==303
    link=re.search(r"/r/login/\S+",mails(email,"res_club_login")[-1].body).group(0)
    assert c.post(link,data={"csrf":csrf_of(c.get(link).text)}).status_code==303
    return c


def public_preview(c,slug,selection,expected=200):
    home=c.get(f"/r/{slug}")
    checked=c.post(f"/r/{slug}/book",data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
    assert checked.status_code==expected,checked.text[-3000:]
    if expected!=200:return checked.text
    assert "Jahresfreikontingent" in checked.text and "Fiktiver Nachweis Berechtigung" not in checked.text
    return selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1","title":"Fiktive Feier"}


def test_quota_only_verified_account_and_explicit_year_baseline(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup
    rid,slug=matrix[:2]
    anonymous=client()
    assert "Vereinskonto" in public_preview(anonymous,slug,selection,422)
    # Advisory lookup must not advertise free without entitlement.
    page=staff.get(url,params=selection)
    assert "Jahresfreikontingent" in page.text and "Vereinsberechtigung" in page.text
    c=club_client("quota-a@example.org")
    assert "noch nicht bestätigt" in public_preview(c,slug,selection,422)
    grant(staff,rid,ids[0])
    grant(staff,rid,ids[1],identity="  VEREIN-A ")
    with SessionLocal() as db:
        assert len(list(db.scalars(select(quota.ResourceAnnualQuota).where(quota.ResourceAnnualQuota.resource_id==rid))))==1
    form=public_preview(c,slug,selection)
    # A caller cannot supply a club ID or another account's email.
    assert c.post(f"/r/{slug}/book",data=form|{"quota_club_id":str(ids[1])}).status_code==422
    accepted=c.post(f"/r/{slug}/book",data=form|{"name":"Falsch","email":"fake@example.org"})
    assert accepted.status_code==303
    assert c.get(confirm_link("quota-a@example.org")).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.club_id==ids[0] and b.email=="quota-a@example.org" and b.status=="requested"
        assert b.annual_quota_id and b.total_cents>0 # separate extras and deposit in fixture
        assert [x["cents"] for x in resources.lines_of(b) if x["kind"]=="rent"]==[0]
        assert rules.public_rule_evidence_current(db,b)
        assert not b.payment_id and not b.deposit_payment_id
    assert "ausgeschöpft" in public_preview(c,slug,selection|{"am":"2035-09-12"},422)
    assert "noch nicht bestätigt" in public_preview(c,slug,selection|{"am":"2036-09-12"},422)


def test_native_quote_reserves_shared_key_and_early_cancel_releases(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup
    rid=matrix[0];grant(staff,rid,ids[0])
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection|={"quota_club_id":str(ids[0])}
    page,form=_native_confirm_form(staff,path,selection)
    assert "Jahresfreikontingent" in page.text
    r=staff.post(path,data=form);assert r.status_code==303,r.text[-1000:]
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.club_id==ids[0] and rules.native_rule_evidence_current(db,b)
        with pytest.raises(ValueError,match="ausgeschöpft"):
            rules.quote_native_request(db,b.resource,selection|{"am":"2035-09-12","usage":"Weitere freie Nutzung","room_key":str(matrix[3][0])},1)
        b.status="cancelled";b.cancelled_at=b.starts_at-timedelta(seconds=1)
        assert rules.quote_native_request(db,b.resource,selection|{"am":"2035-09-12"},1)["rent_cents"]==0
        b.cancelled_at=b.starts_at
        with pytest.raises(ValueError,match="ausgeschöpft"):
            rules.quote_native_request(db,b.resource,selection|{"am":"2035-09-12"},1)


def test_concurrent_last_allowance_has_one_winner(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup
    rid,slug=matrix[:2];grant(staff,rid,ids[0])
    clients=[club_client("quota-a@example.org") for _ in range(2)]
    forms=[public_preview(c,slug,selection|{"am":f"2035-09-{11+i}"}) for i,c in enumerate(clients)]
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(lambda p:p[0].post(f"/r/{slug}/book",data=p[1]).status_code,zip(clients,forms)))
    assert sorted(results)==[303,409],results
    with SessionLocal() as db:
        bookings=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)))
        assert len(bookings)==1 and bookings[0].annual_quota_id
        assert not bookings[0].payment_id


def test_cross_year_rule_and_conflicting_policy_are_blocked(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup;rid=matrix[0]
    grant(staff,rid,ids[0],used=0)
    with SessionLocal() as db:
        club=db.get(ResourceClub,ids[0]);res=db.get(Resource,rid)
        with pytest.raises(ValueError,match="Jahreswechsel"):
            rules.quote_rule_booking(db,res,selection|{"am":"2035-12-31","bis":"2036-01-01","folge_nutzung":"Jahresfreinutzung"},club=club)
    assert staff.post(url,data=rule|{"usage":"Widerspruch","quota_allowance":"3"}).status_code==303
    with SessionLocal() as db:
        with pytest.raises(ValueError,match="Widersprüchliche"):
            rules.quote_rule_booking(db,db.get(Resource,rid),selection,club=db.get(ResourceClub,ids[0]))


def test_policy_requires_free_base_and_explicit_count():
    with pytest.raises(ValueError):policies.quota_from_form({"quota_key":"a","quota_allowance":"","quota_locator":"§ 1"})
    with pytest.raises(ValueError):policies.canonical({"v":1,"kind":"daily","state":"fixed","amount_cents":100,
           "annual_quota":{"key":"a","allowance":1,"source_locator":"§ 1"}})


def test_period_draft_does_not_reserve_and_promotion_does(matrix,quota_setup):
    from app import resource_period_promotion as promotion
    staff,url,selection,rule,ids=quota_setup;rid=matrix[0]
    grant(staff,rid,ids[0])
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection|={"quota_club_id":str(ids[0]),"bis":"2035-09-12","folge_nutzung":"Jahresfreinutzung"}
    _,form=_native_confirm_form(staff,path,selection)
    response=staff.post(path,data=form);assert response.status_code==303
    link=response.headers["location"]
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        grant_row=db.get(quota.ResourceAnnualQuota,b.annual_quota_id)
        assert b.status==resources.PRICE_DRAFT and quota.consumed(db,grant_row)==1
    page=staff.get(link+"/uebernehmen");assert page.status_code==200
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(link+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":revision,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.status=="requested" and rules.native_rule_evidence_current(db,b)
        assert quota.consumed(db,db.get(quota.ResourceAnnualQuota,b.annual_quota_id))==2
        assert [x["cents"] for x in resources.lines_of(b) if x["kind"]=="rent"]==[0,0]


def test_club_billing_and_tampered_grant_fail_closed(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup;rid=matrix[0]
    grant(staff,rid,ids[0])
    path=f"/resources/{rid}/buchungsanfrage-mit-preis";selection|={"quota_club_id":str(ids[0])}
    _,form=_native_confirm_form(staff,path,selection)
    assert staff.post(path,data=form).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert rules.native_rule_evidence_current(db,b)
        b.billing="monthly";assert not rules.native_rule_evidence_current(db,b)
        b.billing=""
        b.club.billing="monthly";assert not rules.native_rule_evidence_current(db,b)
        b.club.billing="instant"
        grant_row=db.get(quota.ResourceAnnualQuota,b.annual_quota_id)
        grant_row.reference+=" geändert";assert not rules.native_rule_evidence_current(db,b)


def test_quota_cancelled_pending_releases_via_rules(matrix,quota_setup):
    from app import resource_cancellation
    staff,url,selection,rule,ids=quota_setup;rid=matrix[0]
    grant(staff,rid,ids[0])
    path=f"/resources/{rid}/buchungsanfrage-mit-preis";selection|={"quota_club_id":str(ids[0])}
    _,form=_native_confirm_form(staff,path,selection)
    assert staff.post(path,data=form).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        snap,rev=resource_cancellation.preview(db,b)
        assert snap["fee_cents"]==0 and b.status=="requested"
        # Standard cancel operation rechecks the exact revision.
        status=resources.cancel(db,b,"Verwaltung",staff=True,revision=rev)
        assert b.status=="cancelled",status
        assert quota.consumed(db,db.get(quota.ResourceAnnualQuota,b.annual_quota_id))==1

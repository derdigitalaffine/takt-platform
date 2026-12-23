import json
import pytest
from app import resource_price_rules as rules, resources
from app.db import Resource, ResourceExtra, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourcePriceRule
from sqlalchemy import select
from conftest import client, csrf_of, settings
from test_resource_price_rules import matrix, session, _native_request_setup
from test_resource_rule_public import setup_public, revisions
from test_resources import confirm_link


def configure(matrix):
    staff, url, data = session(matrix)
    setup_public(matrix)
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.extras.extend(
            [
                ResourceExtra(name="Küche", price_cents=5000, mandatory=False),
                ResourceExtra(name="Reinigung", price_cents=4000, mandatory=True),
            ]
        )
        db.flush()
        kitchen, cleaning = res.extras[-2:]
        ids = (kitchen.id, cleaning.id)
    payload = data | {
        "usage": "Sondernutzung",
        "state": "free",
        "amount": "",
        "rule_extra_id_1": str(ids[0]),
        "rule_extra_mode_1": "required",
        "rule_extra_amount_1": "20,00",
        "rule_extra_locator_1": "§ 3 Küchenpreis",
        "rule_extra_id_2": str(ids[1]),
        "rule_extra_mode_2": "excluded",
        "rule_extra_locator_2": "§ 4 Befreiung",
    }
    assert staff.post(url, data=payload).status_code == 303
    return staff, url, data, ids, payload


def test_free_rent_still_charges_mandatory_sourced_extra_and_excludes_other(matrix):
    staff, url, data, ids, payload = configure(matrix)
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        vals = {
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Sondernutzung",
            "am": "2035-09-11",
            "persons": "2",
        }
        q = rules.quote_rule_booking(db, res, vals)
        assert q["rent_cents"] == 0 and q["deposit"] == 1500
        assert [
            (ln["label"], ln["cents"])
            for ln in q["lines"]
            if ln["label"] in ("Küche", "Reinigung")
        ] == [("Küche", 2000)]
        assert q["extra_rule_evidence"][0]["source_locator"] == "§ 3 Küchenpreis"
        with pytest.raises(ValueError, match="nicht vorgesehen"):
            rules.quote_rule_booking(db, res, vals | {f"extra_{ids[1]}": "1"})


def test_same_price_different_extra_source_blocks_public_approval(matrix, monkeypatch):
    from app import notify

    staff, url, data, ids, payload = configure(matrix)
    settings(smtp_host="smtp.example.org", mail_from="portal@example.org")
    monkeypatch.setattr(notify, "process_queue", lambda *a, **k: 0)
    rid, slug = matrix[:2]
    with client() as c:
        page = c.get(f"/r/{slug}")
        form = {
            "csrf": csrf_of(page.text),
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Sondernutzung",
            "am": "2035-09-11",
            "persons": "2",
            "action": "preview",
        }
        checked = c.post(f"/r/{slug}/book", data=form)
        assert checked.status_code == 200 and "§ 3 Küchenpreis" in checked.text
        submit = (
            form
            | revisions(checked.text)
            | {
                "name": "Synthetische Anfrage",
                "title": "Fest",
                "email": "extra-regel@example.org",
                "action": "book",
                "accept_price": "1",
                "terms": "1",
            }
        )
        assert c.post(f"/r/{slug}/book", data=submit).status_code == 303
        assert c.get(confirm_link(submit["email"])).status_code == 303
    with SessionLocal.begin() as db:
        b = db.scalars(
            select(ResourceBooking).where(ResourceBooking.resource_id == rid)
        ).one()
        bid = b.id
        assert rules.public_rule_evidence_current(db, b)
        assert (
            json.loads(b.extra_rule_evidence_json)[0]["source_locator"]
            == "§ 3 Küchenpreis"
        )
        row = db.scalars(
            select(ResourcePriceRule).where(
                ResourcePriceRule.resource_id == rid,
                ResourcePriceRule.usage == "Sondernutzung",
            )
        ).one()
        policy = json.loads(row.policy_json)
        policy["extra_rules"][0]["source_locator"] = "Andere Fundstelle"
        row.policy_json = json.dumps(policy)
    monkeypatch.setattr(
        resources,
        "_finalize",
        lambda *a: pytest.fail("Stale extra source must not settle"),
    )
    assert (
        staff.post(
            f"/resources/bookings/{bid}/decide",
            data={
                "csrf": csrf_of(staff.get(f"/resources/bookings/{bid}").text),
                "accept": "1",
            },
        ).status_code
        == 303
    )
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == "requested"


def test_invalid_or_duplicate_extra_rules_rejected(matrix):
    staff, url, data, ids, payload = configure(matrix)
    for change in (
        {"rule_extra_id_2": str(ids[0])},
        {"rule_extra_id_1": "9999999"},
        {"rule_extra_amount_2": "1,00"},
    ):
        response = staff.post(url, data=payload | change | {"usage": "Neu"})
        assert response.status_code == 200 and (
            "ungültig" in response.text.lower() or "auswählen" in response.text.lower()
        )


def test_tariff_specific_optional_cost_does_not_inherit_global_mandatory(matrix):
    staff, url, data, ids, payload = configure(matrix)
    assert (
        staff.post(
            url,
            data=payload
            | {
                "usage": "Wahlleistung",
                "rule_extra_mode_2": "optional",
                "rule_extra_amount_2": "10,00",
            },
        ).status_code
        == 303
    )
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        vals = {
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Wahlleistung",
            "am": "2035-09-11",
            "persons": "2",
        }
        a = rules.quote_rule_booking(db, res, vals)
        b = rules.quote_rule_booking(db, res, vals | {f"extra_{ids[1]}": "1"})
        assert not any(ln["label"] == "Reinigung" for ln in a["lines"])
        assert b["total"] - a["total"] == 1000
        assert b["revision"] != a["revision"]
        with pytest.raises(ValueError, match="ausdrücklich"):
            rules.quote_native_request(db, res, vals, 1)


def test_resource_editor_cannot_remove_referenced_extra(matrix):
    staff, url, data, ids, payload = configure(matrix)
    rid = matrix[0]
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        parts = json.dumps([{"id": x.id, "name": x.name} for x in res.parts])
        tariffs = json.dumps(
            [{"id": x.id, "name": x.name, "percent": x.percent} for x in res.tariffs]
        )
        extras = json.dumps(
            [
                {
                    "id": x.id,
                    "name": x.name,
                    "price": "30,00",
                    "per": x.per,
                    "active": True,
                }
                for x in res.extras
                if x.id != ids[0]
            ]
        )
    target = f"/resources/{rid}/edit"
    response = staff.post(
        target,
        data={
            "csrf": csrf_of(staff.get(target).text),
            "mode": "request",
            "units": "day",
            "active": "1",
            "public": "1",
            "units_json": parts,
            "tariffs_json": tariffs,
            "extras_json": extras,
        },
    )
    assert response.status_code == 303
    assert "benötigt noch" in staff.get(response.headers["location"]).text
    with SessionLocal() as db:
        assert db.get(ResourceExtra, ids[0]) is not None


def test_staff_optional_rule_extra_quote_save_and_revalidation(matrix, monkeypatch):
    staff, url, data, ids, payload = configure(matrix)
    rid = matrix[0]
    with SessionLocal.begin() as db:
        # Internal applicant enters a separate request; no waiver of actual terms.
        res = db.get(Resource, rid)
        res.terms_text = ""
    assert (
        staff.post(
            url,
            data=payload
            | {
                "usage": "Wahlleistung",
                "rule_extra_mode_2": "optional",
                "rule_extra_amount_2": "10,00",
            },
        ).status_code
        == 303
    )
    from test_resource_price_rules import _native_confirm_form

    path = f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection = {
        "am": "2035-09-11",
        "room_key": "all",
        "tariff_id": data["tariff_id"],
        "usage": "Wahlleistung",
        "persons": "2",
    }
    assert staff.get(path, params=selection).status_code == 422
    selection[f"extra_{ids[1]}"] = "1"
    page, form = _native_confirm_form(staff, path, selection)
    assert "Reinigung" in page.text and "10,00" in page.text
    assert staff.post(path, data=form | {f"extra_{ids[1]}": "0"}).status_code == 409
    response = staff.post(path, data=form)
    assert response.status_code == 303
    bid = int(response.headers["location"].rsplit("/", 1)[1])
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == "requested" and rules.native_rule_evidence_current(db, b)
        assert json.loads(b.rule_inputs_json)["native_extras"] == {
            f"extra_{ids[1]}": "1"
        }
        b.rule_inputs_json = json.dumps({"native_extras": {f"extra_{ids[1]}": "0"}})
    monkeypatch.setattr(
        resources,
        "_finalize",
        lambda *a: pytest.fail("Stale selection must not settle"),
    )
    assert (
        staff.post(
            f"/resources/bookings/{bid}/decide",
            data={
                "csrf": csrf_of(staff.get(f"/resources/bookings/{bid}").text),
                "accept": "1",
            },
        ).status_code
        == 303
    )
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == "requested"


def test_person_group_addon_per_day_and_once_component_are_independent(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.extras.extend([
            ResourceExtra(name="Fiktive Gruppenpauschale",price_cents=1300,per="persons",per_n=25,mandatory=True,max_qty=1),
            ResourceExtra(name="Fiktive Einmalperson",price_cents=170,per="person",mandatory=True,max_qty=1)])
        db.flush();gid,pid=[x.id for x in res.extras[-2:]]
    payload=data|{"usage":"Fiktive Tagesgruppen","amount":"114,20","rule_extra_id_1":str(gid),"rule_extra_mode_1":"required",
        "rule_extra_locator_1":"§ 5 je Nutzungstag","rule_extra_daily_1":"1","rule_extra_id_2":str(pid),"rule_extra_mode_2":"required","rule_extra_locator_2":"§ 6 einmalig"}
    assert staff.post(url,data=payload).status_code==303
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);row=db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==res.id,ResourcePriceRule.usage==payload["usage"]))
        assert row and json.loads(row.policy_json)["extra_rules"][0]["daily_person"]
        for count in (1,25,26,50,51):
            for days in (1,2,3):
                from datetime import date,timedelta
                first=date(2035,9,11)
                selection={"am":first.isoformat(),"bis":(first+timedelta(days=days-1)).isoformat(),"folge_nutzung":payload["usage"] if days>1 else "",
                    "room_key":"all","tariff_id":data["tariff_id"],"usage":payload["usage"],"persons":str(count)}
                q=rules.quote_rule_booking(db,res,selection)
                assert next(x["cents"] for x in q["lines"] if x["label"].startswith("Fiktive Gruppenpauschale"))==((count+24)//25)*1300*days
                assert next(x["cents"] for x in q["lines"] if x["label"].startswith("Fiktive Einmalperson"))==count*170
        res.extras[-2].max_cents=6000;db.flush()
        with pytest.raises(ValueError,match="Nutzungstag"):
            rules.quote_rule_booking(db,res,selection)


def test_daily_group_evidence_saved_and_never_reinterpreted_as_once(matrix,monkeypatch):
    import re
    from app import notify,resource_rule_policies as policies
    from test_resource_price_rules import _native_confirm_form
    staff,url,data=session(matrix);setup_public(matrix)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    rid,slug=matrix[:2]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.extras.append(ResourceExtra(name="Fiktive Tagesgruppen",price_cents=1234,per="persons",per_n=25,mandatory=True,max_qty=1))
        db.flush();eid=res.extras[-1].id
    payload=data|{"usage":"Fiktive Tagesleistung","amount":"112,80","rule_extra_id_1":str(eid),"rule_extra_mode_1":"required",
          "rule_extra_locator_1":"§ 3 pro Nutzungstag","rule_extra_daily_1":"1"}
    assert staff.post(url,data=payload).status_code==303
    with SessionLocal() as db:
        row=db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==rid,ResourcePriceRule.usage==payload["usage"]))
        ruleid=row.id
    editor=staff.get(url,params={"regel":str(ruleid)})
    assert editor.status_code==200 and re.search(r'name="rule_extra_daily_1"[^>]*checked',editor.text)
    selection={"am":"2035-09-11","bis":"2035-09-12","folge_nutzung":payload["usage"],"usage":payload["usage"],
               "room_key":"all","tariff_id":payload["tariff_id"],"persons":"26"}
    c=client();page=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview"}
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and "49,36" in checked.text and "je Nutzungstag" in checked.text
    assert c.post(f"/r/{slug}/book",data=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1",
              "name":"Fiktiv","title":"Fiktiv","email":"daily-group@example.org"}).status_code==303
    assert c.get(confirm_link("daily-group@example.org")).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid));bid=b.id
        assert rules.public_rule_evidence_current(db,b) and json.loads(b.extra_rule_evidence_json)[0]["daily_person"]
        assert next(x["cents"] for x in resources.lines_of(b) if x["label"].startswith("Fiktive Tagesgruppen"))==4936
        from pypdf import PdfReader
        from io import BytesIO
        text=" ".join(page.extract_text() for page in PdfReader(BytesIO(resources.confirmation_pdf(db,b))).pages)
        assert "je Nutzungstag" in text and "§ 3 pro Nutzungstag" in text
        assert "§ 3 pro Nutzungstag" in resources._values(db,b)["positionen"]
        # The exact rule revision, not just the amount, matters even when no other source changes.
        row=db.get(ResourcePriceRule,ruleid);p=policies.load(row.policy_json);p["extra_rules"][0].pop("daily_person")
        row.policy_json=json.dumps(policies.canonical(p));db.flush()
        assert not rules.public_rule_evidence_current(db,b)
        p["extra_rules"][0]["daily_person"]=True;row.policy_json=json.dumps(policies.canonical(p))
        b.resource.terms_text=""
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    native=selection|{"am":"2035-09-18","bis":"2035-09-19"}
    _,form=_native_confirm_form(staff,path,native)
    saved=staff.post(path,data=form);assert saved.status_code==303
    detail=saved.headers["location"]
    page=staff.get(detail+"/uebernehmen");assert page.status_code==200 and "49,36" in page.text
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(detail+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":rev,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        rows=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid,ResourceBooking.id!=bid)).all()
        assert len(rows)==1 and rows[0].status=="requested" and rules.native_rule_evidence_current(db,rows[0])
        assert next(x["cents"] for x in resources.lines_of(rows[0]) if x["label"].startswith("Fiktive Tagesgruppen"))==4936

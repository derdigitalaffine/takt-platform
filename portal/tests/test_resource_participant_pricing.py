"""Minimum monetary fee and source-specific participant eligibility are exact."""
import json,re
import pytest
from sqlalchemy import select
from app import resource_price_rules as rules,resource_rule_policies as policies,resources,notify
from app.db import Resource,ResourceBooking,SessionLocal
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session,_native_confirm_form
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link


def configure(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.terms_text="";res.max_days=4
    form=data|{"state":"event_choice","usage":"Fiktive Grillnutzung","amount":"150,00","choice_person_amount":"2,00",
        "event_minimum_amount":"20,00","event_minimum_variant":"person","event_minimum_locator":"§ 7 Mindestgebühr",
        "event_minimum_zero":"no","person_all_exempt_free":"yes",
        "participant_rule_key_1":"adult","participant_rule_label_1":"Erwachsene","participant_rule_mode_1":"counted","participant_rule_locator_1":"§ 2 Erwachsene",
        "participant_rule_key_2":"child","participant_rule_label_2":"Kinder","participant_rule_mode_2":"exempt","participant_rule_locator_2":"§ 2 Kinder",
        "participant_rule_key_3":"supervisor","participant_rule_label_3":"Aufsichtspersonen","participant_rule_mode_3":"counted","participant_rule_locator_3":"§ 2 Aufsicht",
        "person_bound_variant_1":"person","person_bound_basis_1":"counted","person_bound_min_1":"5","person_bound_locator_1":"§ 3 Personenpreis",
        "supervised_category":"child","supervisor_category":"supervisor","supervision_ratio":"3","supervision_locator":"§ 4 Aufsicht"}
    assert staff.post(url,data=form).status_code==303
    with SessionLocal() as db:
        row=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.usage=="Fiktive Grillnutzung",rules.ResourcePriceRule.resource_id==matrix[0]))
        assert row
        prefix=f"participant_rule_{row.id}_"
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":form["usage"],"am":"2035-09-11","persons":"",
               "price_choice":"person",prefix+"adult":"5",prefix+"child":"4",prefix+"supervisor":"2"}
    return staff,url,selection,prefix,form


def test_minimum_and_category_bound_and_supervision_are_independent(matrix):
    staff,url,selection,prefix,form=configure(matrix)
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        q=rules.quote_rule_booking(db,res,selection)
        assert q["persons"]==11 and q["rent_cents"]==2000
        assert q["person_evidence"]["counted"]==7
        assert q["event_component"]["base_cents"]==1400 and q["event_component"]["minimum_adjustment"]==600
        rent=next(x for x in q["lines"] if x["kind"]=="rent")
        assert rent["qty"]==1 and rent["unit_cents"]==rent["cents"]==2000
        higher=rules.quote_rule_booking(db,res,selection|{prefix+"adult":"10"})
        assert higher["rent_cents"]==2400 and higher["event_component"]["minimum_adjustment"]==0
        with pytest.raises(ValueError,match="Teilnehmergrenze"):
            rules.quote_rule_booking(db,res,selection|{prefix+"adult":"2"})
        flat=rules.quote_rule_booking(db,res,selection|{prefix+"adult":"2","price_choice":"flat"})
        assert flat["rent_cents"]==15000 and "minimum_rule" not in flat["event_component"]
        with pytest.raises(ValueError,match="Aufsichtsrelation"):
            rules.quote_rule_booking(db,res,selection|{prefix+"supervisor":"1"})
        with pytest.raises(ValueError,match="Gesamtpersonenzahl"):
            rules.quote_rule_booking(db,res,selection|{"persons":"10"})
        with pytest.raises(ValueError,match="Teilnehmerkategorie"):
            rules.quote_rule_booking(db,res,selection|{prefix+"child":""})
        with pytest.raises(ValueError,match="Teilnehmerkategorie"):
            rules.quote_rule_booking(db,res,selection|{"participant_rule_999_unknown":"2"})
        assert rules.quote_rule_booking(db,res,selection|{prefix+"child":"0"})["persons"]==7


def test_public_native_saved_category_total_and_same_price_changed_composition(matrix,cleanup_actual_payments,monkeypatch):
    staff,url,selection,prefix,form=configure(matrix);rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    with client() as c:
        home=c.get(f"/r/{slug}")
        checked=c.post(f"/r/{slug}/book",data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        assert checked.status_code==200 and "Belegter Mindestbetrag" in checked.text and "Gesamtbelegung 11" in checked.text
        payload=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1",
         "name":"Fiktiv","email":"participant-test@example.org","title":"Test","terms":"1"}
        # Different composition, same amount and occupancy: the proof changes.
        assert c.post(f"/r/{slug}/book",data=payload|{prefix+"adult":"6",prefix+"child":"3"}).status_code==409
        r=c.post(f"/r/{slug}/book",data=payload);assert r.status_code==303,r.text[-3000:]
        assert c.get(confirm_link(payload["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.persons==11 and rules.public_rule_evidence_current(db,b)
        from io import BytesIO
        from pypdf import PdfReader
        pdf_text=" ".join(page.extract_text() for page in PdfReader(BytesIO(resources.confirmation_pdf(db,b))).pages)
        assert "Geprüfte Teilnehmerzahlen" in pdf_text and "Mindestbetrag" in pdf_text and "Kinder: 4" in pdf_text
        original=b.rule_inputs_json;obj=json.loads(original)
        obj["participant_values"][prefix+"adult"]="6";obj["participant_values"][prefix+"child"]="3"
        b.rule_inputs_json=json.dumps(obj);assert not rules.public_rule_evidence_current(db,b)
        b.rule_inputs_json=original;assert rules.public_rule_evidence_current(db,b)
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    page,data=_native_confirm_form(staff,path,selection|{"am":"2035-09-12"})
    assert "Gesamtbelegung 11" in page.text
    r=staff.post(path,data=data);assert r.status_code==303,r.text[-3000:]
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid,ResourceBooking.internal.is_(True)))
        assert b.persons==11 and rules.native_rule_evidence_current(db,b)


def test_separate_category_rates_and_explicit_exempt_zero(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    form=data|{"state":"event_person","usage":"Kategoriepreise","amount":"2,00","person_all_exempt_free":"yes",
       "participant_rule_key_1":"adult","participant_rule_label_1":"Erwachsene","participant_rule_mode_1":"counted","participant_rule_locator_1":"§ 1",
       "participant_rule_key_2":"special","participant_rule_label_2":"Ermäßigt","participant_rule_mode_2":"rate","participant_rule_amount_2":"1,00","participant_rule_locator_2":"§ 2",
       "participant_rule_key_3":"free","participant_rule_label_3":"Befreit","participant_rule_mode_3":"exempt","participant_rule_locator_3":"§ 3"}
    assert staff.post(url,data=form).status_code==303
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        row=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.usage=="Kategoriepreise",rules.ResourcePriceRule.resource_id==res.id))
        prefix=f"participant_rule_{row.id}_"
        selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":form["usage"],"am":"2035-09-11","persons":"",
                   prefix+"adult":"2",prefix+"special":"3",prefix+"free":"1"}
        q=rules.quote_rule_booking(db,res,selection)
        assert q["persons"]==6 and q["rent_cents"]==700
        assert q["person_evidence"]["category_rates_cents"]==300
        zero=rules.quote_rule_booking(db,res,selection|{prefix+"adult":"0",prefix+"special":"0",prefix+"free":"5"})
        assert zero["persons"]==5 and zero["rent_cents"]==0


def test_minimum_policy_rejects_unsourced_or_invalid_variant():
    from app import resource_participant_pricing as p
    base={"v":1,"kind":"event","method":"event_person","unit_cents":200,"group_size":0}
    with pytest.raises(ValueError):policies.canonical(base|{"event_minimum":{"amount_cents":2000,"variant":"flat","source_locator":"§ 1","apply_zero":False}})
    with pytest.raises(ValueError):p.minimum_from_form({"event_minimum_amount":"20,00","event_minimum_variant":"all","event_minimum_locator":"§ 1"})

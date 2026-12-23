"""Proof-required tariffs: no settlement based on an upload alone."""
import json
import re
from sqlalchemy import select
from app import resource_tariff_proof as proof, resource_price_rules as rules, resources
from app.config import settings as config
from app.db import ResourceBooking, ResourceTariff, SessionLocal, User
from conftest import client, csrf_of
from test_resource_rule_public import setup_public, preview, synthetic_mail
from test_resource_price_rules import matrix
from test_resources import confirm_link


def prepare(matrix):
    staff, selection = setup_public(matrix)
    with SessionLocal.begin() as db:
        tariff = db.get(ResourceTariff, int(selection["tariff_id"]))
        tariff.needs_proof = True
        tariff.description = "Fiktiver Nachweis der Vereinsberechtigung"
    return staff, selection


def test_public_proof_mandatory_and_staff_must_verify_exact_receipt(matrix, monkeypatch):
    staff, selection = prepare(matrix)
    rid, slug = matrix[:2]
    endpoint = f"/r/{slug}/book"
    with client() as c:
        data = preview(c, slug, selection)
        bad = c.post(endpoint, data=data)
        assert bad.status_code == 422 and "Nachweisdateien" in bad.text
        assert c.post(endpoint, data=data, files={"proof":("leer.pdf",b"","application/pdf")}).status_code == 422
        accepted = c.post(endpoint, data=data, files={"proof":("fiktiv.pdf",b"fiktiver Testnachweis","application/pdf")})
        assert accepted.status_code == 303
        assert c.get(confirm_link(data["email"])).status_code == 303
    with SessionLocal() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        bid = b.id
        assert b.status == "requested" and not b.payment_id
        receipt = proof.current_receipt(b)
        assert receipt and rules.public_rule_evidence_current(db,b)
        assert receipt["files"][0]["size"] == len(b"fiktiver Testnachweis")
        assert not resources.decide(db,b,db.get(User,1),True)
    detail = staff.get(f"/resources/bookings/{bid}")
    assert detail.status_code == 200 and "Tarifberechtigung prüfen" in detail.text
    downloaded = staff.get(f"/resources/bookings/{bid}/files/{receipt['files'][0]['file']}")
    assert downloaded.status_code == 200 and downloaded.content == b"fiktiver Testnachweis"
    assert downloaded.headers["Cache-Control"] == "no-store"
    digest = re.search(r'name="proof_digest" value="([a-f0-9]{64})"',detail.text)[1]
    assert receipt["digest"] == digest
    data = {"csrf": csrf_of(detail.text), "accept":"1", "proof_checked":"1", "proof_digest":digest, "proof_reason":"Verein geprüft"}
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    assert staff.post(f"/resources/bookings/{bid}/decide",data=data | {"proof_reason":""}).status_code==303
    assert staff.post(f"/resources/bookings/{bid}/decide",data=data | {"proof_digest":"a"*64}).status_code==303
    assert not calls
    assert staff.post(f"/resources/bookings/{bid}/decide",data=data).status_code==303
    assert calls==[bid]
    with SessionLocal() as db:
        b = db.get(ResourceBooking,bid)
        assert b.status=="confirmed"
        review=json.loads(b.tariff_proof_json)["review"]
        assert review["actor_id"]==1 and review["receipt_digest"]==digest


def test_same_size_changed_proof_is_blocked(matrix, monkeypatch):
    staff, selection = prepare(matrix)
    rid, slug = matrix[:2]
    with client() as c:
        data=preview(c,slug,selection)
        assert c.post(f"/r/{slug}/book",data=data,files={"proof":("synthetic.txt",b"ABC","text/plain")}).status_code==303
        assert c.get(confirm_link(data["email"])).status_code==303
    with SessionLocal() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
        bid=b.id
        receipt=proof.current_receipt(b)
        path=config.data_dir/"resources"/"bookings"/str(bid)/receipt["files"][0]["file"]
        path.write_bytes(b"XYZ")
        assert proof.current_receipt(b) is None and not rules.public_rule_evidence_current(db,b)
    monkeypatch.setattr(resources,"_finalize",lambda *a:(_ for _ in ()).throw(AssertionError("Unzulässige Freigabe")))
    detail=staff.get(f"/resources/bookings/{bid}")
    assert "Nachweis fehlt oder wurde verändert" in detail.text
    assert staff.get(f"/resources/bookings/{bid}/files/{receipt['files'][0]['file']}").status_code == 404
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1",
        "proof_checked":"1","proof_digest":receipt["digest"],"proof_reason":"Geprüft"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="requested" and not b.payment_id


def test_native_proof_required_and_approved_only_after_file_review(matrix, monkeypatch):
    from test_resource_price_rules import _native_request_setup
    staff, path, selection = _native_request_setup(matrix)
    with SessionLocal.begin() as db:
        tariff = db.get(ResourceTariff, int(selection["tariff_id"]))
        tariff.needs_proof = True
        tariff.description = "Fiktiver Nachweis"
    checked=staff.get(path,params=selection)
    assert checked.status_code==200 and "Nachweisdateien" in checked.text
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    form=selection | {"csrf":csrf_of(checked.text),"revision":revision,"name":"Fiktive Person"}
    assert staff.post(path,data=form).status_code==422
    assert staff.post(path,data=form,files={"proof":("nachweis.pdf",b"fiktiv","application/pdf")}).status_code==303
    with SessionLocal() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])).one()
        bid=b.id
        assert b.status=="requested" and b.pricing_basis=="native_rules" and rules.native_rule_evidence_current(db,b)
        assert not resources.decide(db,b,db.get(User,1),True)
        digest=proof.current_receipt(b)["digest"]
    page=staff.get(f"/resources/bookings/{bid}")
    assert "Tarifberechtigung prüfen" in page.text
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(page.text),"accept":"1",
        "proof_checked":"1","proof_digest":digest,"proof_reason":"Berechtigung anhand Testbeleg geprüft"}).status_code==303
    assert calls==[bid]


def test_individual_offer_with_proof_remains_conditional_until_staff_review(matrix, monkeypatch):
    from test_resource_individual_decision import configure, decision
    from app import resource_individual_requests as ind
    from test_resources import mails
    staff, path, selection=configure(matrix)
    rid,slug=matrix[:2]
    with SessionLocal.begin() as db:
        db.get(ResourceTariff,int(selection["tariff_id"])).needs_proof=True
    with client() as c:
        endpoint=f"/r/{slug}/einzelfallanfrage"
        page=c.get(endpoint)
        data=selection|{"name":"Fiktive Person","title":"Test","email":"proof-offer@example.org","request_offer":"1","csrf":csrf_of(page.text)}
        assert c.post(endpoint,data=data).status_code==422
        upload={"proof":("nachweis.pdf",b"fiktiver Testnachweis","application/pdf")}
        result=c.post(endpoint,data=data,files=upload)
        assert result.status_code==303
        assert c.post(endpoint,data=data,files=upload).headers["location"]==result.headers["location"]
        assert c.post(endpoint,data=data,files={"proof":("anderer.pdf",b"andere Datei","application/pdf")}).status_code==409
        verify=re.search(r"/r/i/[^\s]+/confirm/[^\s]+",mails(data["email"],"res_individual_verify")[0].body)[0]
        with SessionLocal() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            bid=b.id
            receipt=proof.current_receipt(b)
            assert receipt and b.status=="price_unverified"
            assert staff.get(f"/resources/bookings/{bid}/files/{receipt['files'][0]['file']}").status_code==404
        assert c.get(verify).status_code==303
        with SessionLocal.begin() as db:
            b=db.get(ResourceBooking,bid)
            raw=rules.policies.decision_from_form(decision(),1)
            assert json.loads(b.individual_intent_json)["proof_digest"]==receipt["digest"]
            # Even replacing both file data and its receipt cannot substitute the
            # original application proof after the intent was sealed.
            rf=receipt["files"][0]
            fs=config.data_dir/"resources"/"bookings"/str(b.id)/rf["file"]
            original_bytes=fs.read_bytes();saved=b.tariff_proof_json
            fs.write_bytes(b"X"*len(original_bytes));proof.remember(b)
            import pytest
            assert proof.current_receipt(b) is not None
            with pytest.raises(ValueError):ind.prepare_offer(db,b,raw,1)
            fs.write_bytes(original_bytes);b.tariff_proof_json=saved
            draft,q=ind.prepare_offer(db,b,raw,1)
            assert draft["proof_digest"]==receipt["digest"]
            offer,_=ind.record_offer(db,b,raw,1,ind.draft_revision(draft))
            ind.accept_offer(db,b,offer["digest"])
            assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
            assert not resources.decide(db,b,db.get(User,1),True)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        monkeypatch.setattr(resources,"_finalize",lambda *a:None)
        assert resources.decide(db,b,db.get(User,1),True,
            proof_review={"checked":"1","digest":receipt["digest"],"reason":"Fiktive Berechtigung geprüft"})


def test_upload_limits_and_nonrequired_evidence_are_rejected():
    import asyncio
    from io import BytesIO
    import pytest
    from starlette.datastructures import UploadFile

    def file(data=b"X"):
        return UploadFile(filename="nachweis.pdf",file=BytesIO(data))

    assert asyncio.run(proof.read_uploads([],mandatory=False)) == []
    for files,mandatory in (([file()],False),([file(b"")],True),([file()] * 4,True),([file(b"X"*(proof.MAX_BYTES+1))],True)):
        with pytest.raises(ValueError):
            asyncio.run(proof.read_uploads(files,mandatory=mandatory))
    valid=asyncio.run(proof.read_uploads([file(b"X"*proof.MAX_BYTES)],mandatory=True))
    assert len(valid[0]["data"])==proof.MAX_BYTES


def test_native_paper_receipt_is_internal_and_independently_reviewed(matrix,monkeypatch):
    from test_resource_price_rules import _native_request_setup
    staff,path,selection=_native_request_setup(matrix)
    with SessionLocal.begin() as db:
        tariff=db.get(ResourceTariff,int(selection["tariff_id"]));tariff.needs_proof=True;tariff.description="Fiktiver Nachweis"
    checked=staff.get(path,params=selection)
    revision=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    form=selection|{"csrf":csrf_of(checked.text),"revision":revision,"name":"Fiktiv","proof_mode":"paper",
                    "proof_reference":"Fiktive interne Akte 42","proof_description":"Nachweis liegt vor","proof_paper_confirm":"1"}
    assert staff.post(path,data=form|{"proof_paper_confirm":""}).status_code==422
    assert staff.post(path,data=form,files={"proof":("fiktiv.txt",b"fiktiv","text/plain")}).status_code==422
    result=staff.post(path,data=form);assert result.status_code==303,result.text[-3000:]
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0]));bid=b.id
        receipt=proof.current_receipt(b)
        assert receipt["v"]==2 and receipt["paper"]["reference"]==form["proof_reference"] and not receipt["files"]
        assert rules.native_rule_evidence_current(db,b) and not resources.decide(db,b,db.get(User,1),True)
        saved=b.answers_json;data=json.loads(saved);data["proof_paper"]["reference"]="Verändert";b.answers_json=json.dumps(data)
        assert proof.current_receipt(b) is None and not rules.native_rule_evidence_current(db,b)
        b.answers_json=saved;token=b.token
    page=staff.get(f"/resources/bookings/{bid}")
    assert "Fiktive interne Akte 42" in page.text and "Tarifberechtigung prüfen" in page.text
    assert "Fiktive interne Akte 42" not in client().get(f"/r/b/{token}").text
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(page.text),"accept":"1",
        "proof_checked":"1","proof_digest":receipt["digest"],"proof_reason":"Aktenbeleg fachlich geprüft"}).status_code==303
    assert calls==[bid]

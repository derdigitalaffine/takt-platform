"""Public duration pricing must be possible through the actual resource editor."""
import json
from datetime import date
import pytest
from sqlalchemy import select
from app import resource_price_rules as rules
from app.db import Resource,ResourceBooking,Payment,SessionLocal
from conftest import client,csrf_of
from test_resource_price_rules import matrix,session

BLOCKS=[{"id":"a","label":"Fiktiver Block A","start":"09:00","end":"10:00"},
        {"id":"b","label":"Fiktiver Block B","start":"10:00","end":"11:00"}]


def configure(matrix):
    staff,url,data=session(matrix)
    hour=data|{"usage":"Fiktiver Stundentarif","state":"duration","amount":"","duration_mode":"hour",
       "duration_method_1":"hour_started","duration_amount_1":"30,00","duration_locator_1":"§ 1 Stunden"}
    block=data|{"usage":"Fiktiver Blocktarif","state":"duration","amount":"","duration_mode":"block",
       "duration_method_1":"block_count","duration_amount_1":"45,00","duration_locator_1":"§ 2 Blöcke"}
    for payload in (hour,block,data|{"usage":"Fiktiver Tagestarif","amount":"100,00"}):
        assert staff.post(url,data=payload).status_code==303
    rid,slug=matrix[:2]
    with SessionLocal() as db:
        r=db.get(Resource,rid)
        parts=json.dumps([{"id":p.id,"name":p.name} for p in r.parts])
        tariffs=json.dumps([{"id":t.id,"name":t.name,"percent":t.percent} for t in r.tariffs])
    url=f"/resources/{rid}/edit"
    payload={"csrf":csrf_of(staff.get(url).text),"active":"1","public":"1","mode":"request","units":"day","slug":slug,
        "units_json":parts,"tariffs_json":tariffs,"name":"Fiktives Kurszentrum","blocks_json":json.dumps(BLOCKS),
        "slot_minutes":"15","min_minutes":"15","min_notice_hours":"0","max_advance_days":"3650",
        "online_price_review_original":"0","online_price_review":"2","online_price_review_revision":"0"}
    return staff,url,payload,data


@pytest.mark.parametrize("modes",[["hour"],["block"],["day","hour","block"]])
def test_editor_enables_only_valid_modes_and_direct_public_quotes(matrix,modes):
    staff,url,payload,data=configure(matrix)
    response=staff.post(url,data=payload|{"units":modes})
    assert response.status_code==303
    rid,slug=matrix[:2]
    with SessionLocal() as db:
        r=db.get(Resource,rid)
        assert r.price_rule_mode=="rules" and r.online_price_review and set(r.units.split(","))==set(modes)
        before=set(db.scalars(select(Payment.id)).all())
    assert "Belegte Regelpreise · Anfragen mit Freigabe" in staff.get(url).text
    c=client();page=c.get(f"/r/{slug}")
    base={"csrf":csrf_of(page.text),"room_key":"all","tariff_id":data["tariff_id"],"am":"2035-09-11","persons":"2"}
    for mode,v,amount in [
        ("hour",{"mode":"hour","time_from":"09:00","time_to":"10:15","usage":"Fiktiver Stundentarif"},6000),
        ("block",{"mode":"block","block_ids":'["a","b"]',"usage":"Fiktiver Blocktarif"},9000),
        ("day",{"mode":"day","usage":"Fiktiver Tagestarif"},10000)]:
        result=c.post(f"/r/{slug}/quote",data=base|v)
        if mode in modes:
            assert result.status_code==200 and result.json()["ok"] and result.json()["total_cents"]==amount,(mode,result.text)
        else:
            assert result.status_code!=200 or not result.json()["ok"]
    with SessionLocal() as db:
        assert not db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id==rid))
        assert set(db.scalars(select(Payment.id)).all())==before


@pytest.mark.parametrize("changes",[
    {"units":[]},{"units":["hour","hour"]},{"units":["hour","unknown"]},{"mode":"instant","units":["hour"]},
    {"units":["block"],"blocks_json":"[]"},{"units":["block"],"blocks_json":'[{"id":"a","start":"09:00","end":"09:00"}]'},
    {"units":["block"],"blocks_json":'[{"id":"a","start":"09:00","end":"10:00"},{"id":"a","start":"10:00","end":"11:00"}]'},
])
def test_invalid_modes_or_blocks_roll_back_opt_in(matrix,changes):
    staff,url,payload,data=configure(matrix)
    response=staff.post(url,data=payload|changes)
    assert response.status_code==303
    with SessionLocal() as db:
        r=db.get(Resource,matrix[0])
        assert r.price_rule_mode=="legacy" and not r.online_price_review and r.online_price_review_revision==0 and r.mode=="instant"

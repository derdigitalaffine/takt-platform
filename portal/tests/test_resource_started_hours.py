import json
import pytest
from app import resources as rs, resource_price_rules as rules, res_view
from app.db import Resource, ResourceExtra, ResourceUnit, SessionLocal
from test_resources import make_resource,day,slug_of,module_on
from test_resource_price_rules import matrix,session,_native_request_setup
from conftest import client,csrf_of


def test_started_hour_is_opt_in_for_legacy_and_extra_rounding():
    rid=make_resource("Fiktiver Stundenraum",units="hour",mode="request",price_hour=1000,slot_minutes=15,min_minutes=15)
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.extras.append(ResourceExtra(name="Strom",per="hour_up",price_cents=300,mandatory=True))
        db.flush()
        values=rs.FormData(mode="hour",date=day(10).isoformat(),time_from="10:00",time_to="11:15")
        old=rs.quote(db,res,values,staff=True)
        assert [x["cents"] for x in old["lines"]]==[1250,600]
        res.price_hour_started=True
        q=rs.quote(db,res,values,staff=True)
        assert q["ok"] and [x["cents"] for x in q["lines"]]==[2000,600]
        assert q["lines"][0]["qty"]==2
        assert "angefangene" in res_view.public_price_label(res,with_unit=True)
        res.parts.append(ResourceUnit(name="Werkraum",price_hour=800))
        db.flush()
        # With one part explicitly selected, existing legacy semantics normalize to full.
        res.parts.append(ResourceUnit(name="Andere Einheit",price_hour=1000))
        db.flush()
        q=rs.quote(db,res,values|{"units":[str(res.parts[0].id)]},staff=True)
        assert q["ok"] and q["lines"][0]["cents"]==1600


@pytest.mark.parametrize("kind,params,persons",[
    ("tier",{"tiers_json":json.dumps([{"upto":50,"cents":1000}])},51),
    ("tier",{"tiers_json":json.dumps([{"upto":50,"cents":1000},{"upto":50,"cents":500}])},10),
    ("tier",{"tiers_json":"[]"},10),
    ("persons",{"per_n":0},10),
    ("piece",{"min_cents":2000,"max_cents":1000},10),
])
def test_exact_rule_quote_blocks_invalid_extra_instead_of_fallback(matrix,kind,params,persons):
    _native_request_setup(matrix)
    staff,url,data=session(matrix)
    assert staff.post(url,data=data|{"usage":"Zuschlagsfall"}).status_code==303
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.mode="request";res.max_advance_days=5000
        res.extras.append(ResourceExtra(name="Fiktiver Zuschlag",per=kind,price_cents=100,mandatory=True,**params))
        db.flush()
        vals={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Zuschlagsfall","am":"2035-09-10","persons":str(persons)}
        with pytest.raises(ValueError,match="Zusatzleistung"):
            rules.quote_rule_booking(db,res,vals)


@pytest.mark.parametrize("text",["bis 50: 20; bis 50: 30","bis 0: 20","bis 50: 20 und falsch",
                                      "bis 100001: 20","bis 50: 999999999","nichts"])
def test_strict_staff_tiers_reject_ambiguous_values(text):
    with pytest.raises(ValueError):
        rs.strict_tiers_input(text)


def test_strict_staff_tier_editor_accepts_explicit_unbounded_band():
    assert rs.strict_tiers_input("bis 50: 20; darüber: 25,50")==[{"upto":50,"cents":2000},{"upto":0,"cents":2550}]

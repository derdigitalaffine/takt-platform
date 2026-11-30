from datetime import date
from app import kita_be as be, kita_be_overview as ov
from app.routes_kita_be import comparison_back

def fixture():
    data={c:{} for c in be.COLLECTIONS}
    data["kitas"]={"a":{"name":"Kita A","ort":"12345 Ort","gesamtstatus":"Genehmigt","beGueltigBis":"2027-10-01","org_path":"Fachbereich A","org_active":True},
                   "b":{"name":"Kita B","antragZiel":"2026-10-01","gesamtstatus":"Noch nicht beantragt","org_active":False}}
    data["testate"]["a__schutzkonzept"]={"kita":"a","typ":"schutzkonzept","status":"Nicht erforderlich"}
    data["testate"]["a__konzeption"]={"kita":"a","typ":"konzeption","status":"Liegt vor"}
    today=date(2026,11,30)
    items,matrix=be.dashboard(data,today)
    return ov.build(data,items,matrix,today)

def test_separate_procedure_completeness_and_deadline():
    rows,summary=fixture()
    a,b=rows
    assert a["stage"]["label"]=="Genehmigt" and a["recorded"]==2 and a["missing"]==7
    assert a["cells"]["schutzkonzept"]["category"]=="na"
    assert a["cells"]["bauaufsicht"]["category"]=="missing" and not a["critical"]
    assert b["critical"] and b["recorded"]==0
    assert b["cells"]["bauaufsicht"]["state"]["color"]=="danger"
    assert summary["missing"]==2 and summary["danger"]==1
    assert [r["id"] for r in ov.filter_rows(rows)]==["b","a"]

def test_filters_and_safe_return():
    rows,_=fixture()
    assert [r["id"] for r in ov.filter_rows(rows,q="fachbereich a")]==["a"]
    assert [r["id"] for r in ov.filter_rows(rows,typ="schutzkonzept",cell_status="na")]==["a"]
    assert [r["id"] for r in ov.filter_rows(rows,typ="bauaufsicht",cell_status="danger")]==["b"]
    assert [r["id"] for r in ov.filter_rows(rows,risk="inactive")]==["b"]
    assert comparison_back("/kita-betriebserlaubnisse?tab=einrichtungen&risk=missing")
    assert not comparison_back("//evil.example/kita-betriebserlaubnisse?tab=einrichtungen")


def test_render_comparison_and_organization_picker(db):
    import json
    from app.db import Organization, get_settings
    from app.kita_be_models import KitaRecord, KitaOrgLink
    from conftest import login, settings
    old=get_settings(db)
    settings(module_kita_be="1")
    node=Organization(name="Regression Kita Matrix",kind="kita",active=True)
    unused=Organization(name="Regression Kita Auswahl",kind="kita",active=True)
    db.add_all([node,unused]);db.flush()
    facility=KitaRecord(collection="kitas",key="regression-matrix",payload=json.dumps({"name":"old","gesamtstatus":"Genehmigt"}))
    db.add(facility);db.flush()
    link=KitaOrgLink(kita_key=facility.key,org_id=node.id)
    db.add(link);db.commit()
    try:
        c=login("admin@example.org","admin-passwort-123")
        for view in ("matrix","detail","compare"):
            r=c.get("/kita-betriebserlaubnisse?tab=einrichtungen&matrix_view="+view)
            assert r.status_code==200
            assert "Regression Kita Matrix" in r.text and "Nicht erfasst" in r.text
        r=c.get("/kita-betriebserlaubnisse?kita=regression-matrix")
        assert r.status_code==200 and "Einrichtungsakte" in r.text
        assert 'id="kita-erlaubnis"' in r.text and 'id="kita-anpassung"' in r.text
        assert 'data-kita-tip' in r.text and 'fa-fire-extinguisher' in r.text
        for typ in be.TESTATE:
            assert f'id="testat-{typ}"' in r.text
            assert f'/mail/testate/regression-matrix__{typ}' in r.text
        r=c.get("/kita-betriebserlaubnisse/edit/kitas/neu?org_id="+str(unused.id))
        assert r.status_code==200 and "Regression Kita Auswahl" in r.text
        assert 'name="org_id"' in r.text
        r=c.get("/admin/organization?unit="+str(node.id))
        assert r.status_code==200 and "Kita-Fachakte öffnen" in r.text
    finally:
        db.rollback()
        db.delete(link);db.flush();db.delete(facility);db.flush()
        db.delete(node);db.delete(unused);db.commit()
        settings(module_kita_be=old.get("module_kita_be","0"))

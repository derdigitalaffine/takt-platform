"""Read-only portfolio view. Procedural status, deadline and completeness are separate."""
from datetime import date
from collections import Counter
from . import kita_be as be

STAGES = {"Genehmigt": "success", "Beanstandet": "danger", "Eingereicht": "info",
          "Wird geprüft": "info", "Noch nicht beantragt": "secondary"}
AGENCIES = {"Genehmigt": "success", "Abgelehnt": "danger", "In Bearbeitung": "info", "Offen": "warning"}
SHORT_LABELS = {"schutzkonzept": "Schutzkonzept", "konzeption": "Konzeption",
                "massnahmenplan": "Maßnahmenplan", "bauzeichnung": "Bauzeichnung",
                "bauaufsicht": "Bauaufsicht", "brandschutz": "Brandschutz",
                "lebensmittel": "Lebensmittel-überwachung", "gesundheitsamt": "Gesundheitsamt", "unfallkasse": "Unfallkasse"}
FILTERS = {"": "Alle Einrichtungen", "danger": "Kritische Fristen / Beanstandungen",
           "warning": "Handlungsbedarf", "info": "In Klärung",
           "missing": "Nicht erfasste Testate", "complete": "Alle Testate erfasst",
           "inactive": "Inaktive Organisationseinheiten", "unassigned": "Handlungsbedarf ohne Aufgabe"}
TESTAT_FILTERS = {"": "Alle Zustände", "danger": "Rot · kritisch", "warning": "Gelb · handeln",
                 "info": "Blau · in Klärung", "success": "Grün · liegt vor / gültig",
                 "missing": "Nicht erfasst", "na": "Nicht erforderlich"}
SORTS = {"priority": "Dringlichkeit", "name": "Einrichtungsname", "place": "Ort",
         "organization": "Organisationspfad", "deadline": "Älteste / nächste offene Frist", "completeness": "Wenigste erfasste Testate"}
VIEWS = {"matrix": "Kompakt", "detail": "Mit Details", "compare": "Testate vergleichen"}
ICONS = {"danger": "fa-circle-exclamation", "warning": "fa-clock", "info": "fa-hourglass-half",
         "success": "fa-circle-check", "secondary": "fa-circle-minus"}


def permit(k, today, lead):
    """Missing dates do not imply indefinite approval."""
    end = be.day(k.get("beGueltigBis"))
    start = be.day(k.get("beGueltigAb"))
    target = be.day(k.get("antragZiel"))
    if start and end and start > end:
        return be.state("danger", "Datumsangaben prüfen", end)
    if start and start > today:
        return be.state("info", "Gültig ab", start)
    if end:
        return be.testat({"status": "Liegt vor", "gueltigBis": end.isoformat(), "neuBeantragt": k.get("beNeuBeantragt")}, today, lead)
    if target and k.get("gesamtstatus") != "Genehmigt":
        if target < today:
            if k.get("gesamtstatus") in {"Eingereicht", "Wird geprüft"}:
                return be.state("info", "Antragsziel (Verfahren läuft)", target)
            return be.state("danger", "Antragsziel überschritten", target)
        return be.state("warning" if target <= be.months(today, lead) else "info", "Antrag geplant", target)
    return be.state("secondary", "Kein Ablaufdatum erfasst")


def build(data, items, matrix, today, tasks_by_item=None, tasks_on=False):
    tasks_by_item = tasks_by_item or {}
    lead = int(data["config"].get("settings", {}).get("vorlaufTestate", 6))
    rows, summary, grouped, active_by_facility = [], Counter(), {}, Counter()
    for item in items:
        grouped.setdefault(item["kita"], []).append(item)
    def active_tasks(kind, key):
        return [t for t in tasks_by_item.get((kind,key), []) if t.status not in {"done","cancelled"} and not t.archived_at]
    for tasks in tasks_by_item.values():
        for task in tasks:
            if task.status not in {"done","cancelled"} and not task.archived_at:
                active_by_facility[task.source_id] += 1
    for kid, k in data["kitas"].items():
        cells, counts = {}, Counter()
        for typ, label in be.TESTATE.items():
            key = kid + "__" + typ
            d = data["testate"].get(key, {})
            s = matrix[kid][typ]
            recorded = bool(d.get("status") and d.get("status") != "Nicht erfasst")
            category = "missing" if not recorded else "na" if d.get("status") == "Nicht erforderlich" else s["color"]
            counts[category] += 1
            date_label = ""
            if s.get("due"):
                date_label = ("Nachreichen bis" if d.get("nachreichenBis") and s["due"] == be.day(d.get("nachreichenBis")) and d.get("status") != "Liegt vor"
                              else "Antragsziel" if not recorded else "Gültig bis")
            cells[typ] = {"key": key, "label": label, "state": s, "category": category, "recorded": recorded,
                          "raw_status": d.get("status") or "Nicht erfasst", "issued": be.day(d.get("ausgestellt")),
                          "valid_until": be.day(d.get("gueltigBis")), "requested": be.day(d.get("neuBeantragt") or d.get("anfrageAm")),
                          "date_label": date_label, "asset": d.get("assetId"), "asset_name": d.get("assetName") or "Nachweis",
                          "history_count": len(d.get("historie") or []), "tasks": active_tasks("testate",key), "note": d.get("bemerkung") or ""}
        issues = grouped.get(kid, [])
        issue_counts = Counter(i["color"] for i in issues)
        p = permit(k,today,lead)
        stage = k.get("gesamtstatus") or "Nicht erfasst"
        agencies = [{"key": f, "label": l, "value": k.get(f) or "Nicht erfasst", "color": AGENCIES.get(k.get(f),"secondary")}
                    for f,l in (("tr","Träger"),("ja","Jugendamt"),("lja","Landesjugendamt"))]
        rejected = stage == "Beanstandet" or any(a["value"] == "Abgelehnt" for a in agencies)
        critical = bool(issue_counts["danger"] or p["color"] == "danger" or rejected)
        attention = bool(issue_counts["warning"] or p["color"] == "warning")
        clarifying = bool(issue_counts["info"] or p["color"] == "info" or stage in {"Eingereicht","Wird geprüft"})
        from .kita_be_tasks import annual_matches
        def assigned(i):
            tasks=active_tasks(i["kind"],i["key"])
            if i["kind"]=="anpassung" and i["due"]:
                tasks=[t for t in tasks if annual_matches(t,i["key"],i["due"].year)]
            return bool(tasks)
        unassigned = sum(1 for i in issues if i["color"] in {"danger","warning"} and not assigned(i)) if tasks_on else 0
        deadlines = [i["due"] for i in issues if i.get("due") and i["color"] in {"danger","warning","info"}]
        if p["due"] and p["color"] in {"danger","warning"}:
            deadlines.append(p["due"])
        recorded_count = len(cells) - counts["missing"]
        row = dict(id=kid,name=k["name"],place=k.get("ort") or "",number=k.get("nr") or "",
                   reference=k.get("aktenzeichen") or "",carrier=k.get("traeger") or "",
                   org_id=k.get("org_id"),org_path=k.get("org_path") or "",org_active=k.get("org_active",True),org_view=k.get("org_view",False),
                   stage=be.state(STAGES.get(stage,"secondary"),stage),agencies=agencies,permit=p,
                   permit_until=be.day(k.get("beGueltigBis")),permit_from=be.day(k.get("beGueltigAb")),target=be.day(k.get("antragZiel")),
                   cells=cells,counts=dict(counts),recorded=recorded_count,total=len(cells),missing=counts["missing"],
                   critical=critical,attention=attention,clarifying=clarifying,issue_counts=dict(issue_counts),
                   unassigned=unassigned,next_due=min(deadlines,default=None),active_task_count=active_by_facility[kid],
                   search=" ".join(str(k.get(f) or "") for f in ("name","ort","nr","aktenzeichen","traeger","strasse","org_path")).casefold())
        rows.append(row)
        summary.update({"facilities":1,"danger":int(critical),"warning":int(attention),"info":int(clarifying),
                        "missing":int(bool(row["missing"])),"complete":int(not row["missing"]),"missing_cells":row["missing"],
                        "inactive":int(not row["org_active"]),"unassigned":int(bool(unassigned))})
    return rows,dict(summary)


def filter_rows(rows,q="",risk="",typ="",cell_status="",sort="priority"):
    words=q.casefold().split()[:12]
    def match(r):
        if any(w not in r["search"] for w in words):
            return False
        conditions={"danger":r["critical"],"warning":r["attention"],"info":r["clarifying"],"missing":r["missing"]>0,
                    "complete":r["missing"]==0,"inactive":not r["org_active"],"unassigned":r["unassigned"]>0}
        if risk and not conditions.get(risk,True):
            return False
        cells=[r["cells"][typ]] if typ in r["cells"] else r["cells"].values()
        return not cell_status or any(c["category"]==cell_status or (cell_status in {"danger","warning","info","success"} and c["state"]["color"]==cell_status) for c in cells)
    def order(r):
        name=r["name"].casefold()
        if sort=="name": return (name,r["id"])
        if sort=="place": return (r["place"].casefold(),name,r["id"])
        if sort=="organization": return (r["org_path"].casefold(),name,r["id"])
        if sort=="deadline": return (r["next_due"] or date.max,name,r["id"])
        if sort=="completeness": return (r["recorded"],name,r["id"])
        return (not r["critical"],not r["attention"],not r["clarifying"],r["next_due"] or date.max,-r["missing"],name,r["id"])
    return sorted((r for r in rows if match(r)),key=order)

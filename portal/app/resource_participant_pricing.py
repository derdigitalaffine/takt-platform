"""Source-backed participant quantities, eligibility and minimum monetary fees.

Occupancy is always the total number of humans. Price-counted participants
and explicitly free categories are distinct; no hidden inferred counts.
"""
from .resource_input_errors import ResourceInputError
import re


ROWS=8
BOUND_ROWS=4
MINIMUM_KEYS={"event_minimum_amount","event_minimum_variant","event_minimum_locator","event_minimum_zero"}
PERSON_KEYS={"person_all_exempt_free","supervised_category","supervisor_category","supervision_ratio","supervision_locator"}|{
    f"participant_rule_{k}_{i}" for i in range(1,ROWS+1) for k in ("key","label","mode","amount","locator")
}|{f"person_bound_{k}_{i}" for i in range(1,BOUND_ROWS+1) for k in ("variant","basis","min","max","locator")}


def minimum_from_form(data):
    from . import resource_rule_policies as p
    if not any(data.get(k) for k in MINIMUM_KEYS):return None
    zero=data.get("event_minimum_zero")
    if zero not in ("yes","no"):raise ValueError("Bitte ausdrücklich festlegen, ob der Mindestbetrag auch ohne berechnete Personen anfällt.")
    return {"amount_cents":p.cents(data.get("event_minimum_amount","")),
            "variant":data.get("event_minimum_variant"),"source_locator":data.get("event_minimum_locator",""),
            "apply_zero":zero=="yes"}


def canonical_minimum(base,policy):
    from . import resource_rule_policies as p
    if (type(policy) is not dict or set(policy)!={"amount_cents","variant","source_locator","apply_zero"}
        or type(policy["amount_cents"]) is not int or not 1<=policy["amount_cents"]<=p.MAX_CENTS
        or type(policy["apply_zero"]) is not bool or base.get("kind")!="event" or base.get("method")=="event_ticket_actual"
        or policy["variant"] not in (("all","flat","person") if base.get("method")=="event_choice" else ("all",))):
        raise ValueError("Bitte einen belegten positiven Mindestbetrag für die passende Veranstaltungspreisvariante angeben.")
    return dict(policy,source_locator=p.locator(policy["source_locator"]))


def apply_minimum(policy,component):
    minimum=policy.get("event_minimum")
    if not minimum:return component
    if minimum["variant"]!="all" and minimum["variant"]!=component.get("price_choice"):
        return component
    base=component["cents"]
    applied=max(0,minimum["amount_cents"]-base) if base>0 or minimum["apply_zero"] else 0
    return component|{"cents":base+applied,"base_cents":base,"minimum_adjustment":applied,"minimum_rule":minimum}


def _integer(raw,optional=False):
    if optional and raw in ("",None):return None
    if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{1,6}",raw.strip()) or int(raw)>100000:
        raise ValueError("Bitte eine gültige Personenzahl angeben (auch 0 ausdrücklich).")
    return int(raw)


def participants_from_form(data):
    from . import resource_rule_policies as p
    if not any(data.get(k) for k in PERSON_KEYS):return None
    cats=[]
    for i in range(1,ROWS+1):
        raw={k:str(data.get(f"participant_rule_{k}_{i}") or "").strip() for k in ("key","label","mode","amount","locator")}
        if not any(raw.values()):continue
        cats.append({"key":raw["key"],"label":raw["label"],"mode":raw["mode"],
                     "amount_cents":p.cents(raw["amount"]) if raw["amount"] else None,"source_locator":raw["locator"]})
    bounds=[]
    for i in range(1,BOUND_ROWS+1):
        raw={k:str(data.get(f"person_bound_{k}_{i}") or "").strip() for k in ("variant","basis","min","max","locator")}
        if not any(raw.values()):continue
        bounds.append({"variant":raw["variant"],"basis":raw["basis"],"min":_integer(raw["min"],True),
                     "max":_integer(raw["max"],True),"source_locator":raw["locator"]})
    supervision=None
    raw={k:str(data.get(k) or "").strip() for k in ("supervised_category","supervisor_category","supervision_ratio","supervision_locator")}
    if any(raw.values()):
        supervision={"supervised":raw["supervised_category"],"supervisor":raw["supervisor_category"],
                     "max_per_supervisor":_integer(raw["supervision_ratio"]),"source_locator":raw["supervision_locator"]}
    free=data.get("person_all_exempt_free") or ""
    if cats and free not in ("yes","no"):raise ValueError("Bitte die ausdrücklich geregelte Behandlung ausschließlich befreiter Teilnehmender angeben.")
    if not cats and free:raise ValueError("Die Regel zu ausschließlich befreiten Personen benötigt Teilnehmerkategorien.")
    return {"categories":cats,"bounds":bounds,"supervision":supervision,"all_exempt_free":free=="yes"}


def canonical_participants(base,policy):
    from . import resource_rule_policies as p
    if (type(policy) is not dict or set(policy)!={"categories","bounds","supervision","all_exempt_free"}
        or type(policy["categories"]) is not list or type(policy["bounds"]) is not list
        or len(policy["categories"])>ROWS or len(policy["bounds"])>BOUND_ROWS
        or type(policy["all_exempt_free"]) is not bool):
        raise ValueError("Unvollständige Teilnehmerregel.")
    cats=[];keys=set();labels=set()
    event=base.get("kind")=="event"
    method=base.get("method")
    for row in policy["categories"]:
        if (type(row) is not dict or set(row)!={"key","label","mode","amount_cents","source_locator"}
            or not isinstance(row["key"],str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,29}",row["key"])
            or row["key"] in keys or row["mode"] not in ("counted","exempt","rate")):
            raise ValueError("Bitte eindeutige Teilnehmerkategorien mit konkretem Preisstatus angeben.")
        label=p.decision_text(row["label"],100,"Kategoriebezeichnung")
        if label.casefold() in labels:raise ValueError("Teilnehmerkategorien brauchen eindeutige Bezeichnungen.")
        amount=row["amount_cents"]
        if row["mode"]=="rate":
            if (not event or not (method=="event_person" or method=="event_choice" and not base["group_size"])
                or type(amount) is not int or not 1<=amount<=p.MAX_CENTS):
                raise ValueError("Ein individueller Kategoriepreis ist nur bei einem ausdrücklich personenbezogenen Veranstaltungstarif zulässig.")
        elif amount is not None:raise ValueError("Beträge nur bei einem eigenen Kategoriepreis eingeben.")
        keys.add(row["key"]);labels.add(label.casefold())
        cats.append(dict(row,label=label,source_locator=p.locator(row["source_locator"])))
    if cats and base.get("kind")=="individual":raise ValueError("Teilnehmerkategorien bei individuellen Preisangeboten müssen gesondert geprüft werden.")
    if cats and method=="event_ticket_actual":raise ValueError("Für tatsächliche Eintrittspreise werden Freikarten und Preisgruppen in der späteren Festsetzung erfasst.")
    if policy["all_exempt_free"] and not cats:raise ValueError("Eine Befreiungsregel benötigt konkrete Kategorien.")
    bounds=[];seen=set()
    for row in policy["bounds"]:
        if (type(row) is not dict or set(row)!={"variant","basis","min","max","source_locator"}
            or row["variant"] not in (("all","flat","person") if method=="event_choice" else ("all",))
            or row["basis"] not in {"total",*({"counted","paid"} if cats else set()),*("category:"+k for k in keys)}
            or (row["variant"],row["basis"]) in seen
            or row["min"] is None and row["max"] is None
            or any(v is not None and (type(v) is not int or not 0<=v<=100000) for v in (row["min"],row["max"]))
            or row["min"] is not None and row["max"] is not None and row["min"]>row["max"]):
            raise ValueError("Bitte widerspruchsfreie, belegte Personen-/Kategoriegrenzen angeben.")
        seen.add((row["variant"],row["basis"]))
        bounds.append(dict(row,source_locator=p.locator(row["source_locator"])))
    sup=policy["supervision"]
    if sup is not None:
        if (type(sup) is not dict or set(sup)!={"supervised","supervisor","max_per_supervisor","source_locator"}
           or sup["supervised"] not in keys or sup["supervisor"] not in keys or sup["supervised"]==sup["supervisor"]
           or type(sup["max_per_supervisor"]) is not int or not 1<=sup["max_per_supervisor"]<=100000):
            raise ValueError("Bitte eine belegte Aufsichtsrelation zwischen zwei Kategorien angeben.")
        sup=dict(sup,source_locator=p.locator(sup["source_locator"]))
    if not cats and not bounds and not sup:raise ValueError("Die Teilnehmerregel enthält keine Angaben.")
    return {"categories":cats,"bounds":bounds,"supervision":sup,"all_exempt_free":policy["all_exempt_free"]}


def prefix(rule):
    kind="bundle" if hasattr(rule,"bundle_id") else "rule"
    return f"participant_{kind}_{rule.id}_"


def values_from(data):
    return {str(k):str(v) for k,v in data.items() if isinstance(k,str) and k.startswith("participant_") and str(v).strip()}


def checked(policy,rule,raw,persons_raw,price_choice):
    provided=values_from(raw or {})
    if not policy:
        if provided:raise ResourceInputError("Für diese Preisregel sind keine Teilnehmerkategorien vorgesehen.")
        return None
    cats=policy["categories"]
    fields={prefix(rule)+row["key"]:row for row in cats}
    if set(provided)!=set(fields):
        raise ResourceInputError("Bitte für jede erforderliche Teilnehmerkategorie die Anzahl einschließlich null angeben; keine fremden Kategorien.")
    counts={row["key"]:_integer(provided[field]) for field,row in fields.items()}
    if cats:
        total=sum(counts.values())
        if not 1<=total<=100000:raise ResourceInputError("Bitte eine gültige Gesamtpersonenzahl erfassen.")
        if persons_raw not in (None,"") and _integer(str(persons_raw))!=total:
            raise ResourceInputError("Die Gesamtpersonenzahl stimmt nicht mit den angegebenen Teilnehmerkategorien überein.")
        counted=sum(counts[c["key"]] for c in cats if c["mode"]=="counted")
        rate_total=sum(counts[c["key"]]*c["amount_cents"] for c in cats if c["mode"]=="rate")
    else:
        total=_integer(str(persons_raw)) if persons_raw not in ("",None) else None
        if total is None:raise ResourceInputError("Bitte die Gesamtpersonenzahl ausdrücklich angeben.")
        counted=total;rate_total=0
    seen=[]
    for b in policy["bounds"]:
        if b["variant"]!="all" and b["variant"]!=price_choice:continue
        number=total if b["basis"]=="total" else counted if b["basis"]=="counted" else sum(counts[c["key"]] for c in cats if c["mode"] in ("counted","rate")) if b["basis"]=="paid" else counts[b["basis"].split(":",1)[1]]
        if b["min"] is not None and number<b["min"] or b["max"] is not None and number>b["max"]:
            raise ResourceInputError(f'Belegte Teilnehmergrenze nicht eingehalten ({b["source_locator"]}).')
        seen.append(b|{"checked_count":number})
    sup=policy["supervision"]
    if sup and counts[sup["supervised"]]>counts[sup["supervisor"]]*sup["max_per_supervisor"]:
        raise ResourceInputError(f'Belegte Aufsichtsrelation nicht eingehalten ({sup["source_locator"]}).')
    return {"policy":policy,"total":total,"counted":counted,"category_rates_cents":rate_total,
            "all_exempt":bool(cats and total>0 and all(counts[c["key"]]==0 for c in cats if c["mode"]!="exempt")),
            "counts":[c|{"count":counts[c["key"]],"field":prefix(rule)+c["key"]} for c in cats],
            "checked_bounds":seen,"values":{field:str(counts[row["key"]]) for field,row in fields.items()}}

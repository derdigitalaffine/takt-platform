"""Lossless validation of editor submissions; no partial saves of invalid rows."""
import json
from datetime import date,time,datetime
from . import polls

def poll_rows(raw):
    try: rows=json.loads(raw or "[]")
    except (ValueError,TypeError):return [],["Terminvorschläge konnten nicht gelesen werden."]
    if not isinstance(rows,list):return [],["Terminvorschläge konnten nicht gelesen werden."]
    clean=[];errors=[];seen=set()
    if len(rows)>polls.MAX_OPTIONS:errors.append("Höchstens 200 Terminvorschläge sind zulässig. Bitte überzählige Einträge entfernen.")
    for i,r in enumerate(rows,1):
        if not isinstance(r,dict):
            errors.append(f"Termin {i}: ungültiger Eintrag.");continue
        row={k:str(r.get(k) or "")[:120] for k in ("date","start","end","note")}
        clean.append(row)
        try:
            day=date.fromisoformat(row["date"])
            start=time.fromisoformat(row["start"]) if row["start"] else None
            end=time.fromisoformat(row["end"]) if row["end"] else None
            if (start and start.tzinfo) or (end and end.tzinfo):raise ValueError()
        except ValueError:
            errors.append(f"Termin {i}: Datum oder Uhrzeit ungültig.");continue
        if end and (not start or end<=start):
            errors.append(f"Termin {i}: Das Ende muss nach dem Beginn liegen.")
        key=(day,start,end)
        if key in seen:errors.append(f"Termin {i}: doppelter Terminvorschlag.")
        seen.add(key)
    if not rows:errors.append("Bitte mindestens einen Terminvorschlag anlegen.")
    return clean,errors

def date_error(value,label):
    if not value:return ""
    try:
        d=datetime.fromisoformat(value)
        if d.tzinfo:raise ValueError()
    except (ValueError,TypeError):return label+": Bitte ein gültiges Datum mit Uhrzeit eingeben."
    return ""

def poll_errors(data):
    rows,errors=poll_rows(str(data.get("options_json","")))
    duration=str(data.get("duration","60"))
    if not duration.isdigit() or not 5<=int(duration)<=1440:errors.append("Dauer: Bitte 5 bis 1440 Minuten angeben.")
    limit=str(data.get("max_per_option","")).strip()
    if limit and (not limit.isdigit() or not 1<=int(limit)<=100000):errors.append("Plätze je Termin: Bitte eine positive ganze Zahl bis 100.000 eingeben.")
    err=date_error(data.get("expires_at"),"Abstimmen bis")
    if err:errors.append(err)
    return rows,errors

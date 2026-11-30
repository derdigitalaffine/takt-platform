"""Read-only workflow helpers: safe return URLs, exact source anchors and document inventory."""
from urllib.parse import urlsplit, parse_qsl, urlencode, quote
from sqlalchemy import select, func
from . import kita_be as be

ROOT="/kita-betriebserlaubnisse"
TABS={"start","einrichtungen","aufgaben","schulungen","dokumente","kontakte"}
QUERY={"tab","kita","filter_kita","kind","level","assignee","q","risk","testat_type","cell_status","matrix_sort","matrix_view","task_state","doc_state"}
SECTIONS={"kita-erlaubnis","kita-fristen","kita-anpassung","kita-testate","kita-auflagen","kita-schulungen"}

def safe_back(value, allow_origin=True):
    """Only allow GET views of this module; never arbitrary paths or actions."""
    raw=str(value or "")
    if len(raw)>2048 or any(ord(c)<32 or c=="\\" for c in raw):
        return ""
    try:
        p=urlsplit(raw)
        if p.scheme or p.netloc or p.path!=ROOT or not raw.startswith(ROOT):
            return ""
        args=parse_qsl(p.query,keep_blank_values=False,max_num_fields=24)
    except ValueError:
        return ""
    if any((k not in QUERY and not (k=="back" and allow_origin)) or len(v)>(2048 if k=="back" else 200) or any(ord(c)<32 for c in v) for k,v in args) or len({k for k,v in args})!=len(args):
        return ""
    values=dict(args)
    if values.get("tab","start") not in TABS:
        return ""
    if "back" in values:
        origin=safe_back(values["back"],allow_origin=False)
        if not origin or not values.get("kita") or values.get("tab","start")!="start" or dict(parse_qsl(urlsplit(origin).query)).get("kita"):
            return ""
        args=[(k,origin if k=="back" else v) for k,v in args]
    anchor=p.fragment
    if anchor and anchor not in SECTIONS and not any(anchor.startswith(prefix) and be.ID_RE.fullmatch(anchor[len(prefix):]) for prefix in ("testat-","auflage-","schulung-","task-")):
        return ""
    return ROOT+("?" + urlencode(args) if args else "")+("#"+anchor if anchor else "")

def facility_href(kid,collection="",key=""):
    if not kid:
        return ROOT+"?tab=dokumente"
    anchor={"kitas":"kita-erlaubnis","anpassung":"kita-anpassung","auflagen":"kita-auflagen","schulungen":"kita-schulungen"}.get(collection,"")
    if collection=="testate":
        typ=key.rsplit("__",1)[-1]
        anchor="testat-"+typ if typ in be.TESTATE else "kita-testate"
    if collection in ("auflagen","schulungen") and be.ID_RE.fullmatch(key or ""):
        anchor=("auflage-" if collection=="auflagen" else "schulung-")+key
    return ROOT+"?kita="+quote(kid,safe="")+("#"+anchor if anchor else "")

def context_back(back,kid,collection="",key=""):
    back=safe_back(back)
    if not back:
        return facility_href(kid,collection,key) if kid else ""
    p=urlsplit(back)
    values=dict(parse_qsl(p.query))
    if kid and values.get("kita")==kid and values.get("tab","start")=="start":
        anchor=urlsplit(facility_href(kid,collection,key)).fragment
        return p.path+("?" + p.query if p.query else "")+("#"+anchor if anchor else "")
    return back

def action_href(url,back=""):
    back=safe_back(back)
    return url+(("&" if "?" in url else "?")+urlencode({"back":back}) if back else "")

def document_inventory(db,data,dms_on=True):
    """One row per asset, including deleted sources and missing or pending files.
    Select lengths/metadata only: never load legacy binary contents for listing.
    """
    from .db import DmsRecord,DmsFile,DmsArea
    from .kita_be_models import KitaDocument,KitaDmsLink
    from . import dms
    rows={}
    for c in ("testate","auflagen","schulungen"):
        for key,d in data[c].items():
            for old,version in [(False,d)]+[(True,h) for h in d.get("historie",[]) or [] if isinstance(h,dict)]:
                aid=version.get("assetId")
                if not aid: continue
                title=be.TESTATE.get(d.get("typ")) if c=="testate" else (d.get("text") if c=="auflagen" else d.get("bezeichnung") or be.SCHULUNGEN.get(d.get("typ"),("Schulung",0))[0])
                ref=dict(kid=d.get("kita",""),collection=c,key=key,title=title or "Nachweis",historical=old)
                row=rows.setdefault(aid,dict(id=aid,name=version.get("assetName") or "Nachweis",refs=[]))
                row["refs"].append(ref)
    query=select(KitaDocument.id,KitaDocument.name,func.length(KitaDocument.content),KitaDmsLink.kita_id,KitaDmsLink.collection,KitaDmsLink.item_key,DmsFile.id,DmsFile.record_id,DmsFile.file,DmsRecord.kind,DmsRecord.ref_no,DmsArea.name,DmsArea.system_key,KitaDmsLink.asset_id).select_from(KitaDocument).outerjoin(KitaDmsLink,KitaDmsLink.asset_id==KitaDocument.id).outerjoin(DmsFile,DmsFile.id==KitaDmsLink.file_id).outerjoin(DmsRecord,DmsRecord.id==DmsFile.record_id).outerjoin(DmsArea,DmsArea.id==DmsRecord.area_id)
    for aid,name,size,kid,c,key,fid,rid,stored,kind,ref,area,system_key,linked_asset in db.execute(query):
        row=rows.setdefault(aid,dict(id=aid,name=name,refs=[]))
        row["name"]=name
        row.update(legacy_size=size or 0,record_id=rid if kind=="kita_be" else None,ref_no=ref or "",area=area or "",unsorted=system_key==dms.UNSORTED)
        if not row["refs"] and kid:
            row["refs"].append(dict(kid=kid,collection=c,key=key,title="Aufbewahrter Nachweis",historical=True))
        if fid and kind=="kita_be" and stored:
            try: exists=(dms.files_dir(rid)/stored).is_file()
            except OSError: exists=False
            row["state"]="linked" if exists else "missing"
        else:
            row["state"]="pending" if size and not linked_asset else "missing"
    for row in rows.values():
        row.setdefault("state","missing")
        row["kids"]=sorted({r["kid"] for r in row["refs"] if r["kid"]})
        row["facility_names"]=[data["kitas"].get(k,{}).get("name","Nicht mehr zugeordnete Einrichtung") for k in row["kids"]]
        row["search"]=" ".join([row["name"],row.get("ref_no",""),*row["facility_names"],*(r["title"] for r in row["refs"])]).casefold()
        row["can_open"]=(row["state"]=="linked" and dms_on) or row["state"]=="pending"
    return sorted(rows.values(),key=lambda r:(r["state"]=="linked",r["name"].casefold(),r["id"]))

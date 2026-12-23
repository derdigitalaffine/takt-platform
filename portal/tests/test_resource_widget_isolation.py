"""Compatibility seam for the separate signed-widget draft, no widget duplication."""
import asyncio
import json
from urllib.parse import urlencode
from starlette.requests import Request
from app import res_clubs,routes_resources_public
from app.db import ResourceClub,User,SessionLocal
from sqlalchemy import select
from test_resource_price_rules import matrix
from test_resource_annual_quota import quota_setup,grant
from test_resource_deferred_actual import cleanup_actual_payments


def make_request(path,cookie,data=None,widget=False):
    body=urlencode(data or {}).encode()
    async def receive():
        return {"type":"http.request","body":body,"more_body":False}
    headers=[(b"cookie",f"{res_clubs.COOKIE}={cookie}".encode()),(b"content-type",b"application/x-www-form-urlencoded")]
    return Request({"type":"http","method":"POST","path":path,"raw_path":path.encode(),"headers":headers,
        "scheme":"https","server":("portal.example.org",443),"client":("127.0.0.1",43210),"query_string":b"",
        "session":{},"state":{"resource_widget":{"ids":[1]}} if widget else {}},receive)


def test_widget_does_not_inherit_valid_club_cookie_or_free_quota(matrix,quota_setup):
    staff,url,selection,rule,ids=quota_setup
    rid,slug=matrix[:2];grant(staff,rid,ids[0])
    with SessionLocal() as db:
        club=db.get(ResourceClub,ids[0]);cookie=res_clubs._signer.dumps({"id":club.id,"g":club.login_gen or 0})
        normal=make_request(f"/r/{slug}/quote",cookie,selection)
        assert res_clubs.current(normal,db) is club
        embedded=make_request(f"/r-embed/widget/{slug}/quote",cookie,selection,widget=True)
        assert res_clubs.current(embedded,db) is None
        # The legacy separate widget draft delegates internally to this quote
        # handler after its own token verification. The rule engine must not
        # use the club cookie that the browser happened to include.
        direct=make_request(f"/r/{slug}/quote",cookie,selection,widget=True)
        response=asyncio.run(routes_resources_public.resource_quote(direct,slug,db))
        payload=json.loads(response.body)
        assert response.status_code==422 and not payload["waitlist"] and any("Vereinskonto" in e for e in payload["errors"])
        admin=db.scalar(select(User).where(User.email=="admin@example.org"))
        forged=make_request(f"/r/{slug}/quote",cookie,selection,widget=True)
        forged.scope["session"]["uid"]=admin.id;forged.scope["query_string"]=b"staff=1"
        assert asyncio.run(routes_resources_public.resource_quote(forged,slug,db)).status_code==422
        token_attempt=make_request(f"/r/{slug}/quote",cookie,selection|{"wait_token":"fake"},widget=True)
        blocked=asyncio.run(routes_resources_public.resource_quote(token_attempt,slug,db))
        assert blocked.status_code==422 and "Wartelistenangebote" in json.loads(blocked.body)["errors"][0]
        normal_quote=asyncio.run(routes_resources_public.resource_quote(normal,slug,db))
        assert normal_quote.status_code==200 and json.loads(normal_quote.body)["quota_summary"]["available"]==1

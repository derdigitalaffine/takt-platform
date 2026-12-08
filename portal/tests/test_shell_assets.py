"""Static styles get immutable caching only when URL and file content agree."""

import re
from hashlib import sha256

from app import shell_assets
from conftest import client, login


def test_public_common_css_version_has_immutable_cache_and_legacy_urls_revalidate():
    web = client()
    html = web.get("/login")
    assert html.status_code == 200 and html.headers["cache-control"] == "no-store"
    href = re.search(r'href="(/static/app.css\?v=[0-9a-f]{20})"', html.text).group(1)
    style = web.get(href)
    assert style.status_code == 200
    assert href.endswith(sha256(style.content).hexdigest()[:20])
    assert style.headers["cache-control"] == "public, max-age=31536000, immutable"
    cached = web.get(href, headers={"If-None-Match": style.headers["etag"]})
    assert cached.status_code == 304 and "immutable" in cached.headers["cache-control"]
    for path in ["/static/app.css", "/static/app.css?v=stale", "/static/does-not-exist.css?v=test"]:
        assert web.get(path).headers["cache-control"] == "no-cache"
    assert web.get("/static/vendor/bootstrap/bootstrap.min.css").headers["cache-control"] == "public, max-age=86400"


def test_authenticated_html_is_not_cached_but_reuses_same_css_url():
    web = login("admin@example.org", "admin-passwort-123")
    page = web.get("/")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert shell_assets.url("app.css") in page.text


def test_changed_file_gets_new_cache_key(tmp_path, monkeypatch):
    style = tmp_path / "app.css"
    style.write_text("body {}")
    monkeypatch.setattr(shell_assets, "_STATIC", tmp_path)
    old = shell_assets.version("app.css")
    style.write_text("body {margin:0}")
    new = shell_assets.version("app.css")
    assert new != old
    assert shell_assets.cache_control("/static/app.css", old, 200) == "no-cache"
    assert shell_assets.cache_control("/static/app.css", new, 200).endswith("immutable")
    assert shell_assets.cache_control("/static/app.css", new, 404) == "no-cache"

import io
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db import Resource, ResourcePhoto, SessionLocal
from conftest import client, csrf_of, login, settings


@pytest.fixture
def uploaded_files(tmp_path, monkeypatch):
    from app import routes_resources, routes_resources_public

    def resource_files(resource_id):
        return tmp_path / str(resource_id)

    monkeypatch.setattr(routes_resources, "files_dir", resource_files)
    monkeypatch.setattr(routes_resources_public, "files_dir", resource_files)
    settings(module_resources="1")
    slug = f"synthetic-file-regression-{uuid4().hex}"
    with SessionLocal() as db:
        resource = Resource(
            name="Synthetic file regression",
            slug=slug,
            active=True,
            public=True,
            mode="instant",
            units="day",
            owner_id=1,
            manager_user_id=1,
        )
        db.add(resource)
        db.commit()
        rid = resource.id
    admin = login("admin@example.org", "admin-passwort-123")
    base = f"/resources/{rid}"
    token = csrf_of(admin.get(base + "/edit").text)
    image = io.BytesIO()
    Image.new("RGB", (81, 52), "#447052").save(image, format="JPEG")
    reply = admin.post(
        base + "/photos",
        data={"csrf": token},
        headers={"Accept": "application/json"},
        files={"photos": ("fixture.jpg", image.getvalue(), "image/jpeg")},
    )
    assert reply.status_code == 200 and reply.json()["added"] == 1
    assert admin.post(
        base + "/terms",
        data={"csrf": token},
        files={"file": ("fixture.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
    ).status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        assert len(res.photos) == 1 and res.terms_file
        photo = res.photos[0]
        pid, folder = photo.id, resource_files(rid)
        paths = {
            "photo": (folder / photo.file, folder / photo.thumb),
            "terms": (folder / res.terms_file,),
        }
    public = f"/r/{slug}"
    reads = {
        "photo": (f"{public}/photo/{pid}", f"{public}/photo/{pid}?s=thumb"),
        "terms": (f"{public}/nutzungsordnung.pdf",),
    }
    return admin, rid, pid, paths, reads, token


def remove(scenario, kind):
    admin, rid, pid, _, _, token = scenario
    base = f"/resources/{rid}"
    if kind == "photo":
        return admin.post(base + f"/photos/{pid}/delete", data={"csrf": token}, headers={"Accept": "application/json"})
    return admin.post(base + "/terms", data={"csrf": token, "remove": "1"})


def still_referenced(scenario, kind):
    _, rid, pid, _, _, _ = scenario
    with SessionLocal() as db:
        return bool(db.get(ResourcePhoto, pid)) if kind == "photo" else bool(db.get(Resource, rid).terms_file)


@pytest.mark.parametrize("kind", ["photo", "terms"])
def test_failed_commit_keeps_referenced_resource_files(uploaded_files, kind):
    _, _, _, paths, reads, _ = uploaded_files
    originals = [p.read_bytes() for p in paths[kind]]

    def fail(_session, _flush_context):
        raise RuntimeError("controlled synthetic write failure")

    event.listen(Session, "after_flush_postexec", fail)
    try:
        with pytest.raises(RuntimeError, match="controlled synthetic write failure"):
            remove(uploaded_files, kind)
    finally:
        event.remove(Session, "after_flush_postexec", fail)
    assert still_referenced(uploaded_files, kind)
    for path, url, expected in zip(paths[kind], reads[kind], originals, strict=True):
        assert path.read_bytes() == expected
        response = client().get(url)
        assert response.status_code == 200 and response.content == expected


@pytest.mark.parametrize("kind", ["photo", "terms"])
def test_successful_removal_drops_reference_and_bytes(uploaded_files, kind):
    response = remove(uploaded_files, kind)
    assert response.status_code == (200 if kind == "photo" else 303)
    if kind == "photo":
        assert response.json()["photos"] == []
    assert not still_referenced(uploaded_files, kind)
    _, _, _, paths, reads, _ = uploaded_files
    assert all(not p.exists() for p in paths[kind])
    assert all(client().get(url).status_code == 404 for url in reads[kind])
    # The other media type is unaffected.
    other = "terms" if kind == "photo" else "photo"
    assert still_referenced(uploaded_files, other)
    assert all(p.is_file() for p in paths[other])


@pytest.mark.parametrize("kind", ["photo", "terms"])
def test_cleanup_failure_does_not_restore_public_reference(uploaded_files, monkeypatch, caplog, kind):
    _, _, _, paths, reads, _ = uploaded_files
    remaining = paths[kind][0]
    unlink = Path.unlink

    def fail_for_one_file(self, *args, **kwargs):
        if self == remaining:
            raise PermissionError("controlled synthetic unlink error")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_for_one_file)
    assert remove(uploaded_files, kind).status_code == (200 if kind == "photo" else 303)
    assert not still_referenced(uploaded_files, kind)
    assert remaining.is_file()
    assert all(not p.exists() for p in paths[kind][1:])
    assert all(client().get(url).status_code == 404 for url in reads[kind])
    assert "Bereinigung nach Ressourcen-Dateilöschung fehlgeschlagen" in caplog.text
    assert remaining.name not in caplog.text


@pytest.mark.parametrize("kind", ["photo", "terms"])
def test_guest_cannot_remove_resource_files(uploaded_files, kind):
    _, rid, pid, paths, _, _ = uploaded_files
    public = client()
    action = f"/resources/{rid}/photos/{pid}/delete" if kind == "photo" else f"/resources/{rid}/terms"
    form = {"csrf": csrf_of(public.get("/login").text), "remove": "1"}
    assert public.post(action, data=form).status_code in {303, 401, 403}
    assert still_referenced(uploaded_files, kind)
    assert all(p.is_file() for p in paths[kind])

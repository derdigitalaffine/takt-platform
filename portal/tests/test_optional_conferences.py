"""Core-only installation, legacy profile migration and video boundaries."""
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import proxy, bookings
from app.config import settings
from app.db import User
from app.main import guest_join_url, join_url
from conftest import login


def test_core_proxy_has_no_conference_domain(monkeypatch):
    monkeypatch.setattr(settings, "conferences_enabled", False)
    monkeypatch.setattr(settings, "portal_base_url", "https://portal.example.org")
    monkeypatch.setattr(settings, "meet_base_url", "https://meet.example.org")
    assert proxy.hosts() == {"portal": "portal.example.org"}
    config = proxy.render({"tls_mode": "letsencrypt", "tls_email": "it@example.org"})
    assert "portal.example.org {" in config
    assert "meet.example.org" not in config and "web:80" not in config


def test_core_has_no_video_right_even_for_admin(monkeypatch):
    monkeypatch.setattr(settings, "conferences_enabled", False)
    user = User(is_admin=True, permissions="video")
    assert not user.can("video")
    assert user.can("users")
    with pytest.raises(HTTPException, match="503"):
        guest_join_url("Guest", "room", "guest")
    with pytest.raises(HTTPException, match="503"):
        join_url(user, "room")


def test_core_routes_keep_admin_and_other_modules_available(monkeypatch):
    monkeypatch.setattr(settings, "conferences_enabled", False)
    admin = login("admin@example.org", "admin-passwort-123")
    assert admin.get("/").status_code == 200
    assert admin.get("/admin/modules").status_code == 200
    assert admin.get("/meetings").status_code == 403
    assert admin.get("/open").status_code == 503
    assert admin.get("/jitsi/auth?room=test").status_code == 503


def test_core_rejects_online_bookings_before_mutation(monkeypatch):
    monkeypatch.setattr(settings, "conferences_enabled", False)
    result, error = bookings.book(None, SimpleNamespace(online=True), None, "A", "a@example.org")
    assert result is None and "nicht verfügbar" in error


def test_setup_preserves_legacy_secrets_and_unrelated_profiles(tmp_path):
    root = Path(__file__).resolve().parents[2]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(root / "scripts/setup.sh", scripts / "setup.sh")
    env = tmp_path / ".env"
    env.write_text("MEET_DOMAIN=meet.example.org\nPORTAL_DOMAIN=portal.example.org\n"
                   "PORTAL_SECRET_KEY=existing-secret\nJWT_APP_SECRET=existing-jwt\n"
                   "PORTAL_ADMIN_PASSWORD=existing-password\nENABLE_RECORDING=1\n"
                   "COMPOSE_PROFILES=rag,ocr,searxng\nSEARXNG_ENABLED=1\n")
    def run(*args):
        result = subprocess.run(["bash", str(scripts / "setup.sh"), *args],
                                input="", capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
        return dict(line.split("=", 1) for line in env.read_text().splitlines() if "=" in line)
    first = run()
    assert set(first["COMPOSE_PROFILES"].split(",")) == {"rag", "ocr", "searxng", "conference", "recording"}
    assert first["TAKT_CONFERENCES_ENABLED"] == first["ENABLE_RECORDING"] == "1"
    assert run() == first
    no_record = run("--disable-recording")
    assert no_record["ENABLE_RECORDING"] == "0"
    assert "recording" not in no_record["COMPOSE_PROFILES"].split(",")
    core = run("--disable-conferences")
    assert core["TAKT_CONFERENCES_ENABLED"] == "0"
    assert set(core["COMPOSE_PROFILES"].split(",")) == {"rag", "ocr", "searxng"}
    assert core["PORTAL_SECRET_KEY"] == "existing-secret"
    assert core["JWT_APP_SECRET"] == "existing-jwt"
    assert core["PORTAL_ADMIN_PASSWORD"] == "existing-password"
    restored = run("--enable-recording")
    assert restored["TAKT_CONFERENCES_ENABLED"] == restored["ENABLE_RECORDING"] == "1"
    assert {"conference", "recording"} <= set(restored["COMPOSE_PROFILES"].split(","))


def test_recording_disabled_token_never_grants_recording(monkeypatch):
    from app import main
    monkeypatch.setattr(settings, "conferences_enabled", True)
    monkeypatch.setattr(settings, "recording_enabled", False)
    observed = []
    def fake_token(user, room, recording, moderator):
        observed.append((recording, moderator))
        return "test"
    monkeypatch.setattr(main, "jitsi_token", fake_token)
    assert "jwt=test" in main.join_url(User(is_admin=True), "room")
    assert observed == [(False, True)]


def test_setup_apply_stops_only_disabled_services(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(root / "scripts/setup.sh", scripts / "setup.sh")
    (tmp_path / ".env").write_text("MEET_DOMAIN=meet.example.org\nPORTAL_DOMAIN=portal.example.org\n"
        "TAKT_CONFERENCES_ENABLED=1\nENABLE_RECORDING=1\nCOMPOSE_PROFILES=conference,recording,ocr\n")
    log = tmp_path / "docker.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_TEST_LOG"\n')
    fake.chmod(0o755)
    import os
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("DOCKER_TEST_LOG", str(log))
    result = subprocess.run(["bash", str(scripts / "setup.sh"), "--disable-recording", "--apply"],
                            input="", capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == [
        "compose config --quiet", "compose --profile recording stop jibri",
        "compose up -d --build",
    ]

"""Local pairing configuration and strict URL/credential boundaries."""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
DEVICE = re.compile(r"[1-9][0-9]{0,17}")


def default_path():
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".config")) if os.name == "nt" else Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "takt-signage" / "player.json"


def https_origin(value):
    parsed = urlsplit(value.strip())
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or any(c.isspace() for c in value)):
        raise ValueError("Eine HTTPS-Portaladresse ohne Pfad oder Zugangsdaten eingeben.")
    # Validate port and canonicalize host (including IPv6).
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = "[" + host + "]"
    port = parsed.port
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Ungültiger HTTPS-Port.")
    return "https://" + host + (f":{port}" if port and port != 443 else "")


@dataclass(frozen=True)
class Pairing:
    origin: str
    device_id: int
    token: str = field(repr=False)

    def __post_init__(self):
        object.__setattr__(self, "origin", https_origin(self.origin))
        if not DEVICE.fullmatch(str(self.device_id)) or not isinstance(self.device_id, int):
            raise ValueError("Ungültige Geräte-ID.")
        if not isinstance(self.token, str) or not TOKEN.fullmatch(self.token):
            raise ValueError("Ungültiger Geräteschlüssel.")

    def url(self, action):
        if action not in ("display", "heartbeat", "manifest"):
            raise ValueError("Unzulässiger API-Pfad.")
        return f"{self.origin}/signage/api/device/{self.device_id}/{action}"

    def request_kind(self, url):
        """Only the exact display URL receives the secret; no other origin gets traffic."""
        try:
            p = urlsplit(url)
            if p.username is not None or p.password is not None or https_origin(p.scheme + "://" + p.netloc) != self.origin:
                return None
        except (ValueError, UnicodeError):
            return None
        if p.path == urlsplit(self.url("display")).path and not p.query and not p.fragment:
            return "display"
        if p.path.startswith(("/static/", "/branding/")) or re.fullmatch(r"/org/[1-9][0-9]*/logo", p.path):
            return "asset"
        return None


def load(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Keine gültige Kopplungsdatei.")
    if os.name != "nt" and path.stat().st_mode & 0o077:
        raise ValueError("Kopplungsdatei muss nur für den Besitzer lesbar sein (chmod 600).")
    if path.stat().st_size > 8192:
        raise ValueError("Kopplungsdatei zu groß.")
    data = json.loads(path.read_text(encoding="utf-8"))
    return Pairing(data["origin"], data["device_id"], data["token"])


def save(path, pairing):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".pairing-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"origin": pairing.origin, "device_id": pairing.device_id, "token": pairing.token}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

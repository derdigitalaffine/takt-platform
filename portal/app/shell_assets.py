"""Content-versioned, public styles for common portal navigation."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote

_STATIC = Path(__file__).parent / "static"
_FILES = frozenset({
    "app.css", "person-picker.css", "agent.css", "calendars.css",
    "date-picker.css", "design-system.css", "navigation.css", "nav-modern.css",
})


@lru_cache(maxsize=32)
def _fingerprint(path: Path, modified_ns: int, size: int) -> str:
    # Metadata is part of the memoization key so local changes are picked up
    # without reading and hashing every stylesheet on every request.
    return sha256(path.read_bytes()).hexdigest()[:20]


def version(name: str) -> str | None:
    if name not in _FILES:
        return None
    path = _STATIC / name
    try:
        stat = path.stat()
        return _fingerprint(path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def url(name: str) -> str:
    href = "/static/" + quote(name, safe="/")
    fingerprint = version(name)
    return href + "?v=" + fingerprint if fingerprint else href


def cache_control(path: str, supplied: str | None, status: int) -> str:
    if supplied and status in (200, 206, 304):
        current = version(path.removeprefix("/static/"))
        if current == supplied:
            return "public, max-age=31536000, immutable"
    return "public, max-age=86400" if path.startswith("/static/vendor/") else "no-cache"

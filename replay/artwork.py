"""Locate artwork for artists and albums inside Plex's on-disk metadata bundles.

Plex stores artwork as files, e.g.
  Metadata/Albums/<hash[0]>/<hash[1:]>.bundle/Contents/_combined/posters/<name>
where <hash> is metadata_items.hash and <name> comes from the item's
`user_thumb_url` (metadata://posters/<name>). Reading these files needs no Plex
token and never touches the Plex server. The metadata directory is mounted
read-only.
"""
import hashlib
import mimetypes
import os
import re
import time
from pathlib import Path

from . import config

try:  # optional: thumbnails
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

_SAFE = re.compile(r"^[A-Za-z0-9._\-]+$")
_KIND_DIR = {"artist": "Artists", "album": "Albums"}


def _bundle(kind, h):
    if not h or not _SAFE.match(h) or len(h) < 4:
        return None
    p = config.PLEX_METADATA_DIR / _KIND_DIR[kind] / h[0] / f"{h[1:]}.bundle"
    return p if p.is_dir() else None


def _first_image(directory):
    if not directory.is_dir():
        return None
    files = sorted(f for f in directory.iterdir() if f.is_file())
    return files[0] if files else None


def resolve(conn, kind, key):
    """Return a Path to an image file for this artist/album, or None."""
    if kind not in _KIND_DIR:
        return None
    table = "artists" if kind == "artist" else "albums"
    row = conn.execute(f"SELECT hash, thumb FROM {table} WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    bundle = _bundle(kind, row["hash"])
    if not bundle:
        return None
    thumb = row["thumb"] or ""
    m = re.match(r"^(metadata|upload)://posters/([A-Za-z0-9._\-]+)$", thumb)
    candidates = []
    if m:
        scheme, name = m.groups()
        if scheme == "metadata":
            candidates.append(bundle / "Contents" / "_combined" / "posters" / name)
        else:
            candidates.append(bundle / "Uploads" / "posters" / name)
            candidates.append(bundle / "Contents" / "_combined" / "posters" / name)
    for c in candidates:
        if c.is_file():
            return _within(c)
    # Fallback: first available poster in the bundle.
    for sub in (("Contents", "_combined", "posters"), ("Uploads", "posters")):
        img = _first_image(bundle.joinpath(*sub))
        if img:
            return _within(img)
    return None


def _within(path):
    """Guard against escaping the Plex metadata directory."""
    try:
        path = path.resolve()
        path.relative_to(config.PLEX_METADATA_DIR.resolve())
    except (ValueError, OSError):
        return None
    return path


ALLOWED_WIDTHS = (160, 480)
_failures = {}  # (kind, key) -> time of last failed remote fetch (avoid hammering Plex)


def _server():
    from . import plexapi, settings
    s = settings.load()
    if not (s["plex_url"] and s["plex_token"]):
        return None
    return plexapi.PlexServer(s["plex_url"], s["plex_token"], settings.client_id(), s["insecure_tls"])


def _remote(kind, key, thumb, width):
    """Fetch artwork through the Plex API (resized by Plex) and cache it on disk."""
    digest = hashlib.sha1(f"{kind}:{key}:{thumb}".encode()).hexdigest()
    out = config.ART_CACHE_DIR / f"{digest}-{width}.jpg"
    if out.exists():
        return out
    if time.time() - _failures.get((kind, key), 0) < 300:
        return None
    try:
        server = _server()
        if server is None:
            return None
        data, _ctype = server.image(thumb, width)
        config.ART_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, out)
        return out
    except Exception:  # Plex unreachable / image missing: show the fallback tile
        _failures[(kind, key)] = time.time()
        return None


def get(conn, kind, key, width=0):
    """Return a Path to an image for an artist/album, or None."""
    if kind not in _KIND_DIR:
        return None
    width = width if width in ALLOWED_WIDTHS else 480
    table = "artists" if kind == "artist" else "albums"
    row = conn.execute(f"SELECT thumb FROM {table} WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    if row["thumb"] and row["thumb"].startswith("/"):
        return _remote(kind, key, row["thumb"], width)
    img = resolve(conn, kind, key)
    return thumbnail(img, kind, key, width) if img else None


def thumbnail(src, kind, key, width):
    """Return a small cached JPEG for `src`, or `src` itself if Pillow is unavailable.

    Plex artwork can be several hundred KB each; thumbnails keep slides fast on phones.
    Thumbnails are written only to this app's own data directory.
    """
    if Image is None or width not in ALLOWED_WIDTHS:
        return src
    digest = hashlib.sha1(f"{kind}:{key}".encode()).hexdigest()
    out = config.ART_CACHE_DIR / f"{digest}-{width}.jpg"
    try:
        if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as im:
            if im.format == "JPEG":
                im.draft("RGB", (width * 2, width * 2))  # fast, low-memory decode
            im = im.convert("RGB")
            im.thumbnail((width, width))
            tmp = out.with_suffix(".tmp")
            im.save(tmp, "JPEG", quality=82, optimize=True, progressive=True)
        os.replace(tmp, out)
        return out
    except Exception:  # corrupt/unsupported image: serve the original
        return src


def content_type(path):
    ctype = mimetypes.guess_type(str(path))[0]
    if ctype and ctype.startswith("image/"):
        return ctype
    # Plex stores artwork without file extensions; sniff the header.
    with open(path, "rb") as fh:
        head = fh.read(12)
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"

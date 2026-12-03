"""Minimal Plex Media Server / plex.tv HTTP client (standard library only).

Only GET requests are made against the Plex server, so nothing in Plex can be changed.
"""
import json
import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

log = logging.getLogger("replay.plexapi")
PRODUCT = "RePlay"


class PlexError(Exception):
    """Raised with a message that is safe to show to the user."""


def normalise_url(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        raise PlexError("Enter your Plex server address, e.g. http://192.168.1.10:32400")
    if "://" not in url:
        url = "http://" + url
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PlexError("The address must start with http:// or https://")
    if parts.path not in ("", "/"):
        url = f"{parts.scheme}://{parts.netloc}"
    if parts.port is None and parts.scheme == "http":
        url = f"{url}:32400"
    return url


def _headers(client_id, token=None):
    h = {
        "Accept": "application/json",
        "X-Plex-Product": PRODUCT,
        "X-Plex-Version": __version__,
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Platform": "Web",
        "X-Plex-Device-Name": PRODUCT,
    }
    if token:
        h["X-Plex-Token"] = token
    return h


def _open(req, timeout, insecure=False):
    ctx = None
    if req.full_url.startswith("https") and insecure:
        ctx = ssl._create_unverified_context()  # explicit user opt-in for self-signed certificates
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PlexError("Plex rejected the token. Check it is correct and belongs to the server owner.") from exc
        raise PlexError(f"Plex returned an error ({exc.code}) for {req.selector.split('?')[0]}") from exc
    except ssl.SSLError as exc:
        raise PlexError("Could not verify the server's HTTPS certificate. Use http://, or tick "
                        "'allow self-signed certificate'.") from exc
    except urllib.error.URLError as exc:
        hint = ""
        if (req.host or "").split(":")[0] in ("localhost", "127.0.0.1", "::1", "[::1]"):
            hint = (" Inside Docker, localhost is the container itself. "
                    "Use your server's network address instead, e.g. http://192.168.1.10:32400.")
        raise PlexError(f"Could not reach Plex at {req.host}.{hint}") from exc
    except TimeoutError as exc:
        raise PlexError(f"Timed out talking to Plex at {req.host}") from exc


class PlexServer:
    def __init__(self, url, token, client_id, insecure=False):
        self.url = normalise_url(url)
        self.token = token
        self.client_id = client_id
        self.insecure = insecure

    # ---- low level ----
    def _request(self, path, params=None):
        q = ""
        if params:
            # ">=" style filters must stay readable to Plex, so keep these characters unescaped.
            q = "?" + urllib.parse.urlencode(params, safe=">=<:/,")
        return urllib.request.Request(self.url + path + q, headers=_headers(self.client_id, self.token))

    def get_json(self, path, params=None, timeout=90):
        with _open(self._request(path, params), timeout, self.insecure) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            status = getattr(resp, "status", "?")
        if not raw.strip():
            # Some Plex endpoints answer an empty page with no body at all.
            return {}
        try:
            # strict=False tolerates raw control characters in titles/tags, which Plex can emit.
            data = json.loads(raw.decode("utf-8-sig", errors="replace"), strict=False)
        except ValueError as exc:
            snippet = raw[:80].decode("utf-8", errors="replace").replace("\n", " ").strip()
            log.warning("Non-JSON reply from Plex: path=%s status=%s content-type=%s body=%r",
                        path, status, ctype, snippet)
            raise PlexError(
                f"Plex did not return JSON for {path} (HTTP {status}, {ctype or 'no content type'}; "
                f"starts with: {snippet!r}). If this is not a Plex Media Server address, "
                "check the URL and port, and that no proxy is in front of it.") from exc
        return data.get("MediaContainer", data) if isinstance(data, dict) else {}

    def get_bytes(self, path, params=None, timeout=60):
        with _open(self._request(path, params), timeout, self.insecure) as resp:
            return resp.read(), resp.headers.get("Content-Type", "application/octet-stream")

    # ---- endpoints used by Replay ----
    def identity(self):
        mc = self.get_json("/identity", timeout=15)
        return {"machine_id": mc.get("machineIdentifier"), "version": mc.get("version")}

    def server_name(self):
        try:
            return self.get_json("/", timeout=15).get("friendlyName") or "Plex Media Server"
        except PlexError:
            return "Plex Media Server"

    def accounts(self):
        mc = self.get_json("/accounts", timeout=30)
        return [{"id": int(a["id"]), "name": a.get("name") or f"Account {a['id']}"} for a in mc.get("Account", [])]

    def music_sections(self):
        mc = self.get_json("/library/sections", timeout=30)
        return [{"id": int(d["key"]), "title": d.get("title", "Music")}
                for d in mc.get("Directory", []) if d.get("type") == "artist"]

    def history(self, section_id, since=None, page=500):
        """Yield play-history entries for a music library, newest first."""
        start = 0
        while True:
            params = {"sort": "viewedAt:desc", "librarySectionID": section_id,
                      "X-Plex-Container-Start": start, "X-Plex-Container-Size": page}
            if since:
                params["viewedAt>"] = int(since)  # urlencodes to viewedAt>=<ts>
            mc = self.get_json("/status/sessions/history/all", params)
            items = mc.get("Metadata", [])
            total = mc.get("totalSize", start + len(items))
            for it in items:
                yield it, total
            start += len(items)
            if not items or start >= total:
                return

    def library(self, section_id, item_type, updated_since=None, page=200):
        """Yield (item, total) for artists (8), albums (9) or tracks (10)."""
        start = 0
        while True:
            params = {"type": item_type, "X-Plex-Container-Start": start, "X-Plex-Container-Size": page}
            if updated_since:
                params["updatedAt>"] = int(updated_since)  # urlencodes to updatedAt>=<ts>
            mc = self.get_json("/library/sections/%d/all" % section_id, params)
            items = mc.get("Metadata", [])
            total = mc.get("totalSize", start + len(items))
            for it in items:
                yield it, total
            start += len(items)
            if not items or start >= total:
                return

    def image(self, thumb_path, width):
        """Fetch a resized image through Plex's own transcoder. Returns (bytes, content_type)."""
        return self.get_bytes("/photo/:/transcode", {
            "url": thumb_path, "width": width, "height": width, "minSize": 1, "upscale": 0})


# ---- plex.tv sign-in (PIN flow) ----
PLEX_TV = "https://plex.tv"


def _tv(path, client_id, token=None, method="GET", params=None, timeout=20):
    url = PLEX_TV + path + (("?" + urllib.parse.urlencode(params)) if params else "")
    req = urllib.request.Request(url, method=method, headers=_headers(client_id, token))
    with _open(req, timeout) as resp:
        return json.loads(resp.read() or b"{}")


def create_pin(client_id, link_code=False):
    """Start a plex.tv sign-in. Normal: open auth_url. link_code=True: show the short code to enter at plex.tv/link."""
    if link_code:
        pin = _tv("/api/v2/pins", client_id, method="POST")
        return {"id": pin["id"], "code": pin["code"], "auth_url": "https://plex.tv/link", "link_code": pin["code"]}
    pin = _tv("/api/v2/pins", client_id, method="POST", params={"strong": "true"})
    auth = ("https://app.plex.tv/auth#?" + urllib.parse.urlencode({
        "clientID": client_id, "code": pin["code"], "context[device][product]": PRODUCT}))
    return {"id": pin["id"], "code": pin["code"], "auth_url": auth}


def check_pin(client_id, pin_id, code):
    """Return the auth token once the user has approved the PIN, else None."""
    data = _tv(f"/api/v2/pins/{int(pin_id)}", client_id, params={"code": code})
    return data.get("authToken") or None


def list_servers(client_id, token):
    """Servers the signed-in account can use, with sensible connection URLs (local first)."""
    resources = _tv("/api/v2/resources", client_id, token, params={"includeHttps": 1, "includeRelay": 0})
    servers = []
    for r in resources:
        if "server" not in (r.get("provides") or ""):
            continue
        conns = []
        for c in r.get("connections", []):
            if c.get("relay"):
                continue
            if c.get("local") and c.get("address") and c.get("port"):
                conns.append({"url": f"http://{c['address']}:{c['port']}", "local": True})
            elif c.get("uri"):
                conns.append({"url": c["uri"], "local": bool(c.get("local"))})
        conns.sort(key=lambda c: not c["local"])
        if conns:
            servers.append({"name": r.get("name", "Plex server"), "owned": bool(r.get("owned")),
                            "connections": conns})
    servers.sort(key=lambda s: not s["owned"])
    return servers


def identify_viewer(client_id, token, machine_id):
    """Who is this plex.tv token, and may they use this server?

    Returns {"id", "name", "owned"} or None when the account has no access to the server.
    Their plex.tv user id is the same number Plex uses as the account id in play history
    (the server owner is always account 1).
    """
    user = _tv("/api/v2/user", client_id, token)
    if not user.get("id"):
        raise PlexError("Plex did not say who you are. Please try signing in again.")
    resources = _tv("/api/v2/resources", client_id, token, params={"includeHttps": 1, "includeRelay": 0})
    for r in resources:
        if "server" in (r.get("provides") or "") and r.get("clientIdentifier") == machine_id:
            name = user.get("friendlyName") or user.get("title") or user.get("username") or f"User {user['id']}"
            return {"id": int(user["id"]), "name": name, "owned": bool(r.get("owned"))}
    return None

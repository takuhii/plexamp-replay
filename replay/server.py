"""Small dependency-free HTTP server: static front-end, JSON API and artwork."""
import hmac
import ipaddress
import json
import logging
import mimetypes
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__, analytics, artwork, config, plexapi, settings, store, sync

log = logging.getLogger("replay.server")
KEY_RE = re.compile(r"^[^\s/\\]{1,300}$")
MAX_BODY = 64 * 1024

_pins = {}  # plex.tv sign-in state kept server-side so the token never reaches the browser
_pins_lock = threading.Lock()


def _label(acct_id, name):
    return f"Account {acct_id}" if config.HIDE_ACCOUNT_NAMES else (name or f"Account {acct_id}")


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class Handler(BaseHTTPRequestHandler):
    server_version = f"PlexAmpRePlay/{__version__}"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    # ---- helpers ----
    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json", {"Cache-Control": "no-store"})

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > MAX_BODY:
            raise ApiError(413, "Request too large")
        if not n:
            return {}
        try:
            data = json.loads(self.rfile.read(n))
        except ValueError:
            raise ApiError(400, "Invalid JSON")
        return data if isinstance(data, dict) else {}

    def _require_admin(self):
        """Settings/sync changes: LAN clients only, plus a password if one is configured."""
        try:
            ip = ipaddress.ip_address(self.client_address[0].split("%")[0])
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            if not (ip.is_private or ip.is_loopback or ip.is_link_local):
                raise ApiError(403, "Settings can only be changed from your local network.")
        except ValueError:
            raise ApiError(403, "Settings can only be changed from your local network.")
        if config.ADMIN_PASSWORD:
            given = self.headers.get("X-Replay-Admin", "")
            if not hmac.compare_digest(given.encode(), config.ADMIN_PASSWORD.encode()):
                raise ApiError(401, "Admin password required")

    # ---- routing ----
    def do_HEAD(self):
        self.do_GET()

    def _dispatch(self, method):
        url = urlparse(self.path)
        path, q = url.path, parse_qs(url.query)
        try:
            if method == "GET":
                if path == "/api/years":
                    return self._years()
                if path == "/api/report":
                    return self._report(q)
                if path == "/api/status":
                    return self._status()
                if path == "/api/setup":
                    return self._setup_state()
                if path == "/api/setup/pin":
                    return self._pin_check(q)
                if path == "/api/setup/servers":
                    return self._pin_servers(q)
                if path == "/api/sync":
                    return self._json(sync.status())
                if path.startswith("/art/"):
                    return self._art(path)
                return self._static(path)
            if path == "/api/regenerate":
                self._require_admin()
                return self._report(q, regenerate=True)
            if path == "/api/sync":
                self._require_admin()
                body = self._body()
                started = sync.start(full=bool(body.get("full")), rebuild=bool(body.get("rebuild")))
                return self._json({"started": started, **sync.status()})
            if path == "/api/setup/test":
                self._require_admin()
                return self._json(self._test_connection(self._body()))
            if path == "/api/setup/save":
                self._require_admin()
                return self._setup_save(self._body())
            if path == "/api/setup/pin":
                self._require_admin()
                return self._pin_create()
            raise ApiError(404, "Not found")
        except ApiError as exc:
            self._json({"error": exc.message}, exc.code)
        except plexapi.PlexError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception:  # keep serving; log the stack for troubleshooting
            log.exception("Unhandled error for %s", self.path)
            self._json({"error": "Internal error. See the container logs."}, 500)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    # ---- reports ----
    def _default_account(self, conn, accounts):
        ids = {a["id"] for a in accounts}
        if config.DEFAULT_ACCOUNT_ID in ids:
            return config.DEFAULT_ACCOUNT_ID
        chosen = settings.load().get("account_id")
        if chosen in ids:
            return chosen
        if 1 in ids:  # the Plex server owner
            return 1
        return max(accounts, key=lambda a: a["plays"])["id"] if accounts else None

    def _years(self):
        conn = store.connect()
        try:
            names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM accounts")}
            yrs = analytics.available_years(conn)
            accounts = []
            for acct, counter in sorted(yrs.items()):
                accounts.append({
                    "id": acct, "name": _label(acct, names.get(acct)),
                    "plays": sum(counter.values()),
                    "years": [{"year": y, "plays": c} for y, c in sorted(counter.items(), reverse=True)],
                })
            self._json({
                "accounts": accounts,
                "default_account": self._default_account(conn, accounts),
                "last_ingest": store.get_meta(conn, "last_ingest"),
            })
        finally:
            conn.close()

    def _report(self, q, regenerate=False):
        try:
            year = int(q.get("year", [""])[0])
            account = int(q.get("account", [0])[0])
        except ValueError:
            raise ApiError(400, "year and account must be integers")
        if not 1990 <= year <= 2200:
            raise ApiError(400, "year out of range")
        conn = store.connect()
        try:
            text = analytics.get_or_build(conn, year, account, regenerate=regenerate)
        finally:
            conn.close()
        if text is None:
            raise ApiError(404, f"No music plays found for {year}.")
        self._send(200, text.encode(), "application/json", {"Cache-Control": "no-store"})

    def _status(self):
        conn = store.connect()
        try:
            rows = conn.execute("SELECT match, COUNT(*) c FROM events GROUP BY match").fetchall()
            self._json({
                "version": __version__,
                "last_ingest": store.get_meta(conn, "last_ingest"),
                "total_plays": store.get_meta(conn, "total_events"),
                "match_breakdown": {r["match"]: r["c"] for r in rows},
                "sync": sync.status(),
                "reports": [dict(r) for r in conn.execute(
                    "SELECT year, account_id, generated_at, partial FROM reports ORDER BY year DESC")],
            })
        finally:
            conn.close()

    # ---- setup ----
    def _setup_state(self):
        self._json({**settings.public(), "version": __version__, "sync": sync.status(),
                    "admin_password_required": bool(config.ADMIN_PASSWORD),
                    "sync_interval_minutes": config.SYNC_INTERVAL_MINUTES})

    def _server_from_body(self, body):
        token = (body.get("token") or "").strip()
        if not token and body.get("pin"):
            with _pins_lock:
                token = (_pins.get(str(body["pin"])) or {}).get("token", "")
        if not token and body.get("use_saved"):
            token = settings.load()["plex_token"]
        if not token:
            raise ApiError(400, "Enter your Plex token, or sign in with Plex.")
        return plexapi.PlexServer(body.get("url", ""), token, settings.client_id(), bool(body.get("insecure")))

    def _test_connection(self, body):
        server = self._server_from_body(body)
        ident = server.identity()
        libs = server.music_sections()
        if not libs:
            raise ApiError(400, "Connected, but this server has no music library.")
        return {"ok": True, "name": server.server_name(), "version": ident["version"],
                "libraries": libs, "accounts": [{**a, "name": _label(a["id"], a["name"])} for a in server.accounts()]}

    def _setup_save(self, body):
        server = self._server_from_body(body)
        info = self._test_connection(body)
        settings.save(plex_url=server.url, plex_token=server.token, insecure_tls=bool(body.get("insecure")),
                      source="api", account_id=body.get("account_id"))
        sync.start(full=True)
        self._json({"saved": True, "name": info["name"]})

    def _pin_create(self):
        pin = plexapi.create_pin(settings.client_id())
        with _pins_lock:
            for k in [k for k, v in _pins.items() if time.time() - v["at"] > 1800]:
                del _pins[k]
            _pins[str(pin["id"])] = {"code": pin["code"], "token": "", "at": time.time()}
        self._json({"id": pin["id"], "auth_url": pin["auth_url"]})

    def _pin_check(self, q):
        pid = q.get("id", [""])[0]
        with _pins_lock:
            entry = _pins.get(pid)
        if not entry:
            raise ApiError(404, "Sign-in expired. Start again.")
        if not entry["token"]:
            token = plexapi.check_pin(settings.client_id(), pid, entry["code"])
            if token:
                with _pins_lock:
                    entry["token"] = token
        self._json({"authorized": bool(entry["token"])})

    def _pin_servers(self, q):
        pid = q.get("pin", [""])[0]
        with _pins_lock:
            token = (_pins.get(pid) or {}).get("token")
        if not token:
            raise ApiError(400, "Not signed in yet.")
        self._json({"servers": plexapi.list_servers(settings.client_id(), token)})

    # ---- artwork ----
    def _art(self, path):
        parts = path.split("/")  # ['', 'art', kind, key]
        if len(parts) != 4:
            raise ApiError(404, "Not found")
        kind, key = parts[2], unquote(parts[3])
        if kind not in ("artist", "album") or not KEY_RE.match(key):
            raise ApiError(404, "Not found")
        try:
            width = int(parse_qs(urlparse(self.path).query).get("w", ["0"])[0])
        except ValueError:
            width = 0
        conn = store.connect()
        try:
            img = artwork.get(conn, kind, key, width)
        finally:
            conn.close()
        if not img:
            return self._send(404, b"no artwork", extra={"Cache-Control": "max-age=300"})
        self._send(200, img.read_bytes(), artwork.content_type(img), {"Cache-Control": "public, max-age=604800"})

    # ---- static front-end ----
    def _static(self, path):
        rel = "index.html" if path in ("/", "") else unquote(path).lstrip("/")
        root = config.WEB_DIR.resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ApiError(404, "Not found")
        if not target.is_file():
            raise ApiError(404, "Not found")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype, {"Cache-Control": "no-cache"})


def serve():
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe = config.DATA_DIR / ".write-test"
        probe.write_text("ok")
        probe.unlink()
    except OSError as exc:
        raise SystemExit(
            f"Cannot write to the data folder {config.DATA_DIR} ({exc.strerror}). "
            "Create the host folder first (`mkdir -p data`) and make sure PUID/PGID in .env match its owner "
            "(`ls -ln data`)."
        )
    store.connect().close()  # make sure the schema exists
    sync.start_scheduler()
    httpd = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    log.info("PlexAmp RePlay %s listening on %s:%s", __version__, config.HOST, config.PORT)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()

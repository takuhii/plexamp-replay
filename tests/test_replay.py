import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from replay import access, analytics, config, ingest, plexapi, server, settings, source_api, store, sync  # noqa: E402
import fixtures  # noqa: E402


def http_call(base, path, body=None, headers=None, jar=None):
    """GET/POST helper. POSTs carry X-Replay like the real front-end; `jar` is a dict cookie store."""
    h = dict(headers or {})
    if body is not None:
        h.setdefault("X-Replay", "1")
    if jar:
        h["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
    req = urllib.request.Request(base + path, headers=h, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        r = urllib.request.urlopen(req, timeout=20)
        code, raw, hdrs = r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        code, raw, hdrs = e.code, e.read() or b"{}", e.headers
    if jar is not None and hdrs.get("Set-Cookie"):
        name, _, rest = hdrs["Set-Cookie"].partition("=")
        value = rest.split(";")[0]
        if value:
            jar[name] = value
        else:
            jar.pop(name, None)
    try:
        return code, json.loads(raw)
    except ValueError:
        return code, raw


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        config.DATA_DIR = d
        config.EXTRACT_DB = d / "plex-extract.db"
        config.APP_DB = d / "replay.db"
        config.SETTINGS_FILE = d / "settings.json"
        config.ART_CACHE_DIR = d / "artcache"
        config.TIMEZONE = "UTC"
        config.PLEX_URL = config.PLEX_TOKEN = ""
        config.ADMIN_PASSWORD = ""
        sync._status.update(state="idle", phase="", summary=None, error=None, started_at=None)

    def tearDown(self):
        for _ in range(100):  # let any background sync finish before removing its data folder
            if sync.status()["state"] != "running":
                break
            time.sleep(0.1)
        self.tmp.cleanup()

    def events(self):
        c = store.connect()
        rows = c.execute("SELECT * FROM events ORDER BY view_id").fetchall()
        c.close()
        return rows

    def report(self, account=1):
        c = store.connect()
        try:
            return json.loads(analytics.get_or_build(c, 2026, account, regenerate=True))
        finally:
            c.close()


class DatabaseSourceTests(Base):
    def setUp(self):
        super().setUp()
        fixtures.build_db_extract(config.EXTRACT_DB)

    def test_every_play_is_kept_and_resolved_once(self):
        summary = ingest.ingest()
        self.assertEqual(summary["new_plays"], len(fixtures.VIEWS))
        ev = {e["view_id"]: e for e in self.events()}
        self.assertEqual(len(ev), len(fixtures.VIEWS))
        self.assertEqual(ev[1]["track_key"], "t100")        # unique GUID
        self.assertEqual(ev[2]["track_key"], "t200")        # shared GUID resolved by title
        self.assertEqual(ev[3]["track_key"], "t101")        # missing GUID resolved by names
        self.assertEqual(ev[4]["match"], "unmatched")       # kept as history-only
        self.assertTrue(ev[4]["track_key"].startswith("n:"))

    def test_durations_come_from_media_and_duplicates_are_removed(self):
        ingest.ingest()
        ev = {e["view_id"]: e for e in self.events()}
        self.assertEqual(ev[1]["duration_ms"], 200_000)
        self.assertEqual(ev[1]["duration_src"], "plex")
        self.assertEqual(ev[4]["duration_src"], "estimated")
        self.assertEqual(ev[8]["dup"], 1)                   # same track, same account, 10 s after #5
        self.assertIn("longform", ev[6]["flags"])

    def test_ingest_is_incremental_and_idempotent(self):
        ingest.ingest()
        again = ingest.ingest()
        self.assertEqual(again["new_plays"], 0)
        self.assertEqual(len(self.events()), len(fixtures.VIEWS))

    def test_report_is_music_only_and_credits_real_artists(self):
        ingest.ingest()
        r = self.report()
        names = [a["name"] for a in r["top"]["artists"]]
        self.assertNotIn("Various Artists", names)
        self.assertIn("Real Band", names)                   # from original_title, "feat." stripped
        self.assertEqual(r["numbers"]["plays"], 6)          # 7 account-1 plays minus 1 duplicate
        self.assertTrue(r["meta"]["partial"])
        self.assertEqual(r["longform"]["plays"], 1)
        # long-form never appears in track rankings
        self.assertNotIn("Long Mix", [t["name"] for t in r["top"]["tracks"]])

    def test_accounts_are_separate(self):
        ingest.ingest()
        self.assertEqual(self.report(2)["numbers"]["plays"], 1)

    def test_no_report_for_year_without_plays(self):
        ingest.ingest()
        c = store.connect()
        self.assertIsNone(analytics.build_report(c, 2020, 1))
        c.close()


class ApiSourceTests(Base):
    def setUp(self):
        super().setUp()
        self.plex = fixtures.MockPlex()
        self.addCleanup(self.plex.close)
        self.srv = plexapi.PlexServer(self.plex.url, "secret-token", "test-client")

    def test_api_pipeline_matches_database_pipeline(self):
        out = source_api.sync_extract(self.srv)
        self.assertEqual(out["plays_fetched"], len(fixtures.VIEWS))
        ingest.ingest()
        ev = {e["view_id"]: e for e in self.events()}
        self.assertEqual(ev[2]["track_key"], "t200")
        self.assertEqual(ev[3]["track_key"], "t101")
        self.assertEqual(ev[4]["match"], "unmatched")
        r = self.report()
        self.assertEqual(r["numbers"]["plays"], 6)
        self.assertIn("Real Band", [a["name"] for a in r["top"]["artists"]])
        self.assertEqual(r["identity"]["genres"], None)      # too little data to claim a genre slide

    def test_second_sync_is_incremental(self):
        source_api.sync_extract(self.srv)
        self.plex.requests.clear()
        out = source_api.sync_extract(self.srv)
        self.assertFalse(out["full_library_sync"])
        history_calls = [r for r in self.plex.requests if "history" in r]
        self.assertTrue(all("viewedAt%3E%3D" in r or "viewedAt>=" in r for r in history_calls))
        ingest.ingest()
        self.assertEqual(len(self.events()), len(fixtures.VIEWS))

    def test_only_get_requests_are_made(self):
        # The mock only implements do_GET, so any write attempt would have failed with 501.
        source_api.sync_extract(self.srv)
        self.assertTrue(self.plex.requests)

    def test_bad_token_gives_friendly_error(self):
        bad = plexapi.PlexServer(self.plex.url, "wrong", "test-client")
        with self.assertRaises(plexapi.PlexError) as ctx:
            bad.identity()
        self.assertIn("token", str(ctx.exception).lower())

    def test_unreachable_server_gives_friendly_error(self):
        dead = plexapi.PlexServer("http://127.0.0.1:1", "x", "test-client")
        with self.assertRaises(plexapi.PlexError):
            dead.identity()

    def test_localhost_error_explains_docker(self):
        with self.assertRaises(plexapi.PlexError) as ctx:
            plexapi.PlexServer("http://localhost:1", "x", "c").identity()
        self.assertIn("Inside Docker", str(ctx.exception))
        with self.assertRaises(plexapi.PlexError) as ctx:
            plexapi.PlexServer("http://192.0.2.1:1", "x", "c").identity()  # TEST-NET, unroutable
        self.assertNotIn("Inside Docker", str(ctx.exception))

    def test_url_normalisation(self):
        self.assertEqual(plexapi.normalise_url("192.168.1.5"), "http://192.168.1.5:32400")
        self.assertEqual(plexapi.normalise_url("https://plex.example.com/web/index.html"), "https://plex.example.com")
        with self.assertRaises(plexapi.PlexError):
            plexapi.normalise_url("ftp://nope")


class HttpApiTests(Base):
    """Drive the real HTTP server, including the setup flow, against the mock Plex."""

    def setUp(self):
        super().setUp()
        self.plex = fixtures.MockPlex()
        self.addCleanup(self.plex.close)
        store.connect().close()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))

    def call(self, path, body=None, headers=None):
        return http_call(self.base, path, body, headers)

    def test_first_run_setup_to_report(self):
        code, st = self.call("/api/setup")
        self.assertFalse(st["configured"])
        # wrong token is rejected with a readable message
        code, err = self.call("/api/setup/test", {"url": self.plex.url, "token": "nope"})
        self.assertEqual(code, 400)
        self.assertIn("token", err["error"].lower())
        # good token
        code, info = self.call("/api/setup/test", {"url": self.plex.url, "token": "secret-token"})
        self.assertEqual((code, info["name"]), (200, "Test Plex"))
        self.assertEqual(info["libraries"][0]["title"], "Music")      # movie library is not offered
        code, _ = self.call("/api/setup/save", {"url": self.plex.url, "token": "secret-token"})
        self.assertEqual(code, 200)
        for _ in range(100):
            if sync.status()["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(sync.status()["state"], "idle", sync.status())
        code, st = self.call("/api/setup")
        self.assertTrue(st["configured"])
        self.assertNotIn("secret-token", json.dumps(st))                # token never leaves the server
        self.assertEqual(oct(os.stat(config.SETTINGS_FILE).st_mode & 0o777), "0o600")
        code, years = self.call("/api/years")
        self.assertEqual(years["default_account"], 1)
        self.assertEqual(years["accounts"][0]["years"][0]["year"], 2026)
        code, rep = self.call("/api/report?year=2026&account=1")
        self.assertEqual(rep["numbers"]["plays"], 6)
        code, _ = self.call("/api/report?year=2019&account=1")
        self.assertEqual(code, 404)

    def test_artwork_is_proxied_and_cached(self):
        settings.save(plex_url=self.plex.url, plex_token="secret-token", source="api")
        source_api.sync_extract(plexapi.PlexServer(self.plex.url, "secret-token", "c"))
        ingest.ingest()
        code, data = self.call("/art/artist/a1?w=160")
        self.assertEqual(code, 200)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        n = len([r for r in self.plex.requests if "transcode" in r])
        self.call("/art/artist/a1?w=160")
        self.assertEqual(len([r for r in self.plex.requests if "transcode" in r]), n)  # served from cache
        self.assertEqual(self.call("/art/artist/zzz")[0], 404)

    def test_admin_password_is_enforced(self):
        config.ADMIN_PASSWORD = "hunter2"
        code, _ = self.call("/api/sync", {})
        self.assertEqual(code, 401)
        code, _ = self.call("/api/sync", {}, {"X-Replay-Admin": "wrong"})
        self.assertEqual(code, 401)
        self.assertEqual(self.call("/api/years")[0], 200)               # read-only views stay open

    def test_static_and_traversal(self):
        self.assertEqual(self.call("/")[0], 200)
        self.assertEqual(self.call("/..%2f..%2fetc/passwd")[0], 404)
        self.assertEqual(self.call("/nope.txt")[0], 404)


class SignInBase(Base):
    """Each person sees only their own recap; the server owner sees everyone's."""

    def setUp(self):
        super().setUp()
        self.plex = fixtures.MockPlex()
        self.tv = fixtures.MockTv()
        self.addCleanup(self.plex.close)
        self.addCleanup(self.tv.close)
        self.real_tv = plexapi.PLEX_TV
        plexapi.PLEX_TV = self.tv.url
        self.addCleanup(lambda: setattr(plexapi, "PLEX_TV", self.real_tv))
        settings.save(plex_url=self.plex.url, plex_token="secret-token", source="api", machine_id="abc")
        source_api.sync_extract(plexapi.PlexServer(self.plex.url, "secret-token", "c"))
        ingest.ingest()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))

    def sign_in(self, who):
        jar = {}
        self.tv.next_user = who
        code, pin = http_call(self.base, "/api/auth/pin", {}, jar=jar)
        self.assertEqual(code, 200)
        code, res = http_call(self.base, f"/api/auth/pin?id={pin['id']}", jar=jar)
        return code, res, jar

    def enable(self):
        code, _, owner = self.sign_in("owner")
        self.assertEqual(code, 200)
        code, res = http_call(self.base, "/api/auth/settings", {"require_signin": True}, jar=owner)
        self.assertEqual((code, res.get("require_signin")), (200, True), res)
        return owner


class SignInTests(SignInBase):
    def test_off_by_default_everything_is_open(self):
        code, years = http_call(self.base, "/api/years")
        self.assertEqual(code, 200)
        self.assertEqual(len(years["accounts"]), 2)

    def test_turning_it_on_requires_an_owner_session(self):
        # an anonymous LAN visitor cannot switch it on (and so cannot lock the owner out by accident)
        code, res = http_call(self.base, "/api/auth/settings", {"require_signin": True})
        self.assertEqual((code, res["code"]), (400, "owner_signin_needed"))
        # a guest cannot either
        _, _, guest = self.sign_in("guest")
        code, _ = http_call(self.base, "/api/auth/settings", {"require_signin": True}, jar=guest)
        self.assertEqual(code, 400)
        self.enable()

    def test_anonymous_is_blocked_once_enabled(self):
        self.enable()
        for path in ("/api/years", "/api/report?year=2026&account=1"):
            code, res = http_call(self.base, path)
            self.assertEqual((code, res["code"]), (401, "signin_required"), path)
        code, st = http_call(self.base, "/api/setup")
        self.assertNotIn("plex_url", st)                 # server details hidden from the public
        self.assertEqual(http_call(self.base, "/api/status")[1], {"version": st["version"]})
        self.assertEqual(http_call(self.base, "/api/sync", {})[0], 401)

    def test_guest_sees_only_their_own_recap(self):
        self.enable()
        code, res, guest = self.sign_in("guest")
        self.assertEqual((code, res["user"]["is_admin"]), (200, False))
        code, years = http_call(self.base, "/api/years", jar=guest)
        self.assertEqual([a["id"] for a in years["accounts"]], [2])
        self.assertEqual(years["default_account"], 2)
        self.assertEqual(http_call(self.base, "/api/report?year=2026&account=2", jar=guest)[0], 200)
        code, res = http_call(self.base, "/api/report?year=2026&account=1", jar=guest)   # someone else's
        self.assertEqual(code, 403)
        self.assertEqual(http_call(self.base, "/api/sync", {}, jar=guest)[0], 403)        # not an admin
        self.assertNotIn("plex_url", http_call(self.base, "/api/setup", jar=guest)[1])

    def test_owner_sees_everyone(self):
        owner = self.enable()
        code, years = http_call(self.base, "/api/years", jar=owner)
        self.assertEqual(sorted(a["id"] for a in years["accounts"]), [1, 2])
        self.assertEqual(years["default_account"], 1)
        self.assertEqual(http_call(self.base, "/api/report?year=2026&account=2", jar=owner)[0], 200)
        self.assertEqual(http_call(self.base, "/api/sync", {}, jar=owner)[0], 200)
        self.assertIn("plex_url", http_call(self.base, "/api/setup", jar=owner)[1])

    def test_plex_user_without_server_access_is_refused(self):
        self.enable()
        code, res, jar = self.sign_in("stranger")
        self.assertEqual(code, 403)
        self.assertIn("access", res["error"])
        self.assertFalse(jar)                              # no session issued
        self.assertEqual(http_call(self.base, "/api/years", jar=jar)[0], 401)

    def test_sign_out_ends_the_session(self):
        self.enable()
        _, _, guest = self.sign_in("guest")
        self.assertEqual(http_call(self.base, "/api/years", jar=guest)[0], 200)
        token = dict(guest)
        http_call(self.base, "/api/auth/logout", {}, jar=guest)
        self.assertEqual(http_call(self.base, "/api/years", jar=token)[0], 401)   # old cookie is dead server-side

    def test_forged_cookie_is_rejected(self):
        self.enable()
        self.assertEqual(http_call(self.base, "/api/years", jar={"replay_session": "not-a-real-token"})[0], 401)

    def test_plex_tokens_are_never_stored_for_viewers(self):
        self.enable()
        self.sign_in("guest")
        import sqlite3
        c = sqlite3.connect(config.APP_DB)
        cols = [r[1] for r in c.execute("PRAGMA table_info(sessions)")]
        self.assertNotIn("token", cols)
        self.assertEqual({r[0] for r in c.execute("SELECT plex_user_id FROM sessions")}, {777001, 2})
        c.close()

    def test_post_without_csrf_header_is_rejected(self):
        req = urllib.request.Request(self.base + "/api/auth/logout", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 403)

    def test_owner_can_turn_it_off_again(self):
        owner = self.enable()
        code, res = http_call(self.base, "/api/auth/settings", {"require_signin": False}, jar=owner)
        self.assertEqual((code, res["require_signin"]), (200, False))
        self.assertEqual(http_call(self.base, "/api/years")[0], 200)

    def test_environment_override_wins(self):
        config.REQUIRE_SIGNIN = True
        self.addCleanup(lambda: setattr(config, "REQUIRE_SIGNIN", None))
        self.assertEqual(http_call(self.base, "/api/years")[0], 401)
        config.REQUIRE_SIGNIN = False
        self.assertEqual(http_call(self.base, "/api/years")[0], 200)


class FlexibleAccessTests(SignInBase):
    """Automatic mode, link-code sign-in and invite links."""

    def setUp(self):
        super().setUp()
        access._cache.clear()

    def test_auto_mode_switches_on_after_owner_signs_in_once(self):
        code, me = http_call(self.base, "/api/auth/me")
        self.assertEqual((me["mode"], me["claim_needed"], me["signin_required"]), ("auto", True, False))
        self.assertEqual(http_call(self.base, "/api/years")[0], 200)          # still open until the owner claims it
        code, _, owner = self.sign_in("owner")                                 # no toggle: just signing in
        access._cache.clear()
        code, me = http_call(self.base, "/api/auth/me")
        self.assertEqual((me["claim_needed"], me["signin_required"]), (False, True))
        self.assertEqual(http_call(self.base, "/api/years")[0], 401)           # everyone else must now sign in
        self.assertEqual(len(http_call(self.base, "/api/years", jar=owner)[1]["accounts"]), 2)
        _, _, guest = self.sign_in("guest")
        self.assertEqual([a["id"] for a in http_call(self.base, "/api/years", jar=guest)[1]["accounts"]], [2])

    def test_single_user_servers_stay_open(self):
        self.sign_in("owner")
        c = store.connect()
        with c:
            c.execute("DELETE FROM events WHERE account_id=2")
        c.close()
        access._cache.clear()
        self.assertEqual(http_call(self.base, "/api/years")[0], 200)

    def test_open_mode_can_be_chosen_explicitly(self):
        _, _, owner = self.sign_in("owner")
        code, res = http_call(self.base, "/api/auth/settings", {"access_mode": "open"}, jar=owner)
        self.assertEqual((code, res["access_mode"], res["require_signin"]), (200, "open", False))
        self.assertEqual(http_call(self.base, "/api/years")[0], 200)
        http_call(self.base, "/api/auth/settings", {"access_mode": "auto"}, jar=owner)
        self.assertEqual(http_call(self.base, "/api/years")[0], 401)
        self.assertEqual(http_call(self.base, "/api/auth/settings", {"access_mode": "bogus"}, jar=owner)[0], 400)

    def test_environment_access_mode_overrides_settings(self):
        config.ACCESS_MODE = "signin"
        self.addCleanup(lambda: setattr(config, "ACCESS_MODE", None))
        self.assertEqual(http_call(self.base, "/api/years")[0], 401)
        _, _, owner = self.sign_in("owner")
        code, res = http_call(self.base, "/api/auth/settings", {"access_mode": "open"}, jar=owner)
        self.assertEqual(code, 400)

    def test_link_code_sign_in(self):
        self.tv.next_user = "guest"
        jar = {}
        code, pin = http_call(self.base, "/api/auth/pin", {"link": True}, jar=jar)
        self.assertEqual(code, 200)
        self.assertEqual(pin["auth_url"], "https://plex.tv/link")
        self.assertTrue(pin["link_code"])
        code, res = http_call(self.base, f"/api/auth/pin?id={pin['id']}", jar=jar)
        self.assertEqual((code, res["user"]["name"]), (200, "Gus Guest"))
        self.assertIn("replay_session", jar)

    def _owner_and_enable(self):
        _, _, owner = self.sign_in("owner")
        access._cache.clear()
        return owner

    def test_invite_link_gives_exactly_one_account(self):
        owner = self._owner_and_enable()
        code, inv = http_call(self.base, "/api/auth/invites", {"account_id": 2, "label": "Kitchen iPad"}, jar=owner)
        self.assertEqual(code, 200)
        self.assertTrue(inv["path"].startswith("/join/"))
        # only a hash of the link is stored
        import sqlite3
        c = sqlite3.connect(config.APP_DB)
        self.assertNotIn(inv["path"].rsplit("/", 1)[1], str(c.execute("SELECT * FROM invites").fetchall()))
        c.close()
        # opening the link signs that device in as account 2 only
        jar = {}
        req = urllib.request.Request(self.base + inv["path"])
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {
            "redirect_request": lambda *a, **k: None}))
        try:
            opener.open(req, timeout=10)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 302)
            self.assertEqual(e.headers["Location"], "/")
            jar["replay_session"] = e.headers["Set-Cookie"].split("=", 1)[1].split(";")[0]
        self.assertIn("replay_session", jar)
        code, years = http_call(self.base, "/api/years", jar=jar)
        self.assertEqual([a["id"] for a in years["accounts"]], [2])
        self.assertEqual(http_call(self.base, "/api/report?year=2026&account=1", jar=jar)[0], 403)
        self.assertEqual(http_call(self.base, "/api/auth/invites", {"account_id": 1}, jar=jar)[0], 403)  # not an admin
        # the owner can list and revoke it; the device is signed out immediately
        listing = http_call(self.base, "/api/auth/invites", jar=owner)[1]["invites"]
        self.assertEqual((len(listing), listing[0]["label"], listing[0]["account_id"]), (1, "Kitchen iPad", 2))
        self.assertEqual(http_call(self.base, "/api/auth/invites/revoke", {"id": inv["id"]}, jar=owner)[0], 200)
        self.assertEqual(http_call(self.base, "/api/years", jar=jar)[0], 401)
        self.assertEqual(http_call(self.base, inv["path"])[0], 404)           # link no longer works

    def test_invalid_invite_and_validation(self):
        owner = self._owner_and_enable()
        self.assertEqual(http_call(self.base, "/join/not-a-real-token")[0], 404)
        self.assertEqual(http_call(self.base, "/api/auth/invites", {"account_id": 424242}, jar=owner)[0], 400)
        self.assertEqual(http_call(self.base, "/api/auth/invites", {}, jar=owner)[0], 400)
        self.assertEqual(http_call(self.base, "/api/auth/invites")[0], 401)   # anonymous can't even list


class HardeningTests(Base):
    def setUp(self):
        super().setUp()
        store.connect().close()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))

    def headers_of(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            return urllib.request.urlopen(req, timeout=10).headers
        except urllib.error.HTTPError as e:
            return e.headers

    def test_security_headers_on_every_response(self):
        for path in ("/", "/api/status", "/nope"):
            h = self.headers_of(path)
            self.assertIn("default-src 'self'", h["Content-Security-Policy"], path)
            self.assertIn("script-src 'self'", h["Content-Security-Policy"])
            self.assertEqual(h["X-Frame-Options"], "DENY")
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")

    def test_front_end_has_no_inline_scripts_or_handlers(self):
        # the CSP forbids them; this keeps them from creeping back in
        import re
        for f in ("index.html", "app.js", "setup.js"):
            text = (config.WEB_DIR / f).read_text()
            self.assertIsNone(re.search(r"""\son[a-z]+\s*=\s*["']""", text), f"inline handler in {f}")
        html = (config.WEB_DIR / "index.html").read_text()
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html)

    def test_proxied_requests_are_not_treated_as_trusted_lan(self):
        code, res = http_call(self.base, "/api/sync", {}, {"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(code, 403)
        self.assertIn("proxy", res["error"])
        self.assertEqual(http_call(self.base, "/api/sync", {})[0], 200)       # direct LAN request still fine

    def test_proxied_admin_needs_the_password(self):
        config.ADMIN_PASSWORD = "hunter2"
        hdr = {"X-Forwarded-For": "203.0.113.9"}
        self.assertEqual(http_call(self.base, "/api/sync", {}, hdr)[0], 401)
        self.assertEqual(http_call(self.base, "/api/sync", {}, {**hdr, "X-Replay-Admin": "wrong"})[0], 401)
        self.assertEqual(http_call(self.base, "/api/sync", {}, {**hdr, "X-Replay-Admin": "hunter2"})[0], 200)

    def test_https_proxy_gets_secure_cookie(self):
        # use an invite so no plex.tv is needed
        c = store.connect()
        with c:
            c.execute("INSERT INTO accounts VALUES (5,'x')")
            import hashlib
            c.execute("INSERT INTO invites(token_hash, account_id, label, created) VALUES (?,5,'t',1)",
                      (hashlib.sha256(b"tok").hexdigest(),))
        c.close()
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {
            "redirect_request": lambda *a, **k: None}))
        for proto, secure in (("https", True), ("http", False)):
            try:
                opener.open(urllib.request.Request(self.base + "/join/tok", headers={"X-Forwarded-Proto": proto}), timeout=10)
            except urllib.error.HTTPError as e:
                cookie = e.headers["Set-Cookie"]
                self.assertEqual("Secure" in cookie, secure, cookie)
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Lax", cookie)

    def test_personal_link_tokens_are_not_logged(self):
        with self.assertLogs("replay.server", level="INFO") as logs:
            try:
                urllib.request.urlopen(self.base + "/join/super-secret-token-123", timeout=10)
            except urllib.error.HTTPError:
                pass
        text = "\n".join(logs.output)
        self.assertNotIn("super-secret-token-123", text)
        self.assertIn("/join/<redacted>", text)


if __name__ == "__main__":
    unittest.main()

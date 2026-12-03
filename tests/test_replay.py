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

from replay import analytics, config, ingest, plexapi, server, settings, source_api, store, sync  # noqa: E402
import fixtures  # noqa: E402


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
        req = urllib.request.Request(self.base + path, headers=headers or {},
                                     data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get("Content-Type", "").startswith("application/json") else raw)
        except urllib.error.HTTPError as e:
            raw = e.read() or b"{}"
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw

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


if __name__ == "__main__":
    unittest.main()

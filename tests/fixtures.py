"""Synthetic Plex data and a mock Plex Media Server for tests (no real library needed)."""
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# 2026-03-01 12:00:00 UTC
T0 = 1772366400

# ---- library ----
ARTISTS = {1: "Alpha", 2: "Various Artists"}
ALBUMS = {  # id: (artist, title, year)
    10: (1, "First Album", 2019),
    20: (2, "Greatest Compilation", 1995),
}
# id: (album, title, index, guid, duration_ms, original_title)
TRACKS = {
    100: (10, "Track One", 1, "plex://track/g1", 200_000, None),
    101: (10, "Track Two", 2, "plex://track/g2", 210_000, None),
    102: (10, "Long Mix", 3, "plex://track/g3", 3_600_000, None),
    200: (20, "Real Song", 1, "plex://track/shared", 180_000, "Real Band feat. Someone"),
    201: (20, "Other Song", 2, "plex://track/shared", 190_000, "Another Band"),  # shared (bad) GUID
}
ACCOUNTS = {1: "owner", 2: "guest"}

# ---- plays: (view id, account, ratingKey|None, artist, album, title, offset seconds) ----
VIEWS = [
    (1, 1, 100, "Alpha", "First Album", "Track One", 0),
    (2, 1, 200, "Various Artists", "Greatest Compilation", "Real Song", 400),
    (3, 1, None, "Alpha", "First Album", "Track Two", 900),       # id missing: must match by names
    (4, 1, None, "Ghost", "Gone Album", "Vanished", 1500),       # no longer in library: history-only
    (5, 1, 100, "Alpha", "First Album", "Track One", 1505),      # duplicate of #1? no: different time
    (6, 1, 102, "Alpha", "First Album", "Long Mix", 6000),       # long-form
    (7, 2, 101, "Alpha", "First Album", "Track Two", 100),       # another account
]
# a true duplicate record (same account/track, 10 s apart)
VIEWS.append((8, 1, 100, "Alpha", "First Album", "Track One", 1510))


def build_db_extract(path):
    """Write an extract in the same shape the database source produces (no track_id)."""
    from replay import extract_db

    db = sqlite3.connect(path)
    db.executescript(extract_db.SCHEMA)
    for i, n in ARTISTS.items():
        db.execute("INSERT INTO items(id,type,parent_id,guid,title,thumb) VALUES (?,8,NULL,?,?,NULL)",
                   (i, f"plex://artist/{i}", n))
    for i, (ar, t, y) in ALBUMS.items():
        db.execute("INSERT INTO items(id,type,parent_id,guid,title,year) VALUES (?,9,?,?,?,?)",
                   (i, ar, f"plex://album/{i}", t, y))
    for i, (al, t, idx, g, d, orig) in TRACKS.items():
        db.execute("INSERT INTO items(id,type,parent_id,guid,title,idx,original_title) VALUES (?,10,?,?,?,?,?)",
                   (i, al, g, t, idx, orig))
        db.execute("INSERT INTO durations VALUES (?,?)", (i, d))
    for a, n in ACCOUNTS.items():
        db.execute("INSERT INTO accounts VALUES (?,?)", (a, n))
    for vid, acct, rk, ar, al, t, off in VIEWS:
        guid = TRACKS[rk][3] if rk in TRACKS else "plex://track/missing"
        db.execute("INSERT INTO views(id,account_id,guid,library_section_id,grandparent_title,parent_title,title,viewed_at)"
                   " VALUES (?,?,?,?,?,?,?,?)", (vid, acct, guid, 7, ar, al, t, T0 + off))
    db.execute("INSERT INTO meta VALUES ('extracted_at','1')")
    db.commit()
    db.close()


class MockPlex:
    """Just enough of the Plex Media Server HTTP API (JSON), including paging."""

    def __init__(self, token="secret-token"):
        self.token = token
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps({"MediaContainer": obj}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                outer.requests.append(self.path)
                if self.headers.get("X-Plex-Token") != outer.token:
                    return self._json({}, 401)
                p = u.path
                if p == "/identity":
                    return self._json({"machineIdentifier": "abc", "version": "1.99"})
                if p == "/":
                    return self._json({"friendlyName": "Test Plex"})
                if p == "/accounts":
                    return self._json({"Account": [{"id": a, "name": n} for a, n in ACCOUNTS.items()]})
                if p == "/library/sections":
                    return self._json({"Directory": [{"key": "7", "type": "artist", "title": "Music"},
                                                     {"key": "1", "type": "movie", "title": "Movies"}]})
                start, size = int(q.get("X-Plex-Container-Start", 0)), int(q.get("X-Plex-Container-Size", 50))
                if p == "/status/sessions/history/all":
                    if q.get("librarySectionID") != "7":
                        return self._json({"Metadata": [], "totalSize": 0})
                    rows = [v for v in VIEWS if not q.get("viewedAt>=") or T0 + v[6] >= int(q["viewedAt>="])]
                    rows.sort(key=lambda v: -v[6])
                    page = rows[start:start + size]
                    items = [{"historyKey": f"/status/sessions/history/{v[0]}", "ratingKey": str(v[2]) if v[2] else None,
                              "type": "track", "title": v[5], "parentTitle": v[4], "grandparentTitle": v[3],
                              "viewedAt": T0 + v[6], "accountID": v[1], "deviceID": 1} for v in page]
                    for it in items:
                        if it["ratingKey"] is None:
                            del it["ratingKey"]
                    return self._json({"Metadata": items, "totalSize": len(rows)})
                if p == "/library/sections/7/all":
                    t = int(q["type"])
                    if t == 8:
                        items = [{"ratingKey": str(i), "type": "artist", "title": n, "guid": f"plex://artist/{i}",
                                  "Genre": [{"tag": "Rock"}], "thumb": f"/library/metadata/{i}/thumb/1"}
                                 for i, n in ARTISTS.items()]
                    elif t == 9:
                        items = [{"ratingKey": str(i), "type": "album", "title": tt, "parentRatingKey": str(ar),
                                  "year": y, "thumb": f"/library/metadata/{i}/thumb/1"}
                                 for i, (ar, tt, y) in ALBUMS.items()]
                    else:
                        items = [{"ratingKey": str(i), "type": "track", "title": tt, "parentRatingKey": str(al),
                                  "index": idx, "guid": g, "duration": d,
                                  **({"originalTitle": o} if o else {})}
                                 for i, (al, tt, idx, g, d, o) in TRACKS.items()]
                    return self._json({"Metadata": items[start:start + size], "totalSize": len(items)})
                if p == "/photo/:/transcode":
                    body = b"\xff\xd8\xff\xe0FAKEJPEG"
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self._json({}, 404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# plex.tv users used by the sign-in tests. "id" is the plex.tv user id, which Plex also uses as the
# account id in play history (the server owner is always account 1).
TV_USERS = {
    "owner": {"id": 777001, "title": "Olivia Owner", "owned": True, "access": True},
    "guest": {"id": 2, "title": "Gus Guest", "owned": False, "access": True},
    "stranger": {"id": 99, "title": "Sam Stranger", "owned": False, "access": False},
}


class MockTv:
    """A tiny stand-in for plex.tv: PIN sign-in, /user and /resources. Pins are approved instantly."""

    def __init__(self, machine_id="abc"):
        self.machine_id = machine_id
        self.next_user = "owner"
        self._pins = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _user(self):
                tok = self.headers.get("X-Plex-Token", "")
                return TV_USERS.get(tok.replace("tok-", "")) if tok.startswith("tok-") else None

            def do_POST(self):
                if urlparse(self.path).path == "/api/v2/pins":
                    pid = len(outer._pins) + 1
                    outer._pins[pid] = f"tok-{outer.next_user}"
                    return self._send({"id": pid, "code": f"code{pid}"})
                self._send({}, 404)

            def do_GET(self):
                p = urlparse(self.path).path
                if p.startswith("/api/v2/pins/"):
                    pid = int(p.rsplit("/", 1)[1])
                    return self._send({"authToken": outer._pins.get(pid)})
                u = self._user()
                if u is None:
                    return self._send({}, 401)
                if p == "/api/v2/user":
                    return self._send({"id": u["id"], "title": u["title"], "username": u["title"].lower()})
                if p == "/api/v2/resources":
                    if not u["access"]:
                        return self._send([])
                    return self._send([{"provides": "server", "clientIdentifier": outer.machine_id, "owned": u["owned"]}])
                self._send({}, 404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

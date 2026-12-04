"""Read-only audit: where are compilation plays NOT being credited to the real track artist?"""
import re
import sqlite3
from collections import defaultdict

from replay import config, ingest

norm, VARIOUS = ingest.norm, ingest.VARIOUS
app = sqlite3.connect(f"file:{config.APP_DB}?mode=ro", uri=True); app.row_factory = sqlite3.Row
ex = sqlite3.connect(f"file:{config.EXTRACT_DB}?mode=ro", uri=True)

va = [r["key"] for r in app.execute("SELECT key, name FROM artists") if norm(r["name"]) in VARIOUS]
print("1) Plays sitting under a 'Various Artists'-type placeholder (credited to nobody in the rankings)")
if va:
    q = ("SELECT al.title AS album, t.source AS src, COUNT(*) AS n FROM events e JOIN tracks t ON t.key=e.track_key "
         "LEFT JOIN albums al ON al.key=t.album_key WHERE e.dup=0 AND e.artist_key IN (%s) "
         "GROUP BY al.key, t.source ORDER BY n DESC LIMIT 15" % ",".join("?" * len(va)))
    rows = app.execute(q, va).fetchall()
    total = app.execute("SELECT COUNT(*) FROM events e WHERE e.dup=0 AND e.artist_key IN (%s)" % ",".join("?" * len(va)), va).fetchone()[0]
    print(f"   {total} plays in total. Top albums ('history' = no longer in Plex, so no track artist is available):")
    for r in rows:
        print(f"   {r['n']:5d}  [{r['src']}]  {r['album']}")
else:
    print("   none")

print("\n2) Albums that look like compilations but whose album artist is NOT a recognised placeholder")
albums = defaultdict(lambda: {"tracks": 0, "orig": set(), "artist": None, "title": None})
for aid, atitle, artist, orig in ex.execute(
        "SELECT a.id, a.title, ar.title, t.original_title FROM items a "
        "JOIN items t ON t.parent_id=a.id AND t.type=10 LEFT JOIN items ar ON ar.id=a.parent_id AND ar.type=8 "
        "WHERE a.type=9"):
    d = albums[aid]
    d["tracks"] += 1; d["artist"] = artist or ""; d["title"] = atitle
    if orig:
        first = re.split(r"\s+(?:feat\.?|ft\.?|featuring)\s+", orig.strip(), flags=re.I)[0]
        if norm(first):
            d["orig"].add(norm(first))
plays = dict(app.execute("SELECT album_key, COUNT(*) FROM events WHERE dup=0 GROUP BY album_key").fetchall())
hits = []
for aid, d in albums.items():
    if norm(d["artist"]) in VARIOUS:
        continue
    if len(d["orig"]) >= 3 and len(d["orig"]) >= d["tracks"] / 2:
        hits.append((plays.get(f"b{aid}", 0), d))
hits.sort(key=lambda h: -h[0])
if not hits:
    print("   none")
for n, d in hits[:15]:
    print(f"   {n:5d} plays  '{d['title']}' by '{d['artist']}'  ({len(d['orig'])} different track artists in {d['tracks']} tracks)")

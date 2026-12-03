"""Create a compact, consistent, music-only extract of the Plex library database.

Runs on the HOST (not in Docker) as the `plex` user because the Plex database is
in WAL mode and only readable with shared-memory access. The Plex database is
opened strictly read-only (mode=ro); nothing is ever written to it.

Only music data is extracted: playback events of Plex metadata type 10 (tracks)
and the artist/album/track metadata (types 8/9/10) needed to describe them.
Films and TV are never copied.

All reads happen inside a single read transaction, so the extract is a
consistent point-in-time view even while Plex is writing.

Usage (see scripts/refresh.sh):
    sudo -u plex env PLEX_EXTRACT_OUT=/tmp/x.db python3 - < replay/extract.py
"""
import os
import sqlite3
import sys
import time
from urllib.parse import quote

DEFAULT_SRC = (
    "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/"
    "Plug-in Support/Databases/com.plexapp.plugins.library.db"
)
SRC = os.environ.get("PLEX_DB", DEFAULT_SRC)
OUT = os.environ.get("PLEX_EXTRACT_OUT", "plex-extract.db")

SCHEMA = """
CREATE TABLE views(id INTEGER PRIMARY KEY, account_id INT, guid TEXT, library_section_id INT,
  grandparent_title TEXT, parent_title TEXT, title TEXT, viewed_at INT, grandparent_guid TEXT,
  device_id INT, view_type INT);
CREATE TABLE items(id INTEGER PRIMARY KEY, type INT, parent_id INT, guid TEXT, title TEXT, idx INT,
  year INT, originally_available_at INT, tags_genre TEXT, hash TEXT, thumb TEXT, art TEXT,
  deleted_at INT, library_section_id INT, original_title TEXT);
CREATE TABLE durations(metadata_item_id INTEGER PRIMARY KEY, duration INT);
CREATE TABLE accounts(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""


def main():
    t0 = time.time()
    uri = "file:" + quote(SRC) + "?mode=ro"
    src = sqlite3.connect(uri, uri=True, timeout=60, isolation_level=None)
    tmp = OUT + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    out = sqlite3.connect(tmp)
    out.executescript(SCHEMA)

    src.execute("BEGIN")  # one consistent read snapshot
    try:
        rows = src.execute(
            "SELECT id, account_id, guid, library_section_id, grandparent_title, parent_title, title,"
            " viewed_at, grandparent_guid, device_id, view_type"
            " FROM metadata_item_views WHERE metadata_type = 10 AND viewed_at IS NOT NULL"
        ).fetchall()
        out.executemany("INSERT INTO views VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        n_views = len(rows)

        rows = src.execute(
            'SELECT id, metadata_type, parent_id, guid, title, "index", year, originally_available_at,'
            " tags_genre, hash, user_thumb_url, user_art_url, deleted_at, library_section_id, original_title"
            " FROM metadata_items WHERE metadata_type IN (8, 9, 10)"
        ).fetchall()
        out.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        n_items = len(rows)

        rows = src.execute(
            "SELECT metadata_item_id, MAX(duration) FROM media_items"
            " WHERE duration > 0 GROUP BY metadata_item_id"
        ).fetchall()
        out.executemany("INSERT INTO durations VALUES (?,?)", rows)

        rows = src.execute("SELECT id, name FROM accounts").fetchall()
        out.executemany("INSERT INTO accounts VALUES (?,?)", rows)
    finally:
        src.execute("COMMIT")
        src.close()

    out.executemany(
        "INSERT INTO meta VALUES (?,?)",
        [
            ("extracted_at", str(int(time.time()))),
            ("source", SRC),
            ("views", str(n_views)),
            ("items", str(n_items)),
        ],
    )
    out.commit()
    out.close()
    os.replace(tmp, OUT)
    os.chmod(OUT, 0o644)
    print(
        f"extract ok: {n_views} music plays, {n_items} artist/album/track rows "
        f"in {time.time() - t0:.1f}s -> {OUT}"
    )


if __name__ == "__main__":
    try:
        main()
    except sqlite3.Error as exc:
        print(f"extract failed: {exc}", file=sys.stderr)
        sys.exit(1)

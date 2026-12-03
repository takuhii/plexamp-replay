"""Schema and connection helper for the processed application database."""
import sqlite3

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS artists(
  key TEXT PRIMARY KEY, name TEXT NOT NULL, plex_id INT, hash TEXT, thumb TEXT,
  genres TEXT, deleted INT DEFAULT 0, source TEXT DEFAULT 'plex');
CREATE TABLE IF NOT EXISTS albums(
  key TEXT PRIMARY KEY, artist_key TEXT, title TEXT NOT NULL, year INT, plex_id INT,
  hash TEXT, thumb TEXT, genres TEXT, deleted INT DEFAULT 0, source TEXT DEFAULT 'plex');
CREATE TABLE IF NOT EXISTS tracks(
  key TEXT PRIMARY KEY, album_key TEXT, artist_key TEXT, title TEXT NOT NULL, idx INT,
  duration_ms INT, genre TEXT, year INT, plex_id INT, deleted INT DEFAULT 0, source TEXT DEFAULT 'plex');
CREATE TABLE IF NOT EXISTS events(
  view_id INTEGER PRIMARY KEY, account_id INT NOT NULL, ts INT NOT NULL,
  track_key TEXT NOT NULL, album_key TEXT, artist_key TEXT,
  match TEXT NOT NULL,                 -- how the play was linked to the library
  duration_ms INT, duration_src TEXT,  -- plex | estimated
  listened_ms INT, gap_s INT, flags TEXT DEFAULT '', dup INT DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_events_acct_ts ON events(account_id, ts);
CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist_key);
CREATE INDEX IF NOT EXISTS idx_albums_artist ON albums(artist_key);
CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, plex_user_id INT NOT NULL, name TEXT, is_admin INT NOT NULL,
  created INT NOT NULL, expires INT NOT NULL, invite_id INT);
CREATE TABLE IF NOT EXISTS invites(
  id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE NOT NULL, account_id INT NOT NULL,
  label TEXT, created INT NOT NULL, last_used INT, revoked INT NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS reports(
  year INT NOT NULL, account_id INT NOT NULL, generated_at INT NOT NULL,
  partial INT NOT NULL, json TEXT NOT NULL, PRIMARY KEY(year, account_id));
"""


def connect(path=None):
    path = path or config.APP_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    if "invite_id" not in {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}:
        conn.execute("ALTER TABLE sessions ADD COLUMN invite_id INT")  # databases created before invites
    return conn


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))

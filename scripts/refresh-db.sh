#!/usr/bin/env bash
# ADVANCED / OPTIONAL: refresh from Plex's database file instead of the Plex API.
#
# Most people should use the Plex connection in the app (Settings). This script is for
# Linux installs where Plex runs on the same host and you prefer reading its database.
# See docs/database-source.md.
#
#   ./scripts/refresh-db.sh            extract + incremental ingest + refresh reports
#   ./scripts/refresh-db.sh --rebuild  discard processed data and re-import everything
#
# Never writes to the Plex database.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Pick up REPLAY_DATA etc. from .env so this script and Docker agree on where data lives.
if [[ -f "$APP_DIR/.env" ]]; then set -a; . "$APP_DIR/.env"; set +a; fi
case "${REPLAY_DATA:-}" in /*|"") ;; *) REPLAY_DATA="$APP_DIR/$REPLAY_DATA" ;; esac
DATA="${REPLAY_DATA:-$APP_DIR/data}"
BACKUPS="${REPLAY_BACKUPS:-$DATA/backups}"
KEEP="${REPLAY_KEEP_BACKUPS:-14}"
mkdir -p "$DATA" "$BACKUPS"

TMP="/tmp/plex-extract.$$.db"
cleanup() { sudo -n -u plex rm -f "$TMP" "$TMP.tmp" 2>/dev/null || true; }
trap cleanup EXIT

echo "[1/3] Extracting music history from Plex (read-only)..."
# Runs as the plex user because the live database is WAL-mode and only readable that way.
# The script is piped on stdin, so the plex user needs no access to this directory.
sudo -n -u plex env PLEX_EXTRACT_OUT="$TMP" python3 - < "$APP_DIR/replay/extract_db.py"

install -m 644 "$TMP" "$DATA/plex-extract.db"
cp "$TMP" "$BACKUPS/plex-extract-$(date +%F).db"
ls -1t "$BACKUPS"/plex-extract-*.db 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; done

echo "[2/3] Importing into RePlay..."
cd "$APP_DIR"
if [[ "${1:-}" == "--rebuild" ]]; then
  docker compose run --rm --no-deps -T replay python -m replay sync --rebuild
else
  docker compose run --rm --no-deps -T replay python -m replay sync
fi
echo "[3/3] Done."

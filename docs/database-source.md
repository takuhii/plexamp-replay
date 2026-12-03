# Advanced: reading the Plex database instead of the API

PlexAmp RePlay normally talks to your Plex server over its HTTP API (Settings → Connect). That works
for any install and is what almost everyone should use.

The database source is an alternative for **Linux installs where Plex runs on the same machine**.
It reads `com.plexapp.plugins.library.db` directly (read-only) and can be useful if you do not want
to give the app a Plex token, or want an offline copy.

## How it works

`scripts/refresh-db.sh`:

1. Runs `replay/extract_db.py` as the `plex` user (`sudo -n -u plex`) because Plex keeps its database in
   WAL mode and it is only readable that way. The database is opened with `mode=ro` and read in a
   single transaction, so you get a consistent snapshot while Plex is running. Nothing is ever written
   to Plex.
2. Writes a small music-only extract (about 7 MB for ~20,000 plays) to `data/plex-extract.db`, plus a
   dated backup copy in `data/backups/` (newest 14 kept).
3. Runs `python -m replay sync` in the container to import it.

Requirements: Linux, Plex on the same host, `python3` and `sudo` for the host user, and passwordless
`sudo -n -u plex`.

## Artwork

By default artwork comes from the Plex API. In database mode there is no token, so mount Plex's metadata
folder read-only so the app can read artwork files, and add to `docker-compose.yml`:

```yaml
    volumes:
      - ./data:/data
      - "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Metadata:/plex-metadata:ro"
```

The folder must be readable by the container user. Full-size images are served unless Pillow is
installed in the image (`pip install pillow`), in which case small thumbnails are cached.

## Scheduling

```
0 * * * * /path/to/plexamp-replay/scripts/refresh-db.sh >> /path/to/plexamp-replay/data/refresh.log 2>&1
```

## What the database path does about Plex's quirks

* `metadata_item_views.guid` does not uniquely identify a track (shared GUIDs, deleted GUIDs), so plays
  are resolved by GUID, then title, then artist/album/title names, and kept as "history-only" if nothing
  matches.
* `metadata_items.duration` is empty for tracks; real lengths come from `media_items.duration`.
* "Various Artists" albums are credited to the real track artist from `original_title`.

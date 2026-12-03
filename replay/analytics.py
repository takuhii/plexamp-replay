"""Build a RePlay report (JSON-serialisable dict) for one account and one year.

Only music plays are ever present in the application database, so nothing here
can include films or TV. Every figure is computed from stored plays; nothing is
hard-coded. Sections without enough data are returned as None so the front-end
can skip them rather than show misleading numbers.
"""
import math
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config
from .ingest import VARIOUS, norm

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
LONGFORM_MS = config.LONGFORM_MINUTES * 60_000
SESSION_GAP_S = config.SESSION_GAP_MINUTES * 60


def _split_genres(value):
    if not value:
        return []
    return [g.strip() for g in str(value).split("|") if g.strip()]


def _pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def _tz():
    try:
        return ZoneInfo(config.TIMEZONE)
    except Exception:  # unknown tz database entry
        return ZoneInfo("UTC")


def available_years(conn):
    """Years with plays, per account: {account_id: [{year, plays}]}."""
    tz = _tz()
    out = defaultdict(Counter)
    for acct, ts in conn.execute("SELECT account_id, ts FROM events WHERE dup=0"):
        out[acct][datetime.fromtimestamp(ts, tz).year] += 1
    return out


def build_report(conn, year, account_id):
    tz = _tz()
    now = datetime.now(tz)

    artists = {r["key"]: r for r in conn.execute("SELECT * FROM artists")}
    # Compilation placeholders ("Various Artists") are never ranked as artists.
    va_keys = {k for k, a in artists.items() if norm(a["name"]) in VARIOUS}
    albums = {r["key"]: r for r in conn.execute("SELECT * FROM albums")}
    tracks = {r["key"]: r for r in conn.execute("SELECT * FROM tracks")}
    acct_row = conn.execute("SELECT name FROM accounts WHERE id=?", (account_id,)).fetchone()

    rows = conn.execute(
        "SELECT view_id, ts, track_key, album_key, artist_key, duration_ms, listened_ms, flags, match, duration_src "
        "FROM events WHERE account_id=? AND dup=0 ORDER BY ts, view_id", (account_id,)).fetchall()
    if not rows:
        return None

    start = datetime(year, 1, 1, tzinfo=tz)
    end = datetime(year + 1, 1, 1, tzinfo=tz)
    s_ts, e_ts = int(start.timestamp()), int(end.timestamp())
    history = [r for r in rows if r["ts"] < s_ts]
    ev = [r for r in rows if s_ts <= r["ts"] < e_ts]
    if not ev:
        return None
    dups_removed = conn.execute(
        "SELECT COUNT(*) FROM events WHERE account_id=? AND dup=1 AND ts>=? AND ts<?",
        (account_id, s_ts, e_ts)).fetchone()[0]

    local = [datetime.fromtimestamp(r["ts"], tz) for r in ev]
    last_play = local[-1]
    partial = now < end  # the current year is always "to date"
    first_history_ts = rows[0]["ts"]

    def tname(k):
        return tracks[k]["title"] if k in tracks else "Unknown Track"

    def aname(k):
        return artists[k]["name"] if k in artists else "Unknown Artist"

    def bname(k):
        return albums[k]["title"] if k in albums else "Unknown Album"

    def art_artist(k):
        return k if k in artists else None

    # ---------- aggregates ----------
    plays_by_artist, ms_by_artist = Counter(), Counter()
    plays_by_track, plays_by_album, ms_by_album = Counter(), Counter(), Counter()
    month_p, month_ms = [0] * 12, [0] * 12
    dow_p, dow_ms = [0] * 7, [0] * 7
    hour_p = [0] * 24
    heat = [[0] * 24 for _ in range(7)]
    day_plays = Counter()
    artist_months, artist_weeks = defaultdict(set), defaultdict(set)
    artist_tracks = defaultdict(set)
    artist_day = defaultdict(Counter)
    month_artist = [Counter() for _ in range(12)]
    month_track = [Counter() for _ in range(12)]
    track_days = defaultdict(set)
    album_tracks = defaultdict(set)
    first_in_year_track, first_in_year_album = {}, {}
    total_ms = 0
    longform_events = []
    genre_w = Counter()
    genre_covered = 0
    decade_p = Counter()
    decade_covered = 0
    unmatched = estimated = short_gap = 0

    for r, dt in zip(ev, local):
        a, b, t = r["artist_key"], r["album_key"], r["track_key"]
        listened = r["listened_ms"] or 0
        total_ms += listened
        flags = r["flags"] or ""
        if "history-only" in flags:
            unmatched += 1
        if "est-duration" in flags:
            estimated += 1
        if "short-gap" in flags:
            short_gap += 1
        is_long = (r["duration_ms"] or 0) >= LONGFORM_MS
        if is_long:
            longform_events.append(r)

        real_artist = a not in va_keys
        if real_artist:
            plays_by_artist[a] += 1
            ms_by_artist[a] += listened
        plays_by_album[b] += 1
        ms_by_album[b] += listened
        if not is_long:
            plays_by_track[t] += 1
            month_track[dt.month - 1][t] += 1
        month_p[dt.month - 1] += 1
        month_ms[dt.month - 1] += listened
        dow_p[dt.weekday()] += 1
        dow_ms[dt.weekday()] += listened
        hour_p[dt.hour] += 1
        heat[dt.weekday()][dt.hour] += 1
        day_plays[dt.date()] += 1
        if real_artist:
            artist_months[a].add(dt.month)
            iso = dt.isocalendar()
            artist_weeks[a].add((iso[0], iso[1]))
            artist_tracks[a].add(t)
            artist_day[a][dt.date()] += 1
            month_artist[dt.month - 1][a] += 1
        track_days[t].add(dt.date())
        album_tracks[b].add(t)

        # genres: artist genres first (richest), then album, then track tag
        g = _split_genres(artists[a]["genres"]) if a in artists else []
        if not g and b in albums:
            g = _split_genres(albums[b]["genres"])
        if not g and t in tracks:
            g = _split_genres(tracks[t]["genre"])
        if g:
            genre_covered += 1
            for name in g:
                genre_w[name] += 1.0 / len(g)
        y = (albums[b]["year"] if b in albums else None) or (tracks[t]["year"] if t in tracks else None)
        if y and 1900 <= y <= year + 1:
            decade_p[(y // 10) * 10] += 1
            decade_covered += 1

    n = len(ev)
    unique_tracks = len(set(r["track_key"] for r in ev))
    unique_artists = len(plays_by_artist)
    if not plays_by_artist:
        return None
    n_art = sum(plays_by_artist.values())
    unique_albums = len(plays_by_album)

    # ---------- sessions ----------
    sessions = []
    cur = None
    for r in ev:
        dur_s = (r["duration_ms"] or 0) / 1000
        start_t = r["ts"] - dur_s
        if cur and r["ts"] - cur["end"] - dur_s <= SESSION_GAP_S:
            cur["end"] = r["ts"]
            cur["plays"] += 1
        else:
            if cur:
                sessions.append(cur)
            cur = {"start": start_t, "end": r["ts"], "plays": 1}
    if cur:
        sessions.append(cur)
    sess_len = [max(s["end"] - s["start"], 0) for s in sessions]
    sessions_info = None
    if len(sessions) >= 5:
        best = max(sessions, key=lambda s: s["end"] - s["start"])
        sessions_info = {
            "count": len(sessions),
            "avg_ms": int(sum(sess_len) / len(sess_len) * 1000),
            "longest_ms": int((best["end"] - best["start"]) * 1000),
            "longest_date": datetime.fromtimestamp(best["start"], tz).date().isoformat(),
            "longest_plays": best["plays"],
            "gap_minutes": config.SESSION_GAP_MINUTES,
        }

    # ---------- active days / streaks ----------
    days_sorted = sorted(day_plays)
    longest_streak, streak, prev = 0, 0, None
    streak_end = None
    for d in days_sorted:
        streak = streak + 1 if prev and (d - prev).days == 1 else 1
        if streak > longest_streak:
            longest_streak, streak_end = streak, d
        prev = d
    busiest_day, busiest_plays = max(day_plays.items(), key=lambda kv: kv[1])

    # ---------- helpers for rankings ----------
    def art_entry(k, extra=None):
        d = {"key": k, "name": aname(k), "plays": plays_by_artist[k],
             "ms": ms_by_artist[k], "share": _pct(plays_by_artist[k], n),
             "tracks": len(artist_tracks.get(k, ())), "months": len(artist_months.get(k, ()))}
        if extra:
            d.update(extra)
        return d

    def track_entry(k):
        t = tracks.get(k)
        return {"key": k, "name": tname(k), "artist": aname(t["artist_key"]) if t else "",
                "artist_key": t["artist_key"] if t else None,
                "album": bname(t["album_key"]) if t else "", "album_key": t["album_key"] if t else None,
                "plays": plays_by_track[k], "days": len(track_days[k])}

    def album_entry(k):
        b = albums.get(k)
        return {"key": k, "name": bname(k), "artist": aname(b["artist_key"]) if b else "",
                "artist_key": b["artist_key"] if b else None, "year": b["year"] if b else None,
                "plays": plays_by_album[k], "ms": ms_by_album[k], "tracks": len(album_tracks[k])}

    top_artists = [art_entry(k) for k, _ in plays_by_artist.most_common(10)]
    top_artists_time = [art_entry(k) for k, _ in ms_by_artist.most_common(10)]
    top_tracks = [track_entry(k) for k, _ in plays_by_track.most_common(20)]
    top_albums = [album_entry(k) for k, _ in plays_by_album.most_common(10)
                  if k in albums and albums[k]["title"]]

    # ---------- identity ----------
    genres = None
    if genre_covered >= max(20, 0.2 * n):
        total_w = sum(genre_w.values())
        genres = {
            "top": [{"name": g, "plays": round(w), "share": _pct(w, total_w)} for g, w in genre_w.most_common(10)],
            "coverage": _pct(genre_covered, n),
            "source": "Plex metadata (artist genres, falling back to album/track tags)",
        }
    decades = None
    if decade_covered >= max(20, 0.2 * n):
        decades = {
            "items": [{"decade": d, "plays": c, "share": _pct(c, decade_covered)} for d, c in sorted(decade_p.items())],
            "favourite": max(decade_p.items(), key=lambda kv: kv[1])[0],
            "coverage": _pct(decade_covered, n),
        }
    probs = [c / n_art for c in plays_by_artist.values()]
    entropy = -sum(p * math.log(p) for p in probs)
    top5_share = _pct(sum(c for _, c in plays_by_artist.most_common(5)), n)
    diversity = {
        "unique_artists": unique_artists,
        "effective_artists": round(math.exp(entropy), 1),
        "top1_share": top_artists[0]["share"],
        "top5_share": top5_share,
        "plays_per_artist": round(n / unique_artists, 1),
    }
    if top5_share >= 55:
        diversity["label"] = "Devoted: a small circle of artists took most of your year"
    elif unique_artists / n >= 0.25 and top5_share < 25:
        diversity["label"] = "Wide-ranging: your plays were spread across a huge range of artists"
    else:
        diversity["label"] = "Balanced: a core of favourites with plenty of variety around them"

    # ---------- discoveries ----------
    hist_artist_last, hist_artist_first = {}, {}
    hist_artist_n = Counter()
    hist_tracks, hist_albums = set(), set()
    for r in history:
        a = r["artist_key"]
        if a in va_keys:
            continue
        hist_artist_last[a] = r["ts"]
        hist_artist_first.setdefault(a, r["ts"])
        hist_artist_n[a] += 1
        hist_tracks.add(r["track_key"])
        hist_albums.add(r["album_key"])
    has_history = bool(history)
    history_start = datetime.fromtimestamp(first_history_ts, tz).date()
    discoveries = None
    if has_history and len(history) >= 100:
        new_artists = [a for a in plays_by_artist if a not in hist_artist_first]
        new_artists.sort(key=lambda a: -plays_by_artist[a])
        new_albums = [b for b in plays_by_album
                      if b not in hist_albums and len(album_tracks[b]) >= config.MIN_TRACKS_FOR_ALBUM]
        new_albums.sort(key=lambda b: -plays_by_album[b])
        fav = [t for t in plays_by_track if t not in hist_tracks and len(track_days[t]) >= 3]
        fav.sort(key=lambda t: (-len(track_days[t]), -plays_by_track[t]))
        comebacks = []
        first_in_year = {}
        for r in ev:
            first_in_year.setdefault(r["artist_key"], r["ts"])
        for a, ts0 in first_in_year.items():
            if a in hist_artist_last and plays_by_artist[a] >= 3:
                gap = (ts0 - hist_artist_last[a]) / 86400
                if gap >= 180:
                    comebacks.append((gap, a))
        comebacks.sort(reverse=True)
        discoveries = {
            "history_start": history_start.isoformat(),
            "new_artist_count": len(new_artists),
            "new_artists": [art_entry(a, {"first": datetime.fromtimestamp(first_in_year[a], tz).date().isoformat()
                                          if a in first_in_year else None}) for a in new_artists[:8]],
            "new_album_count": len(new_albums),
            "new_albums": [album_entry(b) for b in new_albums[:8]],
            "repeat_favourites": [track_entry(t) for t in fav[:8]],
            "comebacks": [art_entry(a, {"gap_days": int(g)}) for g, a in comebacks[:6]],
            "caveat": f"Based on listening history in Plex since {history_start.strftime('%d %B %Y')}.",
        }

    # ---------- habits ----------
    month_top_artists, month_top_tracks = [], []
    for m in range(12):
        if month_p[m] == 0:
            month_top_artists.append(None)
            month_top_tracks.append(None)
            continue
        month_top_artists.append([
            {"key": k, "name": aname(k), "plays": c, "share": _pct(c, month_p[m])}
            for k, c in month_artist[m].most_common(3)])
        mt = month_track[m].most_common(3)
        month_top_tracks.append([
            {"key": k, "name": tname(k), "artist": aname(tracks[k]["artist_key"]) if k in tracks else "",
             "album_key": tracks[k]["album_key"] if k in tracks else None, "plays": c} for k, c in mt])
    peak_m = max(range(12), key=lambda i: month_p[i])
    fav_d = max(range(7), key=lambda i: dow_p[i])
    peak_h = max(range(24), key=lambda i: hour_p[i])
    habits = {
        "months": [{"month": MONTHS[i], "plays": month_p[i], "ms": month_ms[i]} for i in range(12)],
        "days": [{"day": DAYS[i], "plays": dow_p[i], "ms": dow_ms[i]} for i in range(7)],
        "hours": hour_p,
        "heatmap": heat,
        "peak_month": MONTHS[peak_m], "peak_month_plays": month_p[peak_m],
        "fav_day": DAYS[fav_d], "fav_day_plays": dow_p[fav_d],
        "peak_hour": peak_h,
        "monthly_top_artists": month_top_artists,
        "monthly_top_tracks": month_top_tracks,
        "active_days": len(day_plays),
        "busiest_day": {"date": busiest_day.isoformat(), "plays": busiest_plays},
        "longest_streak": {"days": longest_streak,
                           "ends": streak_end.isoformat() if streak_end else None},
        "night_share": _pct(sum(hour_p[h] for h in (22, 23, 0, 1, 2, 3, 4)), n),
        "morning_share": _pct(sum(hour_p[h] for h in range(5, 10)), n),
        "weekend_share": _pct(dow_p[5] + dow_p[6], n),
    }

    # ---------- loyalty ----------
    weeks_total = max(1, (min(last_play, now).date() - start.date()).days // 7 + 1)
    consistent = sorted((a for a in plays_by_artist if plays_by_artist[a] >= 10),
                        key=lambda a: (-len(artist_weeks[a]), -plays_by_artist[a]))[:5]
    repeat = sorted((a for a in plays_by_artist if plays_by_artist[a] >= 20 and len(artist_tracks[a]) >= 2),
                    key=lambda a: -(plays_by_artist[a] / len(artist_tracks[a])))[:5]
    dominating = []
    for m in range(12):
        if month_p[m] >= 30 and month_artist[m]:
            a, c = month_artist[m].most_common(1)[0]
            if c / month_p[m] >= 0.15:
                dominating.append({"month": MONTHS[m], "key": a, "name": aname(a),
                                   "plays": c, "share": _pct(c, month_p[m])})
    dominating.sort(key=lambda d: -d["share"])
    attention = []
    hist_total = len(history)
    for a, c in plays_by_artist.most_common(40):
        if c < 25:
            continue
        year_share = c / n
        if hist_total >= 300:
            prior_share = hist_artist_n.get(a, 0) / hist_total
            if prior_share == 0:
                attention.append({**art_entry(a), "ratio": None, "note": "brand new to your history"})
            elif year_share / prior_share >= 2:
                attention.append({**art_entry(a), "ratio": round(year_share / prior_share, 1),
                                  "note": "more than usual"})
    attention = attention[:5]
    binge = []
    for a, _ in plays_by_artist.most_common(15):
        d, c = artist_day[a].most_common(1)[0]
        if c >= 8:
            binge.append({"key": a, "name": aname(a), "date": d.isoformat(), "plays": c})
    binge.sort(key=lambda b: -b["plays"])
    loyalty = {
        "consistent": [{**art_entry(a), "weeks": len(artist_weeks[a]), "weeks_total": weeks_total,
                        "months": len(artist_months[a])} for a in consistent],
        "repeat": [{**art_entry(a), "unique_tracks": len(artist_tracks[a]),
                    "per_track": round(plays_by_artist[a] / len(artist_tracks[a]), 1)} for a in repeat],
        "dominating": dominating[:6],
        "attention": attention,
        "binge": binge[:5],
    }

    # ---------- album purist metric ----------
    seq = 0
    for p, r in zip(ev, ev[1:]):
        tp, tr = tracks.get(p["track_key"]), tracks.get(r["track_key"])
        if tp and tr and tp["album_key"] and tp["album_key"] == tr["album_key"] \
                and tp["idx"] and tr["idx"] and tr["idx"] == tp["idx"] + 1:
            seq += 1
    album_flow = _pct(seq, n)

    # ---------- personality ----------
    unique_ratio = unique_tracks / n
    cands = []
    if discoveries:
        cands.append((discoveries["new_artist_count"] / max(unique_artists, 1) / 0.35, "The Explorer",
                      "You kept hunting for something new.",
                      [f"{discoveries['new_artist_count']} artists you'd never played before",
                       f"{unique_artists} artists in total"]))
    cands.append((top5_share / 50, "The Loyalist",
                  "You know what you love and you stick with it.",
                  [f"Your top 5 artists made up {top5_share}% of your plays"]))
    cands.append((plays_by_track.most_common(1)[0][1] / max(n * 0.004, 1) if plays_by_track else 0,
                  "The Replay Addict", "When a track lands, you play it until it's part of you.",
                  [f"'{tname(plays_by_track.most_common(1)[0][0])}' got "
                   f"{plays_by_track.most_common(1)[0][1]} plays"] if plays_by_track else []))
    cands.append((habits["night_share"] / 30, "The Night Owl", "Your best listening starts after dark.",
                  [f"{habits['night_share']}% of plays between 10pm and 5am"]))
    cands.append((habits["morning_share"] / 30, "The Early Bird", "Music is part of how you start the day.",
                  [f"{habits['morning_share']}% of plays between 5am and 10am"]))
    cands.append((habits["weekend_share"] / 45, "The Weekend Warrior", "Saturdays and Sundays are your stage.",
                  [f"{habits['weekend_share']}% of plays on weekends"]))
    if sessions_info:
        cands.append((sessions_info["avg_ms"] / 3_600_000 / 1.5, "The Marathoner",
                      "When you press play, you're in it for the long haul.",
                      [f"Average session: {round(sessions_info['avg_ms'] / 60000)} minutes"]))
    cands.append((album_flow / 40, "The Album Purist", "You listen the way the artist intended: in order.",
                  [f"{album_flow}% of plays continued straight to the next track on the album"]))
    cands.sort(key=lambda c: -c[0])
    if cands[0][0] >= 1:
        score, title, blurb, evidence = cands[0]
    else:
        title, blurb = "The Eclectic", "No single habit defines you. Your taste goes everywhere."
        evidence = [f"{unique_artists} artists across {unique_albums} albums"]
    personality = {"title": title, "blurb": blurb, "evidence": evidence,
                   "also": [c[1] for c in cands[1:3] if c[0] >= 0.8]}

    # ---------- long-form ----------
    longform = None
    if longform_events:
        lf = Counter(r["track_key"] for r in longform_events)
        longform = {
            "plays": len(longform_events),
            "ms": sum(r["listened_ms"] or 0 for r in longform_events),
            "threshold_minutes": config.LONGFORM_MINUTES,
            "top": [{**track_entry(k), "plays": c, "duration_ms": tracks[k]["duration_ms"] if k in tracks else None}
                    for k, c in lf.most_common(5)],
        }

    # ---------- recommendations (from your own library; NOT listening statistics) ----------
    recs = _recommendations(conn, artists, albums, tracks, rows, account_id, genres, top_artists, tname, aname)

    # ---------- assemble ----------
    last_iso = last_play.isoformat()
    meta = {
        "year": year,
        "account": {"id": account_id, "name": (f"Account {account_id}" if config.HIDE_ACCOUNT_NAMES or not acct_row
                                                else acct_row[0] or f"Account {account_id}")},
        "generated_at": int(time.time()),
        "partial": partial,
        "range_start": start.date().isoformat(),
        "range_end": last_iso,
        "label": (f"Year to date: 1 January to {last_play.strftime('%-d %B %Y')}" if partial
                  else f"Complete year: 1 January to 31 December {year}"),
        "timezone": config.TIMEZONE,
    }
    numbers = {
        "plays": n, "ms": total_ms, "hours": round(total_ms / 3_600_000, 1),
        "days_equivalent": round(total_ms / 86_400_000, 1),
        "unique_tracks": unique_tracks, "unique_artists": unique_artists, "unique_albums": unique_albums,
        "sessions": sessions_info, "active_days": len(day_plays),
        "avg_plays_per_active_day": round(n / len(day_plays), 1),
        "avg_minutes_per_active_day": round(total_ms / 60000 / len(day_plays)),
    }
    top = {
        "artists": top_artists, "artists_by_time": top_artists_time,
        "tracks": top_tracks, "albums": top_albums,
        "artist": top_artists[0], "track": top_tracks[0] if top_tracks else None,
        "album": top_albums[0] if top_albums else None,
    }
    quality = {
        "plays": n, "duplicates_removed": dups_removed, "history_only": unmatched,
        "estimated_durations": estimated, "short_gap": short_gap,
        "longform": len(longform_events),
        "note": ("Plex records a play when a track is (nearly) finished, so partial plays can't be "
                 "identified directly. Listening time is capped when plays are closer together than the "
                 "track length."),
    }
    return {"meta": meta, "numbers": numbers, "top": top,
            "identity": {"genres": genres, "decades": decades, "diversity": diversity, "personality": personality},
            "habits": habits, "loyalty": loyalty, "discoveries": discoveries, "longform": longform,
            "recommendations": recs, "quality": quality}


def _recommendations(conn, artists, albums, tracks, rows, account_id, genres, top_artists, tname, aname):
    """Library-based suggestions. Clearly separate from the statistics above."""
    if not genres or not top_artists:
        return None
    played_artists = Counter(r["artist_key"] for r in rows)
    played_tracks = set(r["track_key"] for r in rows)
    wanted = {g["name"]: g["share"] for g in genres["top"][:5]}

    track_count = Counter(t["artist_key"] for t in tracks.values() if not t["deleted"] and t["artist_key"])
    cand = []
    for k, a in artists.items():
        if a["deleted"] or track_count[k] < 4 or played_artists[k] > 2:
            continue
        g = _split_genres(a["genres"])
        score = sum(wanted.get(x, 0) for x in g)
        if score > 0:
            cand.append((score, track_count[k], k, [x for x in g if x in wanted]))
    cand.sort(key=lambda c: (-c[0], -c[1]))
    unplayed = [{"key": k, "name": artists[k]["name"], "tracks": tc,
                 "genres": gl[:3], "plays": played_artists[k]} for _, tc, k, gl in cand[:8]]

    album_tracks = defaultdict(list)
    for k, t in tracks.items():
        if not t["deleted"] and t["album_key"]:
            album_tracks[t["album_key"]].append(k)
    unexplored = []
    top_keys = [a["key"] for a in top_artists]
    for b, a in albums.items():
        if a["artist_key"] in top_keys and not a["deleted"] and len(album_tracks[b]) >= 5 \
                and not any(t in played_tracks for t in album_tracks[b]):
            unexplored.append({"key": b, "name": a["title"], "artist": aname(a["artist_key"]),
                               "artist_key": a["artist_key"], "year": a["year"], "tracks": len(album_tracks[b])})
    unexplored.sort(key=lambda x: top_keys.index(x["artist_key"]))
    if not unplayed and not unexplored:
        return None
    return {"unplayed_artists": unplayed, "unexplored_albums": unexplored[:8],
            "note": ("Suggestions come from your own Plex library and your top genres. They are not "
                     "listening statistics and use no external data.")}


def get_or_build(conn, year, account_id, regenerate=False):
    """Return a stored report, generating (and retaining) it when absent or when regenerating."""
    if not regenerate:
        row = conn.execute("SELECT json FROM reports WHERE year=? AND account_id=?", (year, account_id)).fetchone()
        if row:
            return row[0]
    import json
    report = build_report(conn, year, account_id)
    if report is None:
        return None
    text = json.dumps(report, separators=(",", ":"))
    with conn:
        conn.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?)",
                     (year, account_id, report["meta"]["generated_at"], int(report["meta"]["partial"]), text))
    return text

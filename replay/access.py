"""Who may see which recap.

Modes (Settings, or REPLAY_ACCESS_MODE):
  auto    (default) people sign in with Plex automatically once the server owner has signed in once
          and more than one Plex account has listening history. Single-user servers stay open.
  open    everyone on the network sees everything (the original behaviour).
  signin  always require sign-in.
"""
import time

from . import config, settings, store

MODES = ("auto", "open", "signin")
_cache = {}


def mode():
    if config.ACCESS_MODE in MODES:
        return config.ACCESS_MODE
    if config.REQUIRE_SIGNIN is not None:  # legacy switch
        return "signin" if config.REQUIRE_SIGNIN else "open"
    return settings.load()["access_mode"]


def locked_by_env():
    return config.ACCESS_MODE in MODES or config.REQUIRE_SIGNIN is not None


def accounts_with_plays():
    """Number of Plex accounts that have listening history (cached briefly)."""
    key = str(config.APP_DB)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 10:
        return hit[1]
    conn = store.connect()
    try:
        n = conn.execute("SELECT COUNT(DISTINCT account_id) FROM events WHERE dup=0").fetchone()[0]
    finally:
        conn.close()
    _cache[key] = (time.time(), n)
    return n


def signin_required():
    m = mode()
    if m == "signin":
        return True
    if m == "open":
        return False
    s = settings.load()
    return s["source"] == "api" and s["owner_verified"] and accounts_with_plays() >= 2


def claim_needed():
    """Auto mode would protect recaps, but the owner has not signed in yet to switch it on."""
    s = settings.load()
    return mode() == "auto" and s["source"] == "api" and not s["owner_verified"] and accounts_with_plays() >= 2

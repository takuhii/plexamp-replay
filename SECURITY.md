# Security

PlexAmp RePlay is designed for a **trusted home network**. It has no built-in HTTPS and, unless per-person
sign-in is active, no login. Please read the "Privacy and security" section of the README before exposing it
anywhere beyond your own LAN. Do not port-forward it to the internet.

## Reporting a vulnerability

Please report security problems privately, not in a public issue:

* Use GitHub's **Report a vulnerability** button on the repository's Security tab (private vulnerability
  reporting), or
* open a minimal public issue asking for a private contact, without including details.

Include what you found, how to reproduce it, and the version (shown in Settings and at `/api/status`).
I'll acknowledge reports as soon as I can and credit you in the release notes if you'd like.

## Supported versions

Only the latest release receives fixes. Update with `docker compose pull && docker compose up -d`.

## What the app protects, and how

* Plex is only ever read (HTTP GET). The app never writes to Plex.
* Your Plex token stays on the server (`data/settings.json`, mode `600`) and is never sent to the browser.
  Viewers' Plex tokens are used once to identify them and are not stored.
* State-changing requests require a custom header (CSRF protection); responses carry a strict
  Content-Security-Policy, `X-Frame-Options: DENY` and `nosniff`.
* Personal links and session cookies are stored only as hashes. Link tokens are redacted from logs.
* Behind a reverse proxy, the "trusted LAN" shortcut is disabled: settings changes then need the owner's
  Plex sign-in or `REPLAY_ADMIN_PASSWORD`.
* The container runs as a non-root user with a read-only filesystem and all capabilities dropped.

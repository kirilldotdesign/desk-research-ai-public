"""SPEC 2 part 4: the second step. Jev first decides on the line from the venue's list; an event that may
be for Kirill ("suspect") is then read whole: its own page and the SoundCloud / Bandcamp of its acts.
No model here: plain HTTP. Jev is asked again with what was found.

Suspect (T34): next 14 days, not pushed, no stop question at or above its threshold (clear techno / house /
hip-hop / mainstream is left alone), and one of: close to a threshold (near >= NEAR, as in the radar), Jev saw
almost nothing (text shorter than SHORT), or the venue is in taste.yaml deep_venues. Once per event.
"""

from datetime import datetime, timedelta, timezone

from worker.taste import load, near, norm_artist, stopped

DAYS = 14
NEAR = 0.5
SHORT = 300


def is_deep(venue, deep_venues):
    name = norm_artist(venue)
    return bool(name) and any(norm_artist(v) and norm_artist(v) in name for v in deep_venues)


def suspect(jev, text, venue, taste):
    thresholds = taste["thresholds"]
    if not jev or stopped(jev, thresholds):
        return False
    return near(jev, thresholds) >= NEAR or len((text or "").strip()) < SHORT or is_deep(venue, taste["deep_venues"])


def suspects(conn, taste=None, now=None, limit=None):
    """Rows (finding id, url, venue, text) to read whole, the soonest first."""
    taste = taste or load()
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        """SELECT f.id, m.url, coalesce(m.venue, f.entity), m.text, f.jev
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.enriched_at IS NULL AND f.taste_pushed_at IS NULL
             AND m.starts_at >= %s AND m.starts_at < %s
           ORDER BY m.starts_at""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    out = [(fid, url, venue, text) for fid, url, venue, text, jev in rows if suspect(jev, text, venue, taste)]
    return out[:limit] if limit else out

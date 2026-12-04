"""Collector: visits every active venue once, saves upcoming events, exits."""

import urllib.request
from datetime import datetime, timedelta

import db
from collector.dedup import AGGREGATORS, canonical_venue, find_duplicates
from collector.venues import BERLIN, DETAILS, HIDDEN, PARSERS

SERVICE = "collector"
WINDOW_DAYS = 14  # SPEC decision 2
USER_AGENT = "Mozilla/5.0 (compatible; hamburg-clubnacht/0.1)"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def upcoming(events, now=None):
    """Only events from today to WINDOW_DAYS ahead, without cancelled / sold out / postponed."""
    now = now or datetime.now(BERLIN)
    first = now.replace(hour=0, minute=0, second=0, microsecond=0)
    last = first + timedelta(days=WINDOW_DAYS + 1)
    return [
        e
        for e in events
        if first <= e["starts_at"] < last and not HIDDEN.search(e["title"])
    ]


def cut(text):
    return (text or "").rstrip().endswith("...")


def full_text(conn, kind, event, get=None):
    """SPEC 2 part 3 T31: a text cut with '...' is replaced by the one on the event's own page.
    Asked once per event: a row that already has the whole text is not fetched again.
    The page does not come -> the cut text stays, the event is not lost."""
    detail = DETAILS.get(kind)
    if not detail or not cut(event["text"]):
        return event
    stored = conn.execute("SELECT text FROM materials WHERE url = %s", (event["url"],)).fetchone()
    if stored and stored[0] and not cut(stored[0]):
        return dict(event, text=stored[0])
    try:
        text = detail((get or fetch)(event["url"]))
    except Exception as error:  # noqa: BLE001
        db.log(SERVICE, f"полный текст {event['url']} не пришёл: {error}")
        return event
    return dict(event, text=text) if text and len(text) > len(event["text"]) else event


def save(conn, source_id, run_id, event, from_aggregator=False):
    event = dict(event, venue=canonical_venue(event["venue"]))
    candidates = conn.execute(
        """SELECT m.id, m.venue, m.title, s.kind = ANY(%s)
           FROM materials m JOIN sources s ON s.id = m.source_id
           WHERE m.source_id <> %s AND m.url <> %s
             AND (m.starts_at AT TIME ZONE 'Europe/Berlin')::date = %s""",
        (list(AGGREGATORS), source_id, event["url"], event["starts_at"].date()),
    ).fetchall()
    duplicates = find_duplicates(event, candidates)
    if duplicates:
        if from_aggregator or any(not from_agg for *_, from_agg in duplicates):
            return False  # the event is already there (a venue's own row, or another aggregator first)
        # the venue site wins over aggregators: replace every aggregator row of this event
        for duplicate_id, *_ in duplicates:
            conn.execute("DELETE FROM findings WHERE material_id = %s", (duplicate_id,))
            conn.execute("DELETE FROM materials WHERE id = %s", (duplicate_id,))
    artists = event.get("artists") or []
    links = event.get("links") or None
    row = conn.execute(
        """INSERT INTO materials (source_id, run_id, url, title, text, published_at, starts_at, venue, artists, links)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (url) DO NOTHING RETURNING id""",
        (
            source_id,
            run_id,
            event["url"],
            event["title"],
            event["text"],
            event["starts_at"],
            event["starts_at"],
            event["venue"],
            artists,
            links,
        ),
    ).fetchone()
    if row is None and artists:
        # SPEC 2 v5 T23: events collected before the artists column get them on the next run
        conn.execute("UPDATE materials SET artists = %s WHERE url = %s AND artists IS NULL", (artists, event["url"]))
    if row is None and links:
        # SPEC 2 part 4 T36: events collected before the links column get them on the next run
        conn.execute("UPDATE materials SET links = %s WHERE url = %s AND links IS NULL", (links, event["url"]))
    if row is None and not cut(event["text"]):
        # SPEC 2 part 3 T31: a stored cut text gets the whole one, and Jev is asked again about it
        updated = conn.execute(
            "UPDATE materials SET text = %s WHERE url = %s AND rtrim(text) LIKE '%%...' AND length(text) < length(%s)"
            " RETURNING id",
            (event["text"], event["url"], event["text"]),
        ).fetchone()
        if updated:
            conn.execute(
                "UPDATE findings SET jev = NULL, jev_at = NULL, taste_artist = NULL WHERE material_id = %s",
                (updated[0],),
            )
    return row is not None


def main():
    conn = db.connect()
    db.init_schema(conn)
    run_id = db.start_run(conn, SERVICE)
    total_new = 0
    broken = []  # "Concert News: HTTP Error 403" — shown in the run note, /status and the feed
    try:
        sources = conn.execute(
            "SELECT id, name, kind, url FROM sources WHERE active"
        ).fetchall()
        for source_id, name, kind, url in sources:
            try:
                events = [full_text(conn, kind, e) for e in upcoming(PARSERS[kind](fetch(url)))]
            except Exception as error:
                # one broken source does not stop the run
                db.log(SERVICE, f"источник «{name}» недоступен: {error}")
                broken.append(f"{name}: {str(error)[:80]}")
                continue
            if not events:  # the page came, but nothing was found: layout change or a block page
                broken.append(f"{name}: 0 событий")
            new = sum(save(conn, source_id, run_id, e, kind in AGGREGATORS) for e in events)
            total_new += new
            db.progress_run(
                conn,
                SERVICE,
                run_id,
                total_new,
                f"{name}: событий в окне {len(events)}, новых {new}",
            )
        note = f"новых событий в базе: {total_new}"
        if broken:
            note += "; недоступны: " + "; ".join(broken)
        db.finish_run(conn, SERVICE, run_id, total_new, note)
    except Exception as error:
        db.fail_run(conn, SERVICE, run_id, error)
        raise


if __name__ == "__main__":
    main()

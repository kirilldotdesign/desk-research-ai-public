"""Collector: visits every active venue once, saves upcoming events, exits."""

import re
import urllib.request
from datetime import datetime, timedelta

import db
from collector.dedup import AGGREGATORS, canonical_venue, find_duplicates
from collector.venues import BERLIN, DETAILS, HIDDEN, PARSERS

SERVICE = "collector"
WINDOW_DAYS = 14  # SPEC decision 2
USER_AGENT = "Mozilla/5.0 (compatible; hamburg-clubnacht/0.1)"


CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([A-Za-z0-9_-]+)""", re.IGNORECASE)


def decode(raw, header_charset=None):
    """UTF-8 unless the server or the page's <meta> says otherwise (KOMET: ISO-8859-1, SPEC 2 part 11 T63)."""
    meta = CHARSET.search(raw[:4096])
    charset = header_charset or (meta.group(1).decode("ascii") if meta else "utf-8")
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:  # an unknown name in <meta>
        return raw.decode("utf-8", errors="replace")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return decode(resp.read(), resp.headers.get_content_charset())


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


def carry_over(conn, old_materials, material_id):
    """SPEC 2 part 5 T38: the venue's row replaces aggregator rows of the same event without losing what Kirill
    saw: the finding moves to the venue's row (votes, 'pushed', 'sent' stay; no second push), Jev asks again
    with the venue's text. Several old findings (two aggregators) are merged into one."""
    old = conn.execute(
        """SELECT f.id FROM findings f WHERE f.material_id = ANY(%s)
           ORDER BY f.taste_pushed_at IS NULL, f.sent_at IS NULL,
                    NOT EXISTS (SELECT 1 FROM votes v WHERE v.finding_id = f.id), f.id""",
        (old_materials,),
    ).fetchall()
    own = conn.execute("SELECT id FROM findings WHERE material_id = %s", (material_id,)).fetchone()
    old_ids = [fid for (fid,) in old]
    keep = own[0] if own else (old_ids.pop(0) if old_ids else None)
    if keep and not own:
        conn.execute(
            """UPDATE findings SET material_id = %s, jev = NULL, jev_at = NULL, taste_artist = NULL,
                                   enriched_at = NULL, extra = NULL WHERE id = %s""",
            (material_id, keep),
        )
        conn.execute("UPDATE materials SET status = 'done' WHERE id = %s", (material_id,))  # no second summary
    for other in old_ids:
        conn.execute(
            """INSERT INTO votes (finding_id, chat_id, channel, vote, voted_at)
               SELECT %s, chat_id, channel, vote, voted_at FROM votes WHERE finding_id = %s
               ON CONFLICT (finding_id, chat_id, channel) DO NOTHING""",
            (keep, other),
        )
        conn.execute(
            """UPDATE findings k SET taste_pushed_at = coalesce(k.taste_pushed_at, o.taste_pushed_at),
                                     sent_at = coalesce(k.sent_at, o.sent_at)
               FROM findings o WHERE k.id = %s AND o.id = %s""",
            (keep, other),
        )
        conn.execute("DELETE FROM findings WHERE id = %s", (other,))
    conn.execute("DELETE FROM materials WHERE id = ANY(%s)", (old_materials,))


def read_again(conn, material_ids):
    """SPEC 2 part 9 T59b: links came after the second step had read the event without them — read it again."""
    if material_ids:
        conn.execute("UPDATE findings SET enriched_at = NULL WHERE material_id = ANY(%s)", (material_ids,))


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
    replaced = []
    if duplicates:
        if from_aggregator or any(not from_agg for *_, from_agg in duplicates):
            if event.get("links"):
                # SPEC 2 part 9 T58: the row that is kept gets this source's SoundCloud / Bandcamp links
                # (Golden Pudel Club has none, oh schon hell has the players)
                got = conn.execute(
                    "UPDATE materials SET links = %s WHERE id = ANY(%s) AND (links IS NULL OR links = '{}') RETURNING id",
                    (event["links"], [duplicate_id for duplicate_id, *_ in duplicates]),
                ).fetchall()
                read_again(conn, [material_id for (material_id,) in got])
            if event.get("artists"):
                # SPEC 2 part 10 T61b: the same for the acts (Golden Pudel Club rows had none)
                conn.execute(
                    "UPDATE materials SET artists = %s WHERE id = ANY(%s) AND (artists IS NULL OR artists = '{}')",
                    (event["artists"], [duplicate_id for duplicate_id, *_ in duplicates]),
                )
            return False  # the event is already there (a venue's own row, or another aggregator first)
        # the venue site wins over aggregators: every aggregator row of this event is replaced (after the insert)
        replaced = [duplicate_id for duplicate_id, *_ in duplicates]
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
    if replaced:
        target = row[0] if row else conn.execute("SELECT id FROM materials WHERE url = %s", (event["url"],)).fetchone()[0]
        carry_over(conn, replaced, target)
    if row is None and artists:
        # SPEC 2 v5 T23: events collected before the artists column get them on the next run
        # T61b: rows saved with an empty list ('{}', Golden Pudel Club before T61b) too
        conn.execute(
            "UPDATE materials SET artists = %s WHERE url = %s AND (artists IS NULL OR artists = '{}')",
            (artists, event["url"]),
        )
    if row is None and links:
        # SPEC 2 part 4 T36: events collected before the links column get them on the next run
        got = conn.execute(
            "UPDATE materials SET links = %s WHERE url = %s AND links IS NULL RETURNING id", (links, event["url"])
        ).fetchall()
        read_again(conn, [material_id for (material_id,) in got])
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


def note_source(conn, run_id, source_id, in_window, new, error=None):
    """SPEC 2 part 15 T77: one row per source and run — the overview page shows how each source collects."""
    conn.execute(
        """INSERT INTO source_runs (run_id, source_id, in_window, new, error) VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (run_id, source_id) DO UPDATE SET in_window = EXCLUDED.in_window, new = EXCLUDED.new,
           error = EXCLUDED.error""",
        (run_id, source_id, in_window, new, error),
    )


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
                note_source(conn, run_id, source_id, 0, 0, str(error)[:300])
                continue
            if not events:  # the page came, but nothing was found: layout change or a block page
                broken.append(f"{name}: 0 событий")
            new = sum(save(conn, source_id, run_id, e, kind in AGGREGATORS) for e in events)
            note_source(conn, run_id, source_id, len(events), new)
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

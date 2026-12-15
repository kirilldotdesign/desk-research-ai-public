"""SPEC 2 part 13 T71: "Deine Woche" instead of "Heute nichts knapp daneben".

Kirill 15.12: "keine Vorschläge". The daily radar was empty four days in a row, while three pushed evenings of the
same week (COMBICHRIST, LOVEBOMB, Italian Night) were never mentioned again. When the daily radar has no card, the
10:00 message lists the pushed evenings of the next 7 days without 👎 (and not out as a series, T70), one line each,
with the reason. One evening comes at most twice: the first time, and once more the day before. Nothing to list:
"Heute nichts. Geprüft: N Abende, 7 Tage" — so the silence says how much was looked at.
"""

import html
from datetime import timedelta

from bot import series
from bot.events import BERLIN, event_line
from bot.taste_view import LABELS
from worker import seen
from worker.taste import is_stop

DAYS = 7


def pushed(conn, now):
    """(finding id, starts_at, venue, title, summary, url, taste_artist, jev at push, artists) of the next 7 days:
    pushed, no 👎, series not out."""
    out_series = series.out_keys(conn)
    rows = conn.execute(
        """SELECT f.id, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url, f.taste_artist,
                  coalesce(f.push_jev, f.jev), m.artists
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.taste_pushed_at IS NOT NULL AND m.starts_at >= %s AND m.starts_at < %s
             AND NOT EXISTS (SELECT 1 FROM votes v WHERE v.finding_id = f.id AND v.vote < 0)
           ORDER BY m.starts_at""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    return [row for row in rows if not series.is_out(out_series, row[2], row[3])]


def due(conn, rows, now):
    """The rows to list today: never listed, or listed once and the evening is tomorrow (not listed today yet)."""
    today = now.astimezone(BERLIN).date()
    out = []
    for row in rows:
        listed = conn.execute(
            "SELECT count(*), max(sent_at) FROM week_lines WHERE finding_id = %s", (row[0],)
        ).fetchone()
        count, last = listed
        tomorrow = row[1].astimezone(BERLIN).date() == today + timedelta(days=1)
        if count == 0 or (count == 1 and tomorrow and last.astimezone(BERLIN).date() < today):
            out.append(row)
    return out


def reason(row, thresholds, known):
    """'Warum: …' — the Sameheads act, the DADA DANCE artist or the yes question that pushed it; '' if none."""
    _fid, _starts, _venue, title, _summary, _url, artist, jev, artists = row
    act = seen.match(artists, title, known)
    if act:
        return seen.why_line(act)
    if artist:
        return "Warum: Künstler aus deinem DADA-DANCE-Ordner"
    hits = [(jev.get(q, 0.0), q) for q, t in thresholds.items() if not is_stop(q) and jev and jev.get(q, 0.0) >= t]
    if hits:
        p, q = max(hits)
        return f"Warum: {LABELS.get(q, q)} ({p:.2f})"
    return ""


def checked(conn, now):
    """How many evenings of the next 7 days the bot has."""
    return conn.execute(
        "SELECT count(*) FROM findings f JOIN materials m ON m.id = f.material_id WHERE m.starts_at >= %s AND m.starts_at < %s",
        (now, now + timedelta(days=DAYS)),
    ).fetchone()[0]


def message(conn, now, thresholds, known):
    """(text, finding ids listed) for the 10:00 message of a day without radar cards."""
    rows = due(conn, pushed(conn, now), now)
    if not rows:
        n = checked(conn, now)
        return f"<b>Radar</b>\n\nHeute nichts. Geprüft: {n} {'Abend' if n == 1 else 'Abende'}, {DAYS} Tage.", []
    lines = ["<b>Deine Woche</b>", "", "Heute nichts Neues knapp daneben. Schon vorgeschlagen:"]
    for row in rows:
        fid, starts_at, venue, title, summary, url, *_rest = row
        lines += ["", f'<a href="{html.escape(url)}">{html.escape(event_line(starts_at, venue, title, summary))}</a>']
        why = reason(row, thresholds, known)
        if why:
            lines.append(f"<i>{html.escape(why)}</i>")
    return "\n".join(lines), [row[0] for row in rows]


def note(conn, finding_ids):
    """The evenings just listed (for "at most twice")."""
    for fid in finding_ids:
        conn.execute("INSERT INTO week_lines (finding_id) VALUES (%s)", (fid,))

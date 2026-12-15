"""SPEC 2 part 10 T62: on the day of a Sameheads act's Hamburg show, from 10:00 Hamburg, once a day:
"Heute: …" with the reason — for every such event that was pushed and has no 👎.
Off with `sameheads_reminder: false` in taste.yaml (Kirill 10.12: "beides, kann später ausschalten").
"""

import html
import urllib.error
from datetime import datetime

import db
from bot import push, series
from bot.events import BERLIN, event_line
from worker import seen

SERVICE = "bot"
HOUR = 10


def today_rows(conn, day):
    """(finding id, starts_at, venue, title, summary, url, artists) pushed, on this Hamburg day, no 👎
    (T70: not on another evening of the series either)."""
    out_series = series.out_keys(conn)
    rows = conn.execute(
        """SELECT f.id, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url, m.artists
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.taste_pushed_at IS NOT NULL
             AND (m.starts_at AT TIME ZONE 'Europe/Berlin')::date = %s
             AND NOT EXISTS (SELECT 1 FROM votes v WHERE v.finding_id = f.id AND v.vote < 0)
           ORDER BY m.starts_at""",
        (day,),
    ).fetchall()
    return [row for row in rows if not series.is_out(out_series, row[2], row[3])]


def text(row, act):
    _fid, starts_at, venue, title, summary, url, _artists = row
    line = html.escape(event_line(starts_at, venue, title, summary))
    return f"<b>Heute</b>\n\n<a href=\"{html.escape(url)}\">{line}</a>\n\n{html.escape(seen.why_line(act))}"


def send_today(conn, send, taste=None, now=None):
    """Returns True when today's reminders were handled (sent or nothing to send), noted in runs."""
    taste = taste or push.taste()
    if not taste.get("sameheads_reminder", True):
        return False
    now = (now or datetime.now(BERLIN)).astimezone(BERLIN)
    if now.hour < HOUR:
        return False
    note = f"напоминание за {now:%Y-%m-%d}"
    if conn.execute(
        "SELECT 1 FROM runs WHERE service = 'bot' AND status = 'finished' AND note LIKE %s", (note + "%",)
    ).fetchone():
        return False
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    if not subscribers:
        return False
    known = seen.acts(taste)
    reminders = [(row, act) for row in today_rows(conn, now.date()) if (act := seen.match(row[6], row[3], known))]
    run_id = db.start_run(conn, SERVICE)
    for row, act in reminders:
        for chat_id in subscribers:
            try:
                send(chat_id, text(row, act), [])
            except urllib.error.HTTPError as error:
                db.log(SERVICE, f"напоминание, чат {chat_id}: не доставлено, ответ {error.code}")
    db.finish_run(conn, SERVICE, run_id, len(reminders), f"{note}: {len(reminders)} событий")
    return True

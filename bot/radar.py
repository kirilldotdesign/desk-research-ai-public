"""SPEC 2 v6 T27: radar — once a week the 10 events of the next 7 days that were not pushed
but came closest to a threshold, one message, 👍 / 👎 per line (channel "radar").

Closeness = max over the yes questions of (Jev's probability / that question's threshold).
An event with never >= its threshold ("not for you for sure") and anything already pushed stay out.
A 👍 here means "this should have been pushed": the only way to see what the push misses.
"""

import html
import urllib.error
from datetime import datetime, timedelta

import db
from bot.events import BERLIN, event_line
from bot import push
from bot.push import vote_buttons
from worker.taste import wants_push

SERVICE = "bot"
TITLE = "Radar: knapp daneben"
SIZE = 10
DAYS = 7
WEEKDAY, HOUR = 0, 10  # Monday 10:00 Hamburg (SPEC 2 v6, open question 3)


def closeness(jev, thresholds):
    return max((jev.get(q, 0.0) / t for q, t in thresholds.items() if q != "never" and t > 0), default=0.0)


def pick(conn, thresholds, now=None):
    """Rows (finding id, starts_at, venue, title, summary, url), the closest first, at most SIZE."""
    now = now or datetime.now(BERLIN)
    rows = conn.execute(
        """SELECT f.id, f.jev, f.taste_artist, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.taste_pushed_at IS NULL
             AND m.starts_at >= %s AND m.starts_at < %s""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    scored = [
        (closeness(jev, thresholds), starts_at, (fid, starts_at, venue, title, summary, url))
        for fid, jev, artist, starts_at, venue, title, summary, url in rows
        if jev.get("never", 1.0) < thresholds["never"] and not wants_push(jev, artist, thresholds)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [row for _, _, row in scored[:SIZE]]


def radar_message(rows):
    """(text, keyboard): numbered lines, one 👍 / 👎 row per line."""
    if not rows:
        return f"<b>{TITLE}</b>\n\nDiese Woche nichts knapp daneben.", []
    lines, keyboard = [f"<b>{TITLE}</b>", ""], []
    for n, (fid, starts_at, venue, title, summary, url) in enumerate(rows, 1):
        line = html.escape(event_line(starts_at, venue, title, summary))
        lines.append(f'{n}. <a href="{html.escape(url)}">{line}</a>')
        keyboard.append(vote_buttons(fid, "r", prefix=f"{n} "))
    lines += ["", "👍 = das hätte ich gepusht haben wollen."]
    return "\n".join(lines), keyboard


def send_radar(conn, send, chat_ids, thresholds=None, now=None):
    """Send the radar to the given chats. send(chat_id, text, keyboard). Returns how many events it lists."""
    rows = pick(conn, thresholds or push.taste_thresholds(), now)
    text, keyboard = radar_message(rows)
    for chat_id in chat_ids:
        try:
            send(chat_id, text, keyboard)
        except urllib.error.HTTPError as error:
            db.log(SERVICE, f"радар, чат {chat_id}: не доставлено, ответ {error.code}")
    return len(rows)


def send_weekly(conn, send, thresholds=None, now=None):
    """Monday from 10:00 Hamburg, once: the radar to every subscriber, noted in runs."""
    now = (now or datetime.now(BERLIN)).astimezone(BERLIN)
    if now.weekday() != WEEKDAY or now.hour < HOUR:
        return False
    note = f"радар за {now:%Y-%m-%d}"
    if conn.execute(
        "SELECT 1 FROM runs WHERE service = 'bot' AND status = 'finished' AND note LIKE %s", (note + "%",)
    ).fetchone():
        return False
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    if not subscribers:
        return False
    run_id = db.start_run(conn, SERVICE)
    listed = send_radar(conn, send, subscribers, thresholds, now)
    db.finish_run(conn, SERVICE, run_id, listed, f"{note}: {listed} событий, {len(subscribers)} подписчиков")
    return True

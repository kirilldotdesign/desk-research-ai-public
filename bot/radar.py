"""SPEC 2 v6 T27 / T27b: radar — once a week (and on /radar) the 10 events of the next 7 days that were
not pushed but came closest to a threshold, shown card by card in one message:
"Radar 3/10", the event, why it came close, and [👍] [👎] [weiter ›]. A press stores the vote
(channel "radar") and turns the same message to the next card; after the last one: "Radar durch".

Closeness = max over the yes questions of (Jev's probability / that question's threshold).
An event with any stop question >= RADAR_NEVER ("probably not for you", SPEC 2 part 3 T30/T32) and anything
already pushed stay out.
A 👍 here means "this should have been pushed": the only way to see what the push misses.

No state is kept: a press recomputes the list as of the moment the radar message was sent
(Telegram gives that time with every press), so card N stays card N.
"""

import html
import urllib.error
from datetime import datetime, timedelta, timezone

import db
from bot import push
from bot.events import BERLIN, when
from worker.taste import is_stop, stop_max, wants_push

SERVICE = "bot"
SIZE = 10
DAYS = 7
WEEKDAY, HOUR = 0, 10  # Monday 10:00 Hamburg (SPEC 2 v6, open question 3)
RADAR_NEVER = 0.40  # SPEC 2 part 3 T30: stricter than the push threshold — a near miss must not smell of the stop list
LABELS = {
    "harsh_noise": "Harsh Noise",
    "synth_industrial": "Synth-Punk / Electro-Industrial",
    "pure_regional": "Regional, traditionell",
    "roots_reggae": "Roots Reggae",
    "vintage_dj": "Vintage-DJ",
}
DONE_TEXT = "<b>Radar durch.</b>\n\nDanke! Deine 👍 / 👎 sind gespeichert. Nächster Radar am Montag, sofort: /radar"
EMPTY_TEXT = "<b>Radar</b>\n\nDiese Woche nichts knapp daneben."


def reason(jev, thresholds):
    """(question, probability, threshold) of the question that came closest."""
    questions = [(q, t) for q, t in thresholds.items() if not is_stop(q) and t > 0]
    q, t = max(questions, key=lambda item: jev.get(item[0], 0.0) / item[1])
    return q, jev.get(q, 0.0), t


def closeness(jev, thresholds):
    _q, p, t = reason(jev, thresholds)
    return p / t


def pick(conn, thresholds, now=None):
    """Rows (finding id, starts_at, venue, title, summary, url, jev), the closest first, at most SIZE."""
    now = now or datetime.now(BERLIN)
    rows = conn.execute(
        """SELECT f.id, f.jev, f.taste_artist, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.taste_pushed_at IS NULL
             AND m.starts_at >= %s AND m.starts_at < %s""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    scored = [
        (closeness(jev, thresholds), starts_at, (fid, starts_at, venue, title, summary, url, jev))
        for fid, jev, artist, starts_at, venue, title, summary, url in rows
        if stop_max(jev, thresholds) < RADAR_NEVER and not wants_push(jev, artist, thresholds)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [row for _, _, row in scored[:SIZE]]


def card(rows, index, thresholds):
    """(text, keyboard) for card index (0-based); past the last card: the closing text, no buttons."""
    if not rows:
        return EMPTY_TEXT, []
    if index >= len(rows):
        return DONE_TEXT, []
    fid, starts_at, venue, title, summary, url, jev = rows[index]
    question, p, t = reason(jev, thresholds)
    lines = [
        f"<b>Radar {index + 1}/{len(rows)} · knapp daneben</b>",
        "",
        html.escape(f"{when(starts_at)} · {venue}"),
        f'<a href="{html.escape(url)}">{html.escape(title)}</a>',
    ]
    if summary and summary.strip().lower() != title.strip().lower():
        lines.append(html.escape(summary))
    lines += ["", f"nah an: {html.escape(LABELS.get(question, question))} ({p:.2f} von {t:.2f})"]
    keyboard = [[
        {"text": "👍", "callback_data": f"r+{index}:{fid}"},
        {"text": "👎", "callback_data": f"r-{index}:{fid}"},
        {"text": "weiter ›", "callback_data": f"r>{index}"},
    ]]
    return "\n".join(lines), keyboard


def parse_press(data):
    """'r+3:123' -> (1, 3, 123); 'r-3:123' -> (-1, 3, 123); 'r>3' -> (0, 3, None); else None."""
    if not data or len(data) < 3 or data[0] != "r" or data[1] not in "+->":
        return None
    rest = data[2:]
    if data[1] == ">":
        return (0, int(rest), None) if rest.isdigit() else None
    index, _, fid = rest.partition(":")
    if not (index.isdigit() and fid.isdigit()):
        return None
    return (1 if data[1] == "+" else -1, int(index), int(fid))


def press(conn, chat_id, data, sent_at, thresholds=None):
    """A radar button: store the vote (if any), return (vote, text, keyboard) of the next card. None if foreign."""
    parsed = parse_press(data)
    if not parsed:
        return None
    vote, index, fid = parsed
    if vote:
        conn.execute(
            """INSERT INTO votes (finding_id, chat_id, channel, vote) VALUES (%s, %s, 'radar', %s)
               ON CONFLICT (finding_id, chat_id, channel) DO UPDATE SET vote = EXCLUDED.vote, voted_at = now()""",
            (fid, chat_id, vote),
        )
    thresholds = thresholds or push.taste_thresholds()
    text, keyboard = card(pick(conn, thresholds, sent_at), index + 1, thresholds)
    return vote, text, keyboard


def sent_at(message):
    """When the radar message was sent: Telegram's message date (unix time)."""
    date = message.get("date")
    return datetime.fromtimestamp(date, timezone.utc) if date else None


def send_radar(conn, send, chat_ids, thresholds=None, now=None):
    """Send card 1 to the given chats. send(chat_id, text, keyboard). Returns how many events the radar has."""
    thresholds = thresholds or push.taste_thresholds()
    rows = pick(conn, thresholds, now)
    text, keyboard = card(rows, 0, thresholds)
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

"""SPEC 2 v6 T26: push "Neu nach deinem Geschmack" with 👍 / 👎, votes in the table votes.

One message per event and chat, as soon as Jev has answered and wants_push() says yes.
A vote is stored per event, chat and channel (push / radar); pressing again changes it.
The votes only pile up here: the thresholds stay in taste.yaml (learning is the next spec).
"""

import html
import json
import urllib.error
from functools import lru_cache

import db
from bot.events import event_line
from worker.taste import load, seen, wants_push

SERVICE = "bot"
TITLE = "Neu nach deinem Geschmack"
CHANNELS = {"p": "push", "r": "radar"}
VOTES = {"+": 1, "-": -1}
DONE = " gemerkt"


@lru_cache(maxsize=1)
def taste():
    return load()


def taste_thresholds():
    return taste()["thresholds"]


def vote_buttons(finding_id, channel="p", prefix=""):
    """One keyboard row: [👍] [👎]. callback_data 'v' + channel + sign + finding id, e.g. 'vp+123'."""
    return [
        {"text": f"{prefix}👍", "callback_data": f"v{channel}+{finding_id}"},
        {"text": f"{prefix}👎", "callback_data": f"v{channel}-{finding_id}"},
    ]


def parse_vote(data):
    """'vp+123' -> ('push', 1, 123); anything else -> None."""
    if not data or len(data) < 4 or data[0] != "v" or data[1] not in CHANNELS or data[2] not in VOTES:
        return None
    if not data[3:].isdigit():
        return None
    return CHANNELS[data[1]], VOTES[data[2]], int(data[3:])


def marked(keyboard, data):
    """The keyboard after a press: the pressed button says 'gemerkt', its neighbour goes back to normal."""
    rows = []
    for row in keyboard:
        if any(button.get("callback_data") == data for button in row):
            row = [
                dict(button, text=button["text"].removesuffix(DONE) + (DONE if button["callback_data"] == data else ""))
                for button in row
            ]
        rows.append(row)
    return rows


def push_text(starts_at, venue, title, summary, url):
    line = html.escape(event_line(starts_at, venue, title, summary))
    return f"<b>{TITLE}</b>\n\n<a href=\"{html.escape(url)}\">{line}</a>"


def waits_for_second_step(jev, text, venue, enriched_at, thresholds):
    """SPEC 2 part 5 T41: a suspect not read whole yet is not pushed — the event page may say techno."""
    from worker.enrich import suspect

    return enriched_at is None and suspect(jev, text, venue, dict(taste(), thresholds=thresholds))


def candidates(conn, thresholds):
    """Upcoming events Jev has answered, not pushed yet, that pass wants_push() and are not waiting
    for the second step."""
    rows = conn.execute(
        """SELECT f.id, f.jev, f.taste_artist, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url,
                  m.text, f.enriched_at
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.taste_pushed_at IS NULL AND m.starts_at >= now()
           ORDER BY m.starts_at"""
    ).fetchall()
    return [
        row[:8]
        for row in rows
        if wants_push(row[1], row[2], thresholds) and not waits_for_second_step(row[1], row[8], row[4], row[9], thresholds)
    ]


def push_new(conn, send, thresholds=None):
    """Send every new match to every subscriber, once. send(chat_id, text, keyboard). Returns pushes made."""
    thresholds = thresholds or taste_thresholds()
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    if not subscribers:
        return 0
    pushed = 0
    for finding_id, _jev, _artist, starts_at, venue, title, summary, url in candidates(conn, thresholds):
        text = push_text(starts_at, venue, title, summary, url)
        for chat_id in subscribers:
            try:
                send(chat_id, text, [vote_buttons(finding_id)])
            except urllib.error.HTTPError as error:
                db.log(SERVICE, f"пуш по вкусу, чат {chat_id}: не доставлено, ответ {error.code}")
        conn.execute("UPDATE findings SET taste_pushed_at = now(), push_jev = jev WHERE id = %s", (finding_id,))
        db.log(SERVICE, f"пуш по вкусу: {title}")
        pushed += 1
    return pushed


def store_vote(conn, finding_id, chat_id, channel, vote, shown=None, thresholds=None):
    """SPEC 2 part 5 T39: the vote with what Kirill saw (shown: Jev's answers on the card / in the push;
    default: the answers at push time, else the current ones). Pressing again changes the vote, not the snapshot."""
    if shown is None:
        row = conn.execute("SELECT coalesce(push_jev, jev) FROM findings WHERE id = %s", (finding_id,)).fetchone()
        shown = row[0] if row else None
    snapshot = seen(shown, thresholds or taste_thresholds())
    conn.execute(
        """INSERT INTO votes (finding_id, chat_id, channel, vote, seen) VALUES (%s, %s, %s, %s, %s::jsonb)
           ON CONFLICT (finding_id, chat_id, channel)
           DO UPDATE SET vote = EXCLUDED.vote, voted_at = now(), seen = coalesce(votes.seen, EXCLUDED.seen)""",
        (finding_id, chat_id, channel, vote, None if snapshot is None else json.dumps(snapshot)),
    )


def record_vote(conn, chat_id, data):
    """Store the vote from a button. Returns (channel, vote, finding id) or None for a foreign button."""
    parsed = parse_vote(data)
    if not parsed:
        return None
    channel, vote, finding_id = parsed
    store_vote(conn, finding_id, chat_id, channel, vote)
    return parsed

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
from bot import series, why
from worker import learn, seen as seen_acts
from worker.taste import evidence, load, seen, stopped, wants_push

SERVICE = "bot"
TITLE = "Neu nach deinem Geschmack"
CHANNELS = {"p": "push", "r": "radar"}
VOTES = {"+": 1, "-": -1}
DONE = " gemerkt"
# SPEC 2 part 6 T44: what a vote means is on the button; 👍 = "would go if I had time"
UP, DOWN = "👍 würde hingehen", "👎 nicht meins"
MARK = " ✓"
REASONS = {"M": ("musik", "Musik"), "F": ("format", "Format/Jam"), "T": ("termin", "Termin/Preis")}


@lru_cache(maxsize=1)
def taste():
    return load()


def taste_thresholds():
    return taste()["thresholds"]


def current_thresholds(conn):
    """SPEC 2 part 6 T50 / T51: taste.yaml with the changes Kirill accepted and the check let through."""
    from worker import changes

    return changes.thresholds(conn, taste_thresholds())


def vote_buttons(finding_id, channel="p", prefix=""):
    """One keyboard row: [👍 würde hingehen] [👎 nicht meins]. callback_data 'v' + channel + sign + id, e.g. 'vp+123'."""
    return [
        {"text": f"{prefix}{UP}", "callback_data": f"v{channel}+{finding_id}"},
        {"text": f"{prefix}{DOWN}", "callback_data": f"v{channel}-{finding_id}"},
    ]


def reason_buttons(finding_id):
    """T44: after 👎 — [Musik] [Format/Jam] [Termin/Preis]; callback_data 'w' + code + finding id, e.g. 'wM123'."""
    return [{"text": label, "callback_data": f"w{code}{finding_id}"} for code, (_r, label) in REASONS.items()]


def parse_reason(data):
    """'wM123' -> ('musik', 123); anything else -> None."""
    if not data or len(data) < 3 or data[0] != "w" or data[1] not in REASONS or not data[2:].isdigit():
        return None
    return REASONS[data[1]][0], int(data[2:])


def record_reason(conn, chat_id, data, channel="push"):
    """T44: store why a 👎 (on the vote of this event, chat and channel). Returns (reason, finding id) or None."""
    parsed = parse_reason(data)
    if not parsed:
        return None
    reason, finding_id = parsed
    conn.execute(
        "UPDATE votes SET reason = %s WHERE finding_id = %s AND chat_id = %s AND channel = %s",
        (reason, finding_id, chat_id, channel),
    )
    return parsed


def parse_vote(data):
    """'vp+123' -> ('push', 1, 123); anything else -> None."""
    if not data or len(data) < 4 or data[0] != "v" or data[1] not in CHANNELS or data[2] not in VOTES:
        return None
    if not data[3:].isdigit():
        return None
    return CHANNELS[data[1]], VOTES[data[2]], int(data[3:])


def _plain(text):
    return text.removesuffix(MARK).removesuffix(DONE)


def marked(keyboard, data):
    """The keyboard after a press: the pressed button gets ✓, its neighbours go back to normal.
    T44: after 👎 the reasons appear in a second row, after 👍 they go away."""
    rows = []
    for row in keyboard:
        if any(button.get("callback_data") == data for button in row):
            row = [
                dict(button, text=_plain(button["text"]) + (MARK if button["callback_data"] == data else ""))
                for button in row
            ]
        elif parse_vote(data) and all(parse_reason(button.get("callback_data")) for button in row):
            continue  # the old reason row: rebuilt below if this is a 👎
        rows.append(row)
    vote = parse_vote(data)
    if vote and vote[1] < 0 and vote[0] == "push":
        rows.append(reason_buttons(vote[2]))
    return rows


def push_text(starts_at, venue, title, summary, url, dna="", why_line=""):
    line = html.escape(event_line(starts_at, venue, title, summary))
    text = f"<b>{TITLE}</b>\n\n<a href=\"{html.escape(url)}\">{line}</a>"
    text += f"\n\n{html.escape(why_line)}" if why_line else ""  # SPEC 2 part 10 T61: Sameheads
    return text + (f"\n\n<i>{html.escape(dna)}</i>" if dna else "")  # SPEC 2 part 6 T48


def waits_for_second_step(jev, text, venue, enriched_at, thresholds, dna_words=None, title=""):
    """SPEC 2 part 5 T41: a suspect not read whole yet is not pushed — the event page may say techno."""
    from worker.enrich import suspect

    return enriched_at is None and suspect(jev, text, venue, dict(taste(), thresholds=thresholds), dna_words, title)


def sameheads_act(jev, artists, title, thresholds, known):
    """SPEC 2 part 10 T61: an act from the Sameheads snapshot, and no stop question at its threshold."""
    act = seen_acts.match(artists, title, known)
    return act if act and jev and not stopped(jev, thresholds) else None


def candidates(conn, thresholds):
    """Upcoming events Jev has answered, not pushed yet, that pass wants_push() (or have an act from Sameheads,
    T61) and are not waiting for the second step. Rows: 8 event fields + the Sameheads act or None."""
    rows = conn.execute(
        """SELECT f.id, f.jev, f.taste_artist, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url,
                  m.text, f.enriched_at, f.extra, m.artists
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.taste_pushed_at IS NULL AND m.starts_at >= now()
           ORDER BY m.starts_at"""
    ).fetchall()
    dna_words = learn.liked(conn)
    known = seen_acts.acts(taste())
    out_series = series.out_keys(conn)  # SPEC 2 part 13 T70: 👎 = the whole series
    out = []
    for row in rows:
        if series.is_out(out_series, row[4], row[5]):
            continue
        if waits_for_second_step(row[1], row[8], row[4], row[9], thresholds, dna_words, row[5]):
            continue
        act = sameheads_act(row[1], row[11], row[5], thresholds, known)
        # T55: no evidence -> radar; an act from Sameheads is evidence enough
        if act or (wants_push(row[1], row[2], thresholds) and evidence(row[1], row[2], thresholds, row[5], row[8], row[10])):
            out.append(tuple(row[:8]) + (act,))
    return out


def push_new(conn, send, thresholds=None):
    """Send every new match to every subscriber, once. send(chat_id, text, keyboard). Returns pushes made."""
    thresholds = thresholds or current_thresholds(conn)
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    if not subscribers:
        return 0
    pushed = 0
    rows = candidates(conn, thresholds)
    found = learn.event_matches(conn, [row[0] for row in rows])  # T48: "passt zu deiner DNA: Oud"
    for finding_id, _jev, _artist, starts_at, venue, title, summary, url, act in rows:
        why_line = seen_acts.why_line(act) if act else ""
        text = push_text(starts_at, venue, title, summary, url, learn.dna_line(found.get(finding_id)), why_line)
        for chat_id in subscribers:
            try:
                sent = send(chat_id, text, [vote_buttons(finding_id)])
                why.remember(conn, chat_id, sent, finding_id, "push", "push")  # T52: a reply is the why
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
    snapshot = seen(shown, thresholds or current_thresholds(conn))
    conn.execute(
        """INSERT INTO votes (finding_id, chat_id, channel, vote, seen) VALUES (%s, %s, %s, %s, %s::jsonb)
           ON CONFLICT (finding_id, chat_id, channel)
           DO UPDATE SET vote = EXCLUDED.vote, voted_at = now(), seen = coalesce(votes.seen, EXCLUDED.seen)""",
        (finding_id, chat_id, channel, vote, None if snapshot is None else json.dumps(snapshot)),
    )
    series.mark(conn, finding_id, chat_id, vote)  # SPEC 2 part 13 T70


def record_vote(conn, chat_id, data):
    """Store the vote from a button. Returns (channel, vote, finding id) or None for a foreign button."""
    parsed = parse_vote(data)
    if not parsed:
        return None
    channel, vote, finding_id = parsed
    store_vote(conn, finding_id, chat_id, channel, vote)
    return parsed

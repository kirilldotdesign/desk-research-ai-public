"""SPEC 2 v6 T27 / T27b: radar — on /radar the 10 events of the next 7 days that were
not pushed but came closest to a threshold, shown card by card in one message:
"Radar 3/10", the event, why it came close, and [👍] [👎] [weiter ›]. A press stores the vote
(channel "radar") and turns the same message to the next card; after the last one: "Radar durch".

Closeness = max over the yes questions of (Jev's probability / that question's threshold).
An event with any stop question >= RADAR_NEVER ("probably not for you", SPEC 2 part 3 T30/T32) and anything
already pushed stay out. T57: so do events Jev knew nothing about (no evidence, worker/taste.evidence).
A 👍 here means "this should have been pushed": the only way to see what the push misses.

SPEC 2 part 5 T40: the list is frozen when the radar is sent (radar_cards, with Jev's answers as shown);
the buttons carry the radar's number and walk that list, so no card is skipped when an event is asked again.
Buttons of radars sent before T40 (no number) recompute the list as of the message's time, as before.

SPEC 2 part 9 T56: every day from 10:00 Hamburg, once, a daily radar of 5 cards — only events not shown in an
earlier radar and not voted on, and not further than FLOOR below a threshold; none left: one line, not silence.
SPEC 2 part 13 T71: that line is "Deine Woche" — the pushed evenings of the week (bot/week.py).
"""

import html
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import db
from bot import push, series, week, why
from bot.events import BERLIN, when
from worker import learn, seen
from worker.taste import evidence, is_stop, stop_max, wants_push

SERVICE = "bot"
SIZE = 10
DAILY_SIZE = 5  # SPEC 2 part 9 T56
DAYS = 7
HOUR = 10  # every day from 10:00 Hamburg (T56; before: Monday 10:00)
FLOOR = 0.25  # T56: the daily radar leaves out events more than this below every yes threshold
BOOST = 0.05  # SPEC 2 part 6 T49: a DNA word with 2+ 👍 lifts the event in the radar (once, not per word)
RADAR_NEVER = 0.40  # SPEC 2 part 3 T30: stricter than the push threshold — a near miss must not smell of the stop list
LABELS = {
    "harsh_noise": "Harsh Noise",
    "synth_industrial": "Synth-Punk / Electro-Industrial",
    "pure_regional": "Regional, traditionell",
    "roots_reggae": "Roots Reggae",
    "vintage_dj": "Vintage-DJ",
}
DONE_TEXT = "<b>Radar durch.</b>\n\nDanke! Deine 👍 / 👎 sind gespeichert. Nächster Radar morgen, sofort: /radar"
EMPTY_TEXT = "<b>Radar</b>\n\nDiese Woche nichts knapp daneben."


def reason(jev, thresholds):
    """(question, probability, threshold) of the question that came closest."""
    questions = [(q, t) for q, t in thresholds.items() if not is_stop(q) and t > 0]
    q, t = max(questions, key=lambda item: jev.get(item[0], 0.0) / item[1])
    return q, jev.get(q, 0.0), t


def closeness(jev, thresholds):
    _q, p, t = reason(jev, thresholds)
    return p / t


def above_floor(jev, thresholds):
    """T56: some yes question no further than FLOOR below its threshold."""
    return any(jev.get(q, 0.0) >= t - FLOOR for q, t in thresholds.items() if not is_stop(q))


def shown_or_voted(conn):
    """T56: finding ids already in a radar or with a vote — the daily radar does not bring them again."""
    rows = conn.execute(
        "SELECT finding_id FROM radar_cards WHERE finding_id IS NOT NULL UNION SELECT finding_id FROM votes"
    ).fetchall()
    return {row[0] for row in rows}


def pick(conn, thresholds, now=None, size=SIZE, fresh=False):
    """Rows (finding id, starts_at, venue, title, summary, url, jev), the closest first, at most size.
    fresh (the daily radar, T56): nothing shown or voted before, nothing below FLOOR."""
    now = now or datetime.now(BERLIN)
    skip = shown_or_voted(conn) if fresh else set()
    rows = conn.execute(
        """SELECT f.id, f.jev, f.taste_artist, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url,
                  concat_ws(E'\n', m.title, m.text, f.extra), m.text, f.extra
           FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.jev IS NOT NULL AND f.taste_pushed_at IS NULL
             AND m.starts_at >= %s AND m.starts_at < %s""",
        (now, now + timedelta(days=DAYS)),
    ).fetchall()
    strong = learn.liked(conn, at_least=learn.STAGE_RADAR)
    out_series, own_vote = series.out_keys(conn), series.voted(conn)  # SPEC 2 part 13 T70: 👎 = the whole series
    scored = [
        (closeness(jev, thresholds) + (BOOST if strong and learn.matches(text, strong, limit=1) else 0.0),
         starts_at, (fid, starts_at, venue, title, summary, url, jev))
        for fid, jev, artist, starts_at, venue, title, summary, url, text, own, extra in rows
        if stop_max(jev, thresholds) < RADAR_NEVER
        and fid not in skip
        and (fid in own_vote or not series.is_out(out_series, venue, title))
        and (not fresh or above_floor(jev, thresholds))
        # SPEC 2 part 9 T57: only with evidence (as a push, T55); a match with evidence is a push, not a card
        and evidence(jev, artist, thresholds, title, own, extra)
        and not wants_push(jev, artist, thresholds)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [row for _, _, row in scored[:size]]


def card(rows, index, thresholds, radar_id=None, dna=None):
    """(text, keyboard) for card index (0-based); past the last card: the closing text, no buttons.
    dna: {finding id: [liked DNA words]} — named on the card (SPEC 2 part 6 T48)."""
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
    if dna and dna.get(fid):
        lines.append(f"<i>{html.escape(learn.dna_line(dna[fid]))}</i>")
    at = f"{radar_id}.{index}" if radar_id else f"{index}"
    keyboard = [
        [{"text": push.UP, "callback_data": f"r+{at}:{fid}"}, {"text": push.DOWN, "callback_data": f"r-{at}:{fid}"}],
        [{"text": "weiter ›", "callback_data": f"r>{at}"}],
    ]
    return "\n".join(lines), keyboard


def why_not(rows, index, thresholds, radar_id, dna=None):
    """T44: after 👎 the same card asks why: [Musik] [Format/Jam] [Termin/Preis] / [weiter ›]."""
    text, _keyboard = card(rows, index, thresholds, radar_id, dna)
    fid = rows[index][0]
    at = f"{radar_id}.{index}" if radar_id else f"{index}"
    reasons = [{"text": label, "callback_data": f"r{code}{at}:{fid}"} for code, (_r, label) in push.REASONS.items()]
    return text + "\n\n<i>👎 gemerkt. Was hat nicht gepasst?</i>", [reasons, [{"text": "weiter ›", "callback_data": f"r>{at}"}]]


def _position(text):
    """'7.3' -> (7, 3) (radar 7, card 3); '3' -> (None, 3) (before T40); else None."""
    radar_id, dot, index = text.rpartition(".")
    if not index.isdigit() or (dot and not radar_id.isdigit()):
        return None
    return (int(radar_id) if dot else None), int(index)


def parse_press(data):
    """(vote, card, finding id, radar number, reason): 'r+7.3:123' -> (1, 3, 123, 7, None);
    'r-3:123' -> (-1, 3, 123, None, None); 'r>7.3' -> (0, 3, None, 7, None);
    'rM7.3:123' -> (0, 3, 123, 7, 'musik') (T44: why 👎); else None."""
    if not data or len(data) < 3 or data[0] != "r" or data[1] not in "+->" + "".join(push.REASONS):
        return None
    rest = data[2:]
    if data[1] == ">":
        at = _position(rest)
        return (0, at[1], None, at[0], None) if at else None
    head, _, fid = rest.partition(":")
    at = _position(head)
    if not (at and fid.isdigit()):
        return None
    if data[1] in push.REASONS:
        return (0, at[1], int(fid), at[0], push.REASONS[data[1]][0])
    return (1 if data[1] == "+" else -1, at[1], int(fid), at[0], None)


def freeze(conn, rows):
    """T40: store the cards of a radar being sent; returns its number."""
    radar_id = conn.execute("SELECT nextval('radar_ids')").fetchone()[0]
    for position, (fid, *_rest, jev) in enumerate(rows):
        conn.execute(
            "INSERT INTO radar_cards (radar_id, position, finding_id, jev) VALUES (%s, %s, %s, %s::jsonb)",
            (radar_id, position, fid, json.dumps(jev)),
        )
    return radar_id


def frozen(conn, radar_id):
    """The cards of a sent radar, in order, with the answers as shown. A card whose event is gone is left out."""
    return conn.execute(
        """SELECT c.finding_id, m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url, c.jev
           FROM radar_cards c JOIN findings f ON f.id = c.finding_id JOIN materials m ON m.id = f.material_id
           WHERE c.radar_id = %s ORDER BY c.position""",
        (radar_id,),
    ).fetchall()


def press(conn, chat_id, data, sent_at, thresholds=None):
    """A radar button: store the vote (if any), return (vote, text, keyboard) of the next card. None if foreign."""
    parsed = parse_press(data)
    if not parsed:
        return None
    vote, index, fid, radar_id, reason = parsed
    thresholds = thresholds or push.current_thresholds(conn)
    rows = frozen(conn, radar_id) if radar_id else pick(conn, thresholds, sent_at)
    if vote:
        shown = next((jev for row_fid, *_rest, jev in rows if row_fid == fid), None)
        push.store_vote(conn, fid, chat_id, "radar", vote, shown=shown, thresholds=thresholds)
    if reason:
        conn.execute(
            "UPDATE votes SET reason = %s WHERE finding_id = %s AND chat_id = %s AND channel = 'radar'",
            (reason, fid, chat_id),
        )
    dna = learn.event_matches(conn, [row[0] for row in rows])
    if vote < 0 and index < len(rows):  # T44: the same card asks why, then goes on
        text, keyboard = why_not(rows, index, thresholds, radar_id, dna)
        return vote, text, keyboard
    text, keyboard = card(rows, index + 1, thresholds, radar_id, dna)
    if vote or reason:  # SPEC 2 part 7 T52: the next card offers to say why about the last vote
        keyboard = keyboard + [[why.button(fid, "radar")]]
    return vote, text, keyboard


def sent_at(message):
    """When the radar message was sent: Telegram's message date (unix time)."""
    date = message.get("date")
    return datetime.fromtimestamp(date, timezone.utc) if date else None


def send_radar(conn, send, chat_ids, thresholds=None, now=None, size=SIZE, fresh=False):
    """Send card 1 to the given chats. send(chat_id, text, keyboard). Returns how many events the radar has."""
    thresholds = thresholds or push.current_thresholds(conn)
    rows = pick(conn, thresholds, now, size, fresh)
    radar_id = freeze(conn, rows) if rows else None
    text, keyboard = card(rows, 0, thresholds, radar_id, learn.event_matches(conn, [row[0] for row in rows]))
    listed = []
    if not rows and fresh:  # T56: a day without near misses says so — silence looks like a breakdown
        # SPEC 2 part 13 T71: "Deine Woche" — the pushed evenings of the week; nothing: how much was checked
        text, listed = week.message(conn, now or datetime.now(BERLIN), thresholds, seen.acts(push.taste()))
    for chat_id in chat_ids:
        try:
            send(chat_id, text, keyboard)
        except urllib.error.HTTPError as error:
            db.log(SERVICE, f"радар, чат {chat_id}: не доставлено, ответ {error.code}")
    week.note(conn, listed)
    return len(rows)


def send_daily(conn, send, thresholds=None, now=None):
    """SPEC 2 part 9 T56: every day from 10:00 Hamburg, once: 5 fresh cards to every subscriber, noted in runs."""
    now = (now or datetime.now(BERLIN)).astimezone(BERLIN)
    if now.hour < HOUR:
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
    listed = send_radar(conn, send, subscribers, thresholds, now, DAILY_SIZE, fresh=True)
    db.finish_run(conn, SERVICE, run_id, listed, f"{note}: {listed} событий, {len(subscribers)} подписчиков")
    return True

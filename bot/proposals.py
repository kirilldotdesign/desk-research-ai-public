"""SPEC 2 part 6 T50 / T51: proposals in the bot — Kirill accepts or declines with one tap, then hears the check.

    Vorschlag: Jevs Frage „Regional, traditionell“ bekommt Beispiele: Oud, Darbuka (je 3+ 👍).
    Vor dem Übernehmen prüfe ich an deinen markierten Events, dass keins verloren geht.
    [übernehmen] [nein]
callback_data: 'c+<id>' accept, 'c-<id>' decline.
"""

import html
import urllib.error

import db
from bot import push
from bot.taste_view import LABELS
from worker import changes

SERVICE = "bot"
CHECK = "Vor dem Übernehmen prüfe ich an deinen markierten Events, dass keins verloren geht."


def describe(kind, question, words, value, reason, base=None):
    label = LABELS.get(question, question)
    if kind == "examples":
        what = f"Jevs Frage „{label}“ bekommt Beispiele: {', '.join(words)}"
    elif kind == "stop_words":
        what = f"Neuer Stopp: {', '.join(words)} — solche Events kommen nicht mehr als Push oder im Radar"
    else:
        old = f"{base:.2f} → " if base is not None else ""
        what = f"Schwelle „{label}“: {old}{value:.2f}"
    return html.escape(f"{what} ({reason}).") if reason else html.escape(what + ".")


def buttons(change_id):
    return [[{"text": "übernehmen", "callback_data": f"c+{change_id}"}, {"text": "nein", "callback_data": f"c-{change_id}"}]]


def send_new(conn, send):
    """Create proposals from the DNA and show every unsent one to the subscribers. Returns how many were shown."""
    base = push.taste_thresholds()
    current = push.current_thresholds(conn)
    changes.new_proposals(conn, base)
    changes.threshold_proposals(conn, current)  # T51
    pending = conn.execute(
        "SELECT id, kind, question, words, value, reason FROM taste_changes WHERE status = 'proposed' AND sent_at IS NULL"
    ).fetchall()
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    for change_id, kind, question, words, value, reason in pending:
        text = f"<b>Vorschlag</b>\n\n{describe(kind, question, words, value, reason, current.get(question))}\n\n<i>{CHECK}</i>"
        for chat_id in subscribers:
            try:
                send(chat_id, text, buttons(change_id))
            except urllib.error.HTTPError as error:
                db.log(SERVICE, f"предложение {change_id}, чат {chat_id}: не доставлено, ответ {error.code}")
        conn.execute("UPDATE taste_changes SET sent_at = now() WHERE id = %s", (change_id,))
    return len(pending)


def press(conn, data):
    """'c+12' / 'c-12' -> (toast, text addition) or None for a foreign button."""
    if not data or len(data) < 3 or data[0] != "c" or data[1] not in "+-" or not data[2:].isdigit():
        return None
    accept, change_id = data[1] == "+", int(data[2:])
    updated = conn.execute(
        """UPDATE taste_changes SET status = %s, decided_at = now() WHERE id = %s AND status = 'proposed'
           RETURNING id""",
        ("accepted" if accept else "declined", change_id),
    ).fetchone()
    if not updated:
        return "schon entschieden", None
    return ("Ich prüfe …", "⏳ wird an deinen markierten Events geprüft") if accept else ("abgelehnt", "✕ abgelehnt")


def notify(conn, send):
    """Tell the subscribers how the check of an accepted change went (once). Returns how many."""
    done = conn.execute(
        """SELECT id, kind, question, words, value, reason, status, result FROM taste_changes
           WHERE status IN ('applied', 'failed') AND notified_at IS NULL"""
    ).fetchall()
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    for change_id, kind, question, words, value, reason, status, result in done:
        r = result or {}
        proof = f"Gegenprobe: {r.get('caught', '?')} von {r.get('go', '?')} Lieblings-Events, {r.get('false', '?')} von {r.get('no', '?')} falsch."
        head = "✓ Übernommen" if status == "applied" else "✕ Nicht übernommen — die Gegenprobe hat nicht gepasst"
        text = f"<b>{head}</b>\n\n{describe(kind, question, words, value, None)}\n{html.escape(proof)}"
        for chat_id in subscribers:
            try:
                send(chat_id, text, [])
            except urllib.error.HTTPError as error:
                db.log(SERVICE, f"итог изменения {change_id}, чат {chat_id}: не доставлено, ответ {error.code}")
        conn.execute("UPDATE taste_changes SET notified_at = now() WHERE id = %s", (change_id,))
    return len(done)

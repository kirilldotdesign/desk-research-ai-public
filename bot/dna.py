"""SPEC 2 part 6 T46: Kirill confirms the taste DNA of his vote.

The worker proposes a DNA for a vote (worker/dna.py): a tag and words from the text. The bot shows it once:
    Gemerkt als: Live · arabisch/türkisch traditionell
    Oud · Riq · Nay · Darbuka
    [passt] [nur teilweise] [nein]
"nur teilweise" turns the words into [✕ Oud] ... [fertig]. Only a confirmed DNA counts later (T47–T50);
without an answer it stays 'proposed' and does nothing.
callback_data: 'd' + action + finding id + ':' + channel letter; actions: + passt, ~ teilweise, - nein,
! fertig, x<n> remove word n.
"""

import html
import urllib.error

import db
from bot import why

SERVICE = "bot"
REPLY_HINT = "\n\n<i>💬 Warum? Antworte einfach auf diese Nachricht.</i>"
CHANNELS = {"p": "push", "r": "radar"}
LETTERS = {v: k for k, v in CHANNELS.items()}


def text(vote, tag, terms, title):
    head = "Gemerkt als" if vote > 0 else "Nicht meins, gemerkt als"
    lines = [f"<b>{head}:</b> {html.escape(tag or '—')}"]
    if terms:
        lines.append(html.escape(" · ".join(terms)))
    lines.append(f"<i>{html.escape(title)}</i>")
    return "\n".join(lines)


def ask_buttons(fid, channel):
    at = f"{fid}:{LETTERS[channel]}"
    return [[
        {"text": "passt", "callback_data": f"d+{at}"},
        {"text": "nur teilweise", "callback_data": f"d~{at}"},
        {"text": "nein", "callback_data": f"d-{at}"},
    ]]


def word_buttons(fid, channel, terms):
    at = f"{fid}:{LETTERS[channel]}"
    rows = [[{"text": f"✕ {term}", "callback_data": f"dx{n}.{at}"}] for n, term in enumerate(terms)]
    return rows + [[{"text": "fertig", "callback_data": f"d!{at}"}]]


def parse(data):
    """'d+12:p' -> ('+', None, 12, 'push'); 'dx3.12:r' -> ('x', 3, 12, 'radar'); else None."""
    if not data or len(data) < 5 or data[0] != "d" or data[1] not in "+~-!x":
        return None
    rest, word = data[2:], None
    if data[1] == "x":
        n, dot, rest = rest.partition(".")
        if not (dot and n.isdigit()):
            return None
        word = int(n)
    fid, colon, letter = rest.partition(":")
    if not (colon and fid.isdigit() and letter in CHANNELS):
        return None
    return data[1], word, int(fid), CHANNELS[letter]


def ask_new(conn, send):
    """Show every proposed DNA once to the chat that voted. Returns how many were shown."""
    rows = conn.execute(
        """SELECT d.finding_id, d.chat_id, d.channel, d.vote, d.tag, d.terms, m.title
           FROM taste_dna d JOIN findings f ON f.id = d.finding_id JOIN materials m ON m.id = f.material_id
           WHERE d.status = 'proposed' AND d.asked_at IS NULL ORDER BY d.created_at"""
    ).fetchall()
    for fid, chat_id, channel, vote, tag, terms, title in rows:
        try:
            sent = send(chat_id, text(vote, tag, terms, title) + REPLY_HINT, ask_buttons(fid, channel))
            why.remember(conn, chat_id, sent, fid, channel, "dna")  # SPEC 2 part 7 T52
        except urllib.error.HTTPError as error:
            db.log(SERVICE, f"ДНК, чат {chat_id}: не доставлено, ответ {error.code}")
        conn.execute(
            "UPDATE taste_dna SET asked_at = now() WHERE finding_id = %s AND chat_id = %s AND channel = %s",
            (fid, chat_id, channel),
        )
    return len(rows)


def press(conn, chat_id, data):
    """A DNA button. Returns (toast, new text, new keyboard) or None for a foreign button."""
    parsed = parse(data)
    if not parsed:
        return None
    action, word, fid, channel = parsed
    key = (fid, chat_id, channel)
    row = conn.execute(
        """SELECT d.vote, d.tag, d.terms, m.title, d.status FROM taste_dna d
           JOIN findings f ON f.id = d.finding_id JOIN materials m ON m.id = f.material_id
           WHERE d.finding_id = %s AND d.chat_id = %s AND d.channel = %s""",
        key,
    ).fetchone()
    if not row:
        return "", None, None
    vote, tag, terms, title, status = row
    if status != "proposed":  # already answered, or withdrawn: the buttons do nothing any more
        return "schon erledigt", text(vote, tag, terms, title) + "\n\n<i>schon erledigt</i>", []
    if action == "x" and word is not None and word < len(terms):
        terms = terms[:word] + terms[word + 1:]
        conn.execute("UPDATE taste_dna SET terms = %s WHERE finding_id = %s AND chat_id = %s AND channel = %s",
                     (terms, *key))
        return "", text(vote, tag, terms, title), word_buttons(fid, channel, terms)
    if action == "~":
        return "", text(vote, tag, terms, title), word_buttons(fid, channel, terms)
    confirmed = action in "+!" and bool(terms)
    conn.execute(
        """UPDATE taste_dna SET status = %s, confirmed_at = CASE WHEN %s THEN now() END
           WHERE finding_id = %s AND chat_id = %s AND channel = %s""",
        ("confirmed" if confirmed else "rejected", confirmed, *key),
    )
    note = "✓ übernommen" if confirmed else "✕ verworfen"
    return note, text(vote, tag, terms, title) + f"\n\n{note}", []

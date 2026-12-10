"""SPEC 2 part 7 T52: Kirill's "why" — free text to a vote, given as a Telegram reply.

Pushes and DNA messages are remembered (bot_messages); a reply to one of them is stored for that event
(vote_texts). In the radar the next card carries [💬 letzte Stimme begründen]: it sends a separate message
"Warum? …" with a reply field (ForceReply), remembered the same way. Optional: without a text the vote counts as before.
SPEC 2 part 12 T68: a plain text (not a reply) within 30 minutes of a vote or a DNA card is the why of that vote;
otherwise the bot asks to reply to the card.
"""

import html
from datetime import timedelta

WHY_BUTTON = "💬 letzte Stimme begründen"
LETTERS = {"push": "p", "radar": "r"}
CHANNELS = {v: k for k, v in LETTERS.items()}
FRESH = timedelta(minutes=30)  # SPEC 2 part 12 T68: a plain text this soon after a vote is its why
UNKNOWN = "Ich weiß nicht, zu welchem Abend das gehört — antworte direkt auf die Karte (Antworten)."


def remember(conn, chat_id, sent, finding_id, channel, kind):
    """Store a sent message (Telegram's answer to sendMessage) for its event. Nothing if it is unknown."""
    message_id = (sent or {}).get("message_id") if isinstance(sent, dict) else None
    if message_id:
        conn.execute(
            """INSERT INTO bot_messages (chat_id, message_id, finding_id, channel, kind) VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            (chat_id, message_id, finding_id, channel, kind),
        )


def latest(conn, chat_id):
    """SPEC 2 part 12 T68: (finding id, channel, title) of this chat's last vote or DNA card, if within FRESH."""
    return conn.execute(
        """SELECT x.finding_id, x.channel, m.title FROM (
               SELECT finding_id, channel, voted_at AS at FROM votes WHERE chat_id = %s
               UNION ALL
               SELECT finding_id, channel, sent_at FROM bot_messages WHERE chat_id = %s AND kind = 'dna'
           ) x JOIN findings f ON f.id = x.finding_id JOIN materials m ON m.id = f.material_id
           WHERE x.at >= now() - %s ORDER BY x.at DESC LIMIT 1""",
        (chat_id, chat_id, FRESH),
    ).fetchone()


def receive(conn, chat_id, message):
    """A text that replies to a remembered message -> stored as the why of that event. Returns the title or None.
    T68: a plain text (no reply, no command) right after a vote is the why of that vote."""
    reply, text = message.get("reply_to_message") or {}, (message.get("text") or "").strip()
    if not text:
        return None
    if reply.get("message_id"):
        row = conn.execute(
            """SELECT b.finding_id, b.channel, m.title FROM bot_messages b
               JOIN findings f ON f.id = b.finding_id JOIN materials m ON m.id = f.material_id
               WHERE b.chat_id = %s AND b.message_id = %s""",
            (chat_id, reply["message_id"]),
        ).fetchone()
    elif not text.startswith("/"):
        row = latest(conn, chat_id)
    else:
        row = None
    if not row:
        return None
    finding_id, channel, title = row
    conn.execute(
        "INSERT INTO vote_texts (finding_id, chat_id, channel, text) VALUES (%s, %s, %s, %s)",
        (finding_id, chat_id, channel, text),
    )
    return title


def button(finding_id, channel):
    return {"text": WHY_BUTTON, "callback_data": f"y{LETTERS[channel]}{finding_id}"}


def parse(data):
    """'yr12' -> ('radar', 12); else None."""
    if not data or len(data) < 3 or data[0] != "y" or data[1] not in CHANNELS or not data[2:].isdigit():
        return None
    return CHANNELS[data[1]], int(data[2:])


def ask_text(conn, finding_id):
    title = conn.execute(
        "SELECT m.title FROM findings f JOIN materials m ON m.id = f.material_id WHERE f.id = %s", (finding_id,)
    ).fetchone()
    name = title[0] if title else "dieses Event"
    return f"<b>Warum?</b> {html.escape(name)}\n\nSchreib einfach als Antwort, was dir gefallen oder nicht gefallen hat."


# ---------- T54: what was taken from the text, corrections, the texts in /taste ----------

KIND_NOTE = {"venue": "Ort", "crowd": "Publikum", "practical": "praktisch"}


def aspects_of(conn, text_id):
    return conn.execute(
        "SELECT term, kind, polarity, active FROM taste_aspects WHERE text_id = %s ORDER BY polarity DESC, term", (text_id,)
    ).fetchall()


def render(conn, text_id):
    """'Gemerkt aus deinem Warum zu „…“: 👍 Oud, Gesang · 👎 offener Jam · nur notiert: zu weit weg (praktisch)'."""
    row = conn.execute(
        "SELECT m.title FROM vote_texts t JOIN findings f ON f.id = t.finding_id JOIN materials m ON m.id = f.material_id"
        " WHERE t.id = %s", (text_id,),
    ).fetchone()
    title = row[0] if row else ""
    items = aspects_of(conn, text_id)
    teach = [(t, p) for t, k, p, a in items if a and k not in KIND_NOTE]
    noted = [f"{t} ({KIND_NOTE[k]})" for t, k, _p, a in items if a and k in KIND_NOTE]
    lines = [f"<b>Gemerkt aus deinem Warum</b> zu „{html.escape(title)}“:"]
    if [t for t, p in teach if p > 0]:
        lines.append("👍 " + html.escape(", ".join(t for t, p in teach if p > 0)))
    if [t for t, p in teach if p < 0]:
        lines.append("👎 " + html.escape(", ".join(t for t, p in teach if p < 0)))
    if noted:
        lines.append("nur notiert: " + html.escape(", ".join(noted)))
    if len(lines) == 1:
        lines.append("Nichts Musikalisches herausgelesen — dein Text ist gespeichert.")
    return "\n".join(lines)


def correct_buttons(conn, text_id):
    rows = []
    for n, (term, _kind, polarity, active) in enumerate(aspects_of(conn, text_id)):
        sign = "+" if polarity > 0 else "−"
        rows.append([{"text": ("✕ " if active else "↺ ") + f"{term} {sign}"[:30], "callback_data": f"ka{text_id}.{n}"}])
    return rows + [[{"text": "fertig", "callback_data": f"kf{text_id}"}]]


def notify(conn, send):
    """Tell Kirill once what was taken from each read text. Returns how many."""
    rows = conn.execute(
        "SELECT id, chat_id FROM vote_texts WHERE processed_at IS NOT NULL AND notified_at IS NULL ORDER BY id"
    ).fetchall()
    for text_id, chat_id in rows:
        keyboard = [[{"text": "korrigieren", "callback_data": f"kk{text_id}"}]] if aspects_of(conn, text_id) else []
        send(chat_id, render(conn, text_id), keyboard)
        conn.execute("UPDATE vote_texts SET notified_at = now() WHERE id = %s", (text_id,))
    return len(rows)


def press(conn, chat_id, data):
    """'kk<id>' korrigieren, 'ka<id>.<n>' switch aspect n, 'kf<id>' fertig, 'kd<id>' delete the text (from /taste).
    Returns (toast, text, keyboard) — text None: leave the message — or None for a foreign button."""
    if not data or len(data) < 3 or data[0] != "k" or data[1] not in "kafd":
        return None
    action, rest = data[1], data[2:]
    text_id, _dot, n = rest.partition(".")
    if not text_id.isdigit():
        return None
    text_id = int(text_id)
    owner = conn.execute("SELECT chat_id FROM vote_texts WHERE id = %s", (text_id,)).fetchone()
    if not owner or owner[0] != chat_id:
        return "schon gelöscht", None, None
    if action == "d":
        conn.execute("DELETE FROM vote_texts WHERE id = %s", (text_id,))
        return "gelöscht", None, None
    if action == "a" and n.isdigit():
        items = aspects_of(conn, text_id)
        if int(n) < len(items):
            term = items[int(n)][0]
            conn.execute("UPDATE taste_aspects SET active = NOT active WHERE text_id = %s AND term = %s", (text_id, term))
    if action == "f":
        return "", render(conn, text_id), []
    return "", render(conn, text_id), correct_buttons(conn, text_id)


def recent(conn, chat_id, limit=5):
    """T54: the last texts for /taste: [(id, title, text)]."""
    return conn.execute(
        """SELECT t.id, m.title, t.text FROM vote_texts t JOIN findings f ON f.id = t.finding_id
           JOIN materials m ON m.id = f.material_id WHERE t.chat_id = %s ORDER BY t.created_at DESC LIMIT %s""",
        (chat_id, limit),
    ).fetchall()

"""SPEC 2 part 7 T52: Kirill's "why" — free text to a vote, given as a Telegram reply.

Pushes and DNA messages are remembered (bot_messages); a reply to one of them is stored for that event
(vote_texts). In the radar the next card carries [💬 letzte Stimme begründen]: it sends a separate message
"Warum? …" with a reply field (ForceReply), remembered the same way. Optional: without a text the vote counts as before.
"""

import html

WHY_BUTTON = "💬 letzte Stimme begründen"
LETTERS = {"push": "p", "radar": "r"}
CHANNELS = {v: k for k, v in LETTERS.items()}


def remember(conn, chat_id, sent, finding_id, channel, kind):
    """Store a sent message (Telegram's answer to sendMessage) for its event. Nothing if it is unknown."""
    message_id = (sent or {}).get("message_id") if isinstance(sent, dict) else None
    if message_id:
        conn.execute(
            """INSERT INTO bot_messages (chat_id, message_id, finding_id, channel, kind) VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            (chat_id, message_id, finding_id, channel, kind),
        )


def receive(conn, chat_id, message):
    """A text that replies to a remembered message -> stored as the why of that event. Returns the title or None."""
    reply, text = message.get("reply_to_message") or {}, (message.get("text") or "").strip()
    if not reply.get("message_id") or not text:
        return None
    row = conn.execute(
        """SELECT b.finding_id, b.channel, m.title FROM bot_messages b
           JOIN findings f ON f.id = b.finding_id JOIN materials m ON m.id = f.material_id
           WHERE b.chat_id = %s AND b.message_id = %s""",
        (chat_id, reply["message_id"]),
    ).fetchone()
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

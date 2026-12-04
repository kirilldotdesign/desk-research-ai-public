"""SPEC 2 part 7 T53: Kirill's "why" (bot/why.py stores it) read by Haiku: 2–4 aspects with a direction.

"Oud und Gesang super, der offene Jam danach eher nicht" -> Oud +, Gesang +, Jam −.
Kirill's words decide what he likes; a term must be in his text or in the event text. Music, instrument, region and
format teach the taste (worker/learn.py counts them like confirmed DNA, + and − separately, even inside one 👍);
venue and crowd are context; practical reasons (way, time, price) teach nothing. A text replaces the DNA guessed
from the event text: a DNA still waiting for [passt] is withdrawn. Budget: BUDGET a month, beyond that the text is
only kept and read next month.
"""

import json
import os
from datetime import datetime, timezone

import db
from worker.dna import ask_haiku, norm

SERVICE = "worker"
BUDGET = 0.03  # USD per calendar month
ASPECTS = 4
KINDS = ("music", "instrument", "region", "format", "venue", "crowd", "practical")
TEACHING = ("music", "instrument", "region", "format")
EVENT_CHARS = 1500

PROMPT = """Kirill hat zu einem Event in Hamburg geschrieben, warum es ihm gefällt oder nicht.
Event: {title}
Auszug aus der Beschreibung:
{event}

Kirills Text: "{text}"

Welche Aspekte nennt Kirill, und mag er sie (+) oder nicht (-)? Höchstens {n}. Ironie beachten.
Antworte nur mit JSON: {{"aspects": [{{"term": "Begriff aus Kirills Text oder der Beschreibung, höchstens 3 Wörter",
 "kind": "music | instrument | region | format | venue | crowd | practical", "polarity": "+" oder "-"}}]}}
practical = Anfahrt, Uhrzeit, Preis, Wetter, keine Zeit. Nur was Kirill wirklich sagt, nichts dazuerfinden."""


def spent_this_month(conn, now=None):
    now = now or datetime.now(timezone.utc)
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return float(conn.execute("SELECT coalesce(sum(cost), 0) FROM vote_texts WHERE processed_at >= %s", (first,))
                 .fetchone()[0])


def aspects(answer, text, event):
    """Clean the model's aspects: known kind, + or −, a short term found in Kirill's text or the event text."""
    haystack = norm(f"{text}\n{event}")
    out, seen = [], set()
    for item in (answer or {}).get("aspects") or []:
        term = " ".join(str(item.get("term") or "").split())
        kind, sign = item.get("kind"), item.get("polarity")
        if not term or len(term.split()) > 3 or kind not in KINDS or sign not in ("+", "-"):
            continue
        if norm(term) not in haystack or norm(term) in seen:
            continue
        seen.add(norm(term))
        out.append((term, kind, 1 if sign == "+" else -1))
    return out[:ASPECTS]


def process(conn, ask=ask_haiku, now=None):
    """Read new texts within the budget. Returns how many were read."""
    if not os.environ.get("OPENROUTER_API_KEY"):
        return 0
    rows = conn.execute(
        """SELECT t.id, t.finding_id, t.chat_id, t.channel, t.text, m.title, concat_ws(E'\\n', m.text, f.extra)
           FROM vote_texts t JOIN findings f ON f.id = t.finding_id JOIN materials m ON m.id = f.material_id
           WHERE t.processed_at IS NULL ORDER BY t.created_at"""
    ).fetchall()
    read = 0
    for text_id, fid, chat_id, channel, text, title, event in rows:
        if spent_this_month(conn, now) >= BUDGET:
            db.log(SERVICE, f"почему: бюджет ${BUDGET} на месяц исчерпан, текст {text_id} ждёт")
            break
        try:
            answer, cost = ask(PROMPT.format(title=title, event=(event or "")[:EVENT_CHARS], text=text, n=ASPECTS))
        except Exception as error:  # noqa: BLE001 — stays unread, tried again next round
            db.log(SERVICE, f"почему: текст {text_id} без ответа: {error}")
            continue
        found = aspects(answer, text, event or "")
        for term, kind, polarity in found:
            conn.execute(
                "INSERT INTO taste_aspects (text_id, term, kind, polarity) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (text_id, term, kind, polarity),
            )
        conn.execute("UPDATE vote_texts SET processed_at = now(), cost = %s WHERE id = %s", (cost, text_id))
        if any(kind in TEACHING for _t, kind, _p in found):  # his words replace the guessed DNA
            conn.execute(
                """UPDATE taste_dna SET status = 'superseded'
                   WHERE finding_id = %s AND chat_id = %s AND channel = %s AND status = 'proposed'""",
                (fid, chat_id, channel),
            )
        read += 1
    return read

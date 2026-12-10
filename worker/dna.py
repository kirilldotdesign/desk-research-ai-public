"""SPEC 2 part 6 T45: the taste DNA of a vote. For every 👍 (and every 👎 because of the music or the format)
one short Haiku call reads the whole event (list line + event page + SoundCloud / Bandcamp) and names
what supports the assumption — a tag ("Live · arabisch/türkisch traditionell") and up to 6 words from the text
(Oud, Riq, Nay, Darbuka). A word that is not in the text is dropped: nothing invented.
Stored in taste_dna as 'proposed'; the bot asks Kirill to confirm it (T46). A 👎 without a reason, or with
"Termin/Preis", stays a vote about the event only.
SPEC 2 part 12 T67: so does a vote on an event without evidence (T55): status 'no_evidence', no Haiku call, no card.
"""

import json
import os
import re
import urllib.request

import db
from worker.taste import evidence, load, seen

SERVICE = "worker"
MODEL = os.environ.get("MODEL", "anthropic/claude-haiku-5.5")
TERMS = 6
TERM_WORDS = 3  # T45d: a DNA word is a term, not a phrase — longer ones are dropped
TAG_CHARS = 60
TEXT_CHARS = 3000
BATCH = 5

PROMPT = """Ein Event in Hamburg und eine Annahme über Kirills Musikgeschmack.
Annahme: {assumption}
Event: {title} · {venue}
Text:
{text}

{task}
Antworte nur mit JSON: {{"tag": "kurzer Oberbegriff auf Deutsch, höchstens 40 Zeichen",
 "terms": ["bis zu 6 Einzelbegriffe, je höchstens 2 Wörter, wörtlich aus dem Text kopiert"]}}
Einzelbegriffe: Instrumente, Stile und Regionen einzeln ("Oud", "Darbuka", "arabische"), keine Aufzählungen oder Sätze.
Nur was {what}. Nicht: Ort, Datum, Preis, Ausstattung, allgemeine Wörter wie Konzert oder Party."""

LIKE = ("Kirill würde hingehen. Was im Text bestätigt die Annahme?", "die Annahme stützt (Stil, Instrumente, Region, Tradition, Format, Künstler)")
DISLIKE = ("Kirill würde nicht hingehen, wegen {reason}. Was im Text beschreibt das, was nicht passt?", "die Musik oder das Format beschreibt")


def norm(text):
    return " ".join((text or "").casefold().split())


def verified(terms, text):
    """Only terms that are literally in the text (case and spaces do not matter), each once, at most TERMS."""
    haystack = norm(text)
    out = []
    for term in terms or []:
        term = " ".join(str(term).split())
        if term and len(term.split()) <= TERM_WORDS and norm(term) in haystack and norm(term) not in [norm(t) for t in out]:
            out.append(term)
    return out[:TERMS]


def ask_haiku(prompt):
    """One chat call -> (answer dict, cost USD)."""
    body = {"model": MODEL, "messages": [{"role": "user", "content": prompt}], "response_format": {"type": "json_object"}}
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        data = json.loads(response.read())
    content = data["choices"][0]["message"]["content"].strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    return json.loads(content), float((data.get("usage") or {}).get("cost") or 0.0)


def extract(vote, reason, question, title, venue, text, taste, ask=ask_haiku):
    """(tag, verified terms, cost) for one vote."""
    assumption = " ".join(taste["questions"].get(question, question or "").split()) or "unbekannt"
    task, what = LIKE if vote > 0 else (DISLIKE[0].format(reason={"musik": "der Musik", "format": "des Formats"}[reason]), DISLIKE[1])
    answer, cost = ask(PROMPT.format(assumption=assumption, title=title, venue=venue or "", text=text[:TEXT_CHARS], task=task, what=what))
    tag = " ".join(str(answer.get("tag") or "").split())[:TAG_CHARS]
    return tag, verified(answer.get("terms"), f"{title}\n{text}"), cost


def pending(conn, limit=BATCH):
    """Votes that should get a DNA and have none: 👍, or 👎 with reason musik / format."""
    return conn.execute(
        """SELECT v.finding_id, v.chat_id, v.channel, v.vote, v.reason, v.seen->>'question',
                  m.title, coalesce(m.venue, f.entity), m.text, f.extra, coalesce(f.push_jev, f.jev),
                  m.url, m.links, m.starts_at, f.taste_artist
           FROM votes v JOIN findings f ON f.id = v.finding_id JOIN materials m ON m.id = f.material_id
           LEFT JOIN taste_dna d ON (d.finding_id, d.chat_id, d.channel) = (v.finding_id, v.chat_id, v.channel)
           WHERE d.finding_id IS NULL AND (v.vote > 0 OR v.reason IN ('musik', 'format'))
           ORDER BY v.voted_at LIMIT %s""",
        (limit,),
    ).fetchall()


def whole_text(conn, fid, text, extra, url, links, starts_at, read=None):
    """T45b: the DNA needs the whole event. Not read yet (or reset) -> read the page and profiles now, keep it."""
    if extra or not url:
        return "\n".join(part for part in (text, extra) if part)
    from collector.main import fetch
    from worker.enrich import read_whole

    extra = (read or read_whole)(url, fetch, links or [], starts_at)
    if extra:
        conn.execute("UPDATE findings SET extra = %s, enriched_at = coalesce(enriched_at, now()) WHERE id = %s",
                     (extra, fid))
    return "\n".join(part for part in (text, extra) if part)


def assumption(conn, fid, title, venue, text, taste, key, decide=None):
    """T45b: a vote from before T39 has no snapshot. Jev's stored answer may come from the list line only, so
    Jev is asked once with the whole text; its answer is kept for the event and names the assumption."""
    from worker import changes
    from worker.jev import decide as jev_decide, event_state, questions

    answers, _price = (decide or jev_decide)(key, event_state(venue, title, None, "", "", text),
                                             questions(changes.effective(conn, taste)))
    conn.execute("UPDATE findings SET jev = %s::jsonb, jev_at = now() WHERE id = %s", (json.dumps(answers), fid))
    return (seen(answers, changes.effective(conn, taste)["thresholds"]) or {}).get("question")


def process(conn, ask=ask_haiku, taste=None, read=None, decide=None):
    """Extract the DNA of new votes. Returns how many were stored. No key -> nothing."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        return 0
    taste = taste or load()
    stored, cost = 0, 0.0
    thresholds = None
    for fid, chat_id, channel, vote, reason, question, title, venue, text, extra, jev, url, links, starts_at, artist \
            in pending(conn):
        text = whole_text(conn, fid, text, extra, url, links, starts_at, read)
        # SPEC 2 part 12 T67: no evidence (T55) — no DNA: the words could only come from the title (Punkerstammtisch)
        if thresholds is None:
            from worker import changes
            thresholds = changes.effective(conn, taste)["thresholds"]
        if not evidence(jev, artist, thresholds, title, "", (text or "").replace(title or "", "")):
            conn.execute(
                """INSERT INTO taste_dna (finding_id, chat_id, channel, vote, status)
                   VALUES (%s, %s, %s, %s, 'no_evidence') ON CONFLICT DO NOTHING""",
                (fid, chat_id, channel, vote),
            )
            continue
        try:
            question = question or assumption(conn, fid, title, venue, text, taste, key, decide)
            tag, terms, price = extract(vote, reason, question, title, venue, text, taste, ask)
        except Exception as error:  # noqa: BLE001 — stays pending, asked again next round
            db.log(SERVICE, f"ДНК: голос {fid}/{channel} без ответа: {error}")
            continue
        conn.execute(
            """INSERT INTO taste_dna (finding_id, chat_id, channel, vote, question, tag, terms, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
            (fid, chat_id, channel, vote, question, tag, terms, "proposed" if terms else "empty"),
        )
        stored, cost = stored + 1, cost + price
    if stored:
        db.log(SERVICE, f"ДНК: {stored} голосов, ${cost:.4f}")
    return stored

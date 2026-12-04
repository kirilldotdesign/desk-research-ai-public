"""SPEC 2 part 6: what the system has learned from Kirill's votes — read by the bot (/taste, cards) and the worker.

Only confirmed DNA counts (taste_dna.status = 'confirmed', T46). A word is counted once per event.
A word Kirill switched off (✕ in /taste, table taste_muted) is shown but does nothing.
Stages (T48–T50): a liked word (≥ 1 👍, no 👎) makes an event a suspect and is named on its card;
from 2 👍 on different events it lifts the event in the radar; from 3 it may be proposed for Jev's question.
"""

import hashlib
import re
from collections import Counter, defaultdict

STAGE_RADAR = 2
STAGE_JEV = 3


def norm(term):
    return " ".join((term or "").casefold().split())


def key(term):
    """A short stable id for a word in callback_data (Telegram allows 64 bytes)."""
    return hashlib.sha1(norm(term).encode()).hexdigest()[:8]


def muted(conn):
    return {row[0] for row in conn.execute("SELECT term FROM taste_muted")}


def words(conn):
    """{norm word: {"word", "likes", "dislikes", "questions", "tags", "events", "muted"}}, most liked first."""
    rows = conn.execute(
        """SELECT d.finding_id, d.vote, d.question, d.tag, d.terms, m.title
           FROM taste_dna d JOIN findings f ON f.id = d.finding_id JOIN materials m ON m.id = f.material_id
           WHERE d.status = 'confirmed' ORDER BY d.confirmed_at"""
    ).fetchall()
    # SPEC 2 part 7 T53: Kirill's own words (his "why"), music / instrument / region / format, + and − apart
    rows += [
        (fid, polarity, question, kind, [term], title)
        for fid, polarity, question, kind, term, title in conn.execute(
            """SELECT t.finding_id, a.polarity, v.seen->>'question', a.kind, a.term, m.title
               FROM taste_aspects a JOIN vote_texts t ON t.id = a.text_id
               JOIN findings f ON f.id = t.finding_id JOIN materials m ON m.id = f.material_id
               LEFT JOIN votes v ON (v.finding_id, v.chat_id, v.channel) = (t.finding_id, t.chat_id, t.channel)
               WHERE a.active AND a.kind IN ('music', 'instrument', 'region', 'format')"""
        )
    ]
    off = muted(conn)
    stats = defaultdict(lambda: {"forms": Counter(), "likes": set(), "dislikes": set(), "questions": Counter(),
                                 "tags": Counter(), "events": []})
    for fid, vote, question, tag, terms, title in rows:
        for term in {norm(t): t for t in terms}.values():
            s = stats[norm(term)]
            s["forms"][term] += 1
            (s["likes"] if vote > 0 else s["dislikes"]).add(fid)
            if question:
                s["questions"][question] += 1
            if tag:
                s["tags"][tag] += 1
            if title not in s["events"]:
                s["events"].append(title)
    out = {
        n: {
            "word": s["forms"].most_common(1)[0][0],
            "likes": len(s["likes"]),
            "dislikes": len(s["dislikes"]),
            "questions": [q for q, _ in s["questions"].most_common()],
            "tags": [t for t, _ in s["tags"].most_common()],
            "events": s["events"],
            "muted": n in off,
        }
        for n, s in stats.items()
    }
    return dict(sorted(out.items(), key=lambda item: (-item[1]["likes"], item[1]["dislikes"], item[0])))


def liked(conn, at_least=1):
    """Words that act (stage 1 / 2 / 3): ≥ at_least 👍 on different events, no 👎, not switched off."""
    return {n: w for n, w in words(conn).items() if w["likes"] >= at_least and not w["dislikes"] and not w["muted"]}


def matches(text, words, limit=4):
    """T48: the liked words that occur in the text (whole words, case does not matter), as Kirill confirmed them."""
    haystack = norm(text)
    found = [w["word"] for n, w in words.items() if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", haystack)]
    return found[:limit]


def event_matches(conn, finding_ids, words=None):
    """{finding id: [liked words in its list line, page and profiles]} for the given events (only those with a match)."""
    words = liked(conn) if words is None else words
    if not words or not finding_ids:
        return {}
    rows = conn.execute(
        """SELECT f.id, concat_ws(E'\n', m.title, m.text, f.extra) FROM findings f
           JOIN materials m ON m.id = f.material_id WHERE f.id = ANY(%s)""",
        (list(finding_ids),),
    ).fetchall()
    return {fid: found for fid, text in rows if (found := matches(text, words))}


def dna_line(found):
    return f"passt zu deiner DNA: {', '.join(found)}" if found else ""


def toggle(conn, word_key):
    """✕ in /taste: switch a word off, or on again. Returns the word or None."""
    for n, w in words(conn).items():
        if key(n) == word_key:
            if w["muted"]:
                conn.execute("DELETE FROM taste_muted WHERE term = %s", (n,))
            else:
                conn.execute("INSERT INTO taste_muted (term) VALUES (%s) ON CONFLICT DO NOTHING", (n,))
            return w["word"]
    return None

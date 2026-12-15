"""SPEC 2 part 13 T70: 👎 = the whole series. A 👎 (push or radar) keeps every upcoming evening with the same venue
and the same title out of push, radar and reminder — Punkerstammtisch at Hafenklang every Monday (Kirill 15.12:
"ja, klar, wie soll das denn sonst funktionieren?!"). A one-off concert has no other evening: nothing changes there.

Same = the title and venue without case, extra spaces and Hafenklang's "***…***" notes. Stored per vote (series_out),
compared in Python, so the database's locale does not decide about umlauts. ↺ in /taste lifts the series again;
so does a 👍 on the same evening (the vote was changed).
"""

import re

NOTE = re.compile(r"\*{3}.*?(\*{3}|$)")


def _norm(text):
    return " ".join((text or "").casefold().split())


def key(venue, title):
    """('hafenklang', 'punkerstammtisch') for ('Hafenklang', 'Punkerstammtisch ***Goldener Salon***'); None
    without a title."""
    name = _norm(NOTE.sub(" ", title or ""))
    return (_norm(venue), name) if name else None


def mark(conn, finding_id, chat_id, vote):
    """After a vote: 👎 puts the series out (again), 👍 on the same evening lifts what this chat's 👎 there did."""
    if vote < 0:
        conn.execute(
            """INSERT INTO series_out (finding_id, chat_id) VALUES (%s, %s)
               ON CONFLICT (finding_id, chat_id) DO UPDATE SET created_at = now(), undone_at = NULL""",
            (finding_id, chat_id),
        )
    else:
        conn.execute(
            "UPDATE series_out SET undone_at = now() WHERE finding_id = %s AND chat_id = %s AND undone_at IS NULL",
            (finding_id, chat_id),
        )


def active(conn):
    """[(finding id, title, venue)] of the 👎 that keep a series out, newest first, one per series."""
    rows = conn.execute(
        """SELECT s.finding_id, m.title, coalesce(m.venue, f.entity)
           FROM series_out s JOIN findings f ON f.id = s.finding_id JOIN materials m ON m.id = f.material_id
           WHERE s.undone_at IS NULL ORDER BY s.created_at DESC"""
    ).fetchall()
    out, keys = [], set()
    for fid, title, venue in rows:
        k = key(venue, title)
        if k and k not in keys:
            keys.add(k)
            out.append((fid, title, venue))
    return out


def out_keys(conn):
    """The series that are out: {(venue, title)}."""
    return {key(venue, title) for _fid, title, venue in active(conn)}


def voted(conn):
    """Finding ids whose own 👎 put their series out: the radar keeps them where they were (cards keep their places,
    /radar is the full picture); the daily radar skips them anyway (T56)."""
    return {row[0] for row in conn.execute("SELECT finding_id FROM series_out WHERE undone_at IS NULL")}


def is_out(keys, venue, title):
    return key(venue, title) in keys


def lift(conn, finding_id):
    """↺ in /taste: the series of this evening is back (every 👎 in it is lifted). Returns its title or None."""
    row = conn.execute(
        """SELECT m.title, coalesce(m.venue, f.entity) FROM findings f JOIN materials m ON m.id = f.material_id
           WHERE f.id = %s""",
        (finding_id,),
    ).fetchone()
    if not row:
        return None
    k = key(row[1], row[0])
    for fid, title, venue in conn.execute(
        """SELECT s.finding_id, m.title, coalesce(m.venue, f.entity)
           FROM series_out s JOIN findings f ON f.id = s.finding_id JOIN materials m ON m.id = f.material_id
           WHERE s.undone_at IS NULL"""
    ).fetchall():
        if key(venue, title) == k:
            conn.execute("UPDATE series_out SET undone_at = now() WHERE finding_id = %s AND undone_at IS NULL", (fid,))
    return row[0]

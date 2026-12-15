"""SPEC 2 part 15 T78: what the filter decided about each event — one label, in the order push and radar really work.

Kirill 15.12: "ich weiß überhaupt nicht, ob die Filter gut oder schlecht funktionieren". The overview page (T79)
shows every event of the window before the filter with this label; the counts per label are the funnel.
Nothing is decided here that push.candidates / radar.pick do not decide: the same functions are called.
"""

from datetime import timedelta

from bot import push, radar, series
from worker import learn, seen as seen_acts
from worker.taste import evidence, is_stop, stop_max, stopped, wants_push

NOT_ASKED = "noch nicht gefragt"
PUSHED = "gepusht"
OWN_NO = "👎 von dir"
OWN_YES = "👍 von dir"
SERIES_OUT = "Serie raus (👎)"
STOP = "Stopp-Liste"
WAITS = "wartet auf 2. Stufe"
PUSH_NEXT = "Push (kommt gleich)"
NO_EVIDENCE = "kein Beleg (nur Titel)"
STOP_NEAR = "Stopp-Nähe ≥ 0.40"
TOO_FAR = "zu weit weg"
RADAR_SHOWN = "im Radar gezeigt"
RADAR_NEXT = "Radar-Kandidat"
OUT_OF_RADAR = "nach 7 Tagen (Radar später)"

# the order of the funnel on the page
LABELS = [PUSHED, PUSH_NEXT, RADAR_NEXT, RADAR_SHOWN, OUT_OF_RADAR, OWN_YES, WAITS, NO_EVIDENCE, STOP_NEAR, TOO_FAR,
          STOP, OWN_NO, SERIES_OUT, NOT_ASKED]

QUERY = """SELECT f.id, f.jev, f.taste_artist, f.taste_pushed_at, m.starts_at, coalesce(m.venue, f.entity), m.title,
                  m.text, f.extra, f.enriched_at, m.artists, s.name, m.url, f.summary
           FROM findings f JOIN materials m ON m.id = f.material_id JOIN sources s ON s.id = m.source_id
           WHERE m.starts_at >= %s AND m.starts_at < %s
           ORDER BY m.starts_at, coalesce(m.venue, f.entity)"""


def context(conn, thresholds=None):
    """What every decision needs, read once."""
    return {
        "thresholds": thresholds or push.current_thresholds(conn),
        "dna_words": learn.liked(conn),
        "known": seen_acts.acts(push.taste()),
        "out_series": series.out_keys(conn),
        "own_no": {r[0] for r in conn.execute("SELECT finding_id FROM votes WHERE vote < 0")},
        "own_yes": {r[0] for r in conn.execute("SELECT finding_id FROM votes WHERE vote > 0")},
        "shown": {r[0] for r in conn.execute("SELECT finding_id FROM radar_cards WHERE finding_id IS NOT NULL")},
    }


def rows(conn, now, days=14):
    return conn.execute(QUERY, (now, now + timedelta(days=days))).fetchall()


def decide(row, ctx, now):
    """The label of one event (a row of QUERY)."""
    fid, jev, artist, pushed_at, starts_at, venue, title, text, extra, enriched_at, artists = row[:11]
    th = ctx["thresholds"]
    if pushed_at:
        return PUSHED
    if fid in ctx["own_no"]:
        return OWN_NO
    if series.is_out(ctx["out_series"], venue, title):
        return SERIES_OUT
    if not jev:
        return NOT_ASKED
    if stopped(jev, th):
        return STOP
    proof = evidence(jev, artist, th, title, text, extra)
    act = push.sameheads_act(jev, artists, title, th, ctx["known"])
    if act or (wants_push(jev, artist, th) and proof):
        # T41: a suspect is pushed only after its page was read; the radar does not wait for that
        waits = push.waits_for_second_step(jev, text, venue, enriched_at, th, ctx["dna_words"], title)
        return WAITS if waits else PUSH_NEXT
    if wants_push(jev, artist, th) or not proof:
        return NO_EVIDENCE
    if stop_max(jev, th) >= radar.RADAR_NEVER:
        return STOP_NEAR
    if not radar.above_floor(jev, th):
        return TOO_FAR
    if fid in ctx["own_yes"]:  # the daily radar does not bring a voted event again (T56)
        return OWN_YES
    if fid in ctx["shown"]:
        return RADAR_SHOWN
    if starts_at >= now + timedelta(days=radar.DAYS):
        return OUT_OF_RADAR
    return RADAR_NEXT


def strongest(jev, thresholds):
    """(yes question, p, threshold), (stop question, p) — what the page shows next to the label."""
    if not jev:
        return None, None
    yes = radar.reason(jev, thresholds)
    stops = [(q, jev.get(q, 0.0)) for q in thresholds if is_stop(q)]
    return yes, (max(stops, key=lambda item: item[1]) if stops else None)


def funnel(conn, now, days=14, thresholds=None):
    """[(row, label)] for the window, and {label: count}."""
    ctx = context(conn, thresholds)
    out = [(row, decide(row, ctx, now)) for row in rows(conn, now, days)]
    counts = {label: 0 for label in LABELS}
    for _row, label in out:
        counts[label] += 1
    return out, counts, ctx

"""SPEC 2 part 10: acts from Sameheads (Berlin) — a one-time snapshot in taste.yaml (`sameheads:`), no house /
techno. When one of them plays in Hamburg, the bot pushes with the reason ("Warum: …") and reminds on the day.

A match is exact: the name is one of the event's acts (normalised like DADA DANCE); without a lineup only a
title that is exactly the name. No substrings: "Pato" must not catch "Pato Night".
"""

from datetime import date, datetime

from worker.taste import norm_artist

VENUE = "Sameheads"


def acts(taste):
    """{normalised name: act} from taste['sameheads']; an act is a dict with name, date, genre, live, seen."""
    return {norm_artist(act["name"]): act for act in taste.get("sameheads") or [] if act.get("name")}


def match(artists, title, known):
    """The act of this event that is in the snapshot, or None."""
    for name in artists or [title]:
        act = known.get(norm_artist(name)) if name else None
        if act:
            return act
    return None


def _day(value):
    if isinstance(value, (date, datetime)):
        return value.strftime("%d.%m.%Y")
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return str(value or "")


def why_line(act):
    """'Warum: Bathing Suits — gesehen im Sameheads, 05.12.2026 (live)' if Kirill was there,
    else 'Warum: Kinzua — spielte im Sameheads, 20.11.2026 (Italo Disco)'."""
    day = _day(act.get("date"))
    if act.get("seen"):
        line = f"Warum: {act['name']} — gesehen im {VENUE}" + (f", {day}" if day else "")
        return line + (" (live)" if act.get("live") else "")
    line = f"Warum: {act['name']} — spielte im {VENUE}" + (f", {day}" if day else "")
    genre = act.get("genre")
    return line + (f" ({genre})" if genre and genre != "unknown" else "")

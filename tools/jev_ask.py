"""SPEC 2 part 3 T33: ask Jev the current questions (taste.yaml) about the labelled events of 29.11.

Runs once in the worker container on the server (the key is there):
    python -m tools.jev_ask > /tmp/answers.json
Prints {material id: {question: probability}} as JSON on stdout and the price on stderr.
Writes nothing to the base: the labelled events are mostly past, the worker does not ask about them.
"""

import json
import os
import sys
from pathlib import Path

import db
from worker.jev import decide, event_state, questions
from worker.taste import load

LABELLED = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "jev-calibration-answers.json"


def labelled_ids(path=LABELLED):
    return sorted(int(k) for k in json.loads(path.read_text(encoding="utf-8"))["events"])


def ask_all(conn, key, ids, ask=decide, taste=None):
    """{material id: answers rounded to 0.01}, total price in USD. A failed event is left out and reported."""
    qs = questions(taste or load())
    rows = conn.execute(
        """SELECT m.id, m.venue, m.title, m.artists, f.event_type, f.summary, m.text
           FROM materials m LEFT JOIN findings f ON f.material_id = m.id
           WHERE m.id = ANY(%s) ORDER BY m.id""",
        (ids,),
    ).fetchall()
    out, cost = {}, 0.0
    for material_id, venue, title, artists, event_type, summary, text in rows:
        try:
            answers, price = ask(key, event_state(venue, title, artists, event_type, summary, text), qs)
        except Exception as error:  # noqa: BLE001 — one event less, the rest still counts
            print(f"{material_id}: no answer ({error})", file=sys.stderr)
            continue
        out[str(material_id)] = {q: round(p, 2) for q, p in sorted(answers.items())}
        cost += price
    return out, cost


def main():
    ids = labelled_ids()
    with db.connect() as conn:
        out, cost = ask_all(conn, os.environ["OPENROUTER_API_KEY"], ids)
    print(json.dumps(out, separators=(",", ":")))
    print(f"asked {len(out)} of {len(ids)} events, ${cost:.5f}", file=sys.stderr)


if __name__ == "__main__":
    main()

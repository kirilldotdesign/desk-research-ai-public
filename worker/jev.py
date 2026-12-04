"""SPEC 2 v5 T24: Jev answers yes/no questions about every upcoming event (5 taste + 5 stop-list, part 3 T32).

Jev (TypeSafe decision model via OpenRouter's Decisions API, as in job-hunter)
returns a probability per question, no explanation. The answers are stored in
findings.jev; the push decision with thresholds comes later (T25/T26).

Nothing here can lose an event: any failure leaves findings.jev empty, the event
stays in the feed as before and is asked again later. A key or credit problem
(401 / 403 / 402) stops the questions for an hour, the summaries go on.
"""

import json
import os
import time
import urllib.error
import urllib.request

import db
from worker import changes
from worker.taste import load, norm_artist

SERVICE = "worker"
URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = "typesafe/jev-1.13"
PAUSE_SECONDS = 3600  # after a key / credit problem
RETRY_SECONDS = 3600  # after any other failure of one event
MAX_WAIT = 60  # SPEC 2 part 5 T42: a Retry-After longer than this is not waited for (summaries share the loop)
BATCH = 100
TEXT_CHARS = 1500


class Stop(Exception):
    """Key or credit problem: no point asking about the other events now."""


def questions(taste):
    """The five yes questions from taste.yaml plus one narrow question per stop-list group (SPEC 2 part 3 T32)."""
    out = {
        group: {
            "type": "noul",
            "instructions": "Does this event mainly belong to one of these styles or formats: " + "; ".join(styles) + "?",
        }
        for group, styles in taste["never"].items()
    }
    examples = taste.get("examples") or {}  # SPEC 2 part 6 T50: words Kirill confirmed with 3+ 👍
    for name, text in taste["questions"].items():
        instructions = " ".join(text.split())
        if examples.get(name):
            instructions += " For example: " + ", ".join(examples[name]) + "."
        out[name] = {"type": "noul", "instructions": instructions}
    return out


def event_state(venue, title, artists, event_type, summary, text, extra=None):
    """extra: what the second step read (SPEC 2 part 4) — added to the description, up to TEXT_CHARS more."""
    state = {"venue": venue or "", "title": title or "", "type": event_type or "", "summary": summary or ""}
    if artists:
        state["artists"] = ", ".join(artists)
    description = "\n\n".join(part[:TEXT_CHARS] for part in (text, extra) if part)
    if description:
        state["description"] = description
    return state


def decide(key, state, qs):
    """One Decisions call -> ({question: probability}, cost in USD).
    Raises Stop on a key or credit problem, RuntimeError on anything else."""
    body = json.dumps({"model": MODEL, "state": state, "questions": qs}).encode()
    for attempt in range(3):
        req = urllib.request.Request(
            URL, data=body, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read())
            answers = {name: float(value["noul"]) for name, value in data["answers"].items()}
            return answers, float((data.get("usage") or {}).get("cost") or 0.0)
        except urllib.error.HTTPError as error:
            text = error.read().decode(errors="replace")
            if error.code in (401, 403) or (error.code == 402 and "in_flight" not in text):
                raise Stop(f"HTTP {error.code}") from error
            if error.code == 429 or error.code >= 500 or error.code == 402:
                if attempt < 2:  # no sleep after the last attempt
                    time.sleep(min(float(error.headers.get("Retry-After") or 2 * (attempt + 1)), MAX_WAIT))
                continue
            raise RuntimeError(f"HTTP {error.code}") from error
    raise RuntimeError("retries exhausted")


def artist_match(artists, title, known):
    """An act of the event is in DADA DANCE. Without a lineup, a title that is exactly a known name counts."""
    names = artists or [title]
    return any(norm_artist(name) in known for name in names if name)


class Jev:
    def __init__(self, taste=None):
        self.taste = taste or load()
        self.questions = questions(self.taste)
        self.known = {norm_artist(a) for a in self.taste["artists"]}
        self.paused_until = 0.0
        self.failed = {}  # finding id -> monotonic time of the last failure
        self.warned_no_key = False

    def process(self, conn, ask=decide, clock=time.monotonic):
        """Ask about upcoming events that have no answers yet. Returns (asked, cost)."""
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            if not self.warned_no_key:
                db.log(SERVICE, "Jev: нет OPENROUTER_API_KEY, вопросы о вкусе пропущены")
                self.warned_no_key = True
            return 0, 0.0
        if clock() < self.paused_until:
            return 0, 0.0
        # T42: events that failed less than RETRY_SECONDS ago do not take places in the batch
        waiting = [fid for fid, failed_at in self.failed.items() if clock() - failed_at < RETRY_SECONDS]
        rows = conn.execute(
            """SELECT f.id, m.venue, m.title, m.artists, f.event_type, f.summary, m.text, f.extra
               FROM findings f JOIN materials m ON m.id = f.material_id
               WHERE f.jev IS NULL AND m.starts_at >= now() AND NOT (f.id = ANY(%s))
               ORDER BY m.starts_at LIMIT %s""",
            (waiting, BATCH),
        ).fetchall()
        asked, cost = 0, 0.0
        qs = questions(changes.effective(conn, self.taste))  # T50: applied changes count from the next question on
        for finding_id, venue, title, artists, event_type, summary, text, extra in rows:
            if clock() - self.failed.get(finding_id, float("-inf")) < RETRY_SECONDS:
                continue
            try:
                answers, price = ask(key, event_state(venue, title, artists, event_type, summary, text, extra), qs)
            except Stop as error:
                self.paused_until = clock() + PAUSE_SECONDS
                db.log(SERVICE, f"Jev остановлен на час: {error}")
                break
            except Exception as error:  # noqa: BLE001 — the event stays in the feed, asked again later
                self.failed[finding_id] = clock()
                db.log(SERVICE, f"Jev: событие {finding_id} без ответа: {error}")
                continue
            conn.execute(
                "UPDATE findings SET jev = %s::jsonb, taste_artist = %s, jev_at = now() WHERE id = %s",
                (json.dumps(answers), artist_match(artists, title, self.known), finding_id),
            )
            asked, cost = asked + 1, cost + price
        if asked:
            db.log(SERVICE, f"Jev: спросил о {asked} событиях, ${cost:.4f}")
        return asked, cost

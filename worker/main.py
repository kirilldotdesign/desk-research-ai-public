"""Worker: takes new materials from the database, asks the model, writes findings.
Then asks Jev about the taste of every upcoming event (SPEC 2 v5, worker/jev.py), and reads the
events that may be for Kirill whole — event page, SoundCloud / Bandcamp — for Jev to ask again (SPEC 2 part 4).

The worker is the only place in the system where a model is called (the second step calls none).
"""

import json
import os
import time
import urllib.request

import db
from worker import changes, dna, why
from worker.enrich import enrich
from worker.jev import Jev

SERVICE = "worker"
MODEL = os.environ.get("MODEL", "anthropic/claude-haiku-5.5")
PROMPT_VERSION = "v2-events"
POLL_SECONDS = 10
RETRY_SECONDS = 3600
MAX_ATTEMPTS = 3  # SPEC 2 part 5 T42: a summary the model fails on 3 times is given up

EVENT_TYPES = ["Konzert", "Party", "Sonstiges"]
MAX_SUMMARY = 80


PROMPT = """Du hilfst bei einem Veranstaltungs-Digest für Clubs in Hamburg.
Veranstaltung:
Club: {venue}
Titel: {title}
Infos: {text}

Antworte nur mit JSON, ohne Erklärungen:
{{"event_type": eines von {types} — Konzert = Live-Band oder Künstler:in auf der Bühne,
                Party = DJs / Clubnacht / Rave, Sonstiges = Lesung, Slam, Markt, Talk usw.,
  "summary": "was das ist, eine kurze Phrase auf Deutsch, Genre oder Format, höchstens 60 Zeichen,
              ohne Titel, Datum und Club zu wiederholen (z. B. 'Deutschpunk', 'Techno-Rave bis morgens')"}}"""


def to_finding(answer):
    """Model answer -> (event_type, summary). Unknown type -> Sonstiges; empty summary -> error."""
    event_type = answer.get("event_type")
    if event_type not in EVENT_TYPES:
        event_type = "Sonstiges"
    summary = " ".join(str(answer.get("summary") or "").split())
    if not summary:
        raise ValueError(f"модель не дала summary: {answer}")
    if len(summary) > MAX_SUMMARY:
        summary = summary[: MAX_SUMMARY - 1].rstrip() + "…"
    return event_type, summary


def ask_model(venue, title, text):
    body = {
        "model": MODEL,
        "messages": [
            {
                "role": "user",
                "content": PROMPT.format(
                    venue=venue or "",
                    title=title,
                    text=(text or "")[:2000],
                    types=", ".join(EVENT_TYPES),
                ),
            }
        ],
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        content = json.loads(resp.read())["choices"][0]["message"]["content"]
    content = (
        content.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    )
    return json.loads(content)


def process_new(conn):
    pending = conn.execute(
        "SELECT id, venue, title, text FROM materials WHERE status = 'new' ORDER BY id"
    ).fetchall()
    if not pending:
        return
    run_id = db.start_run(conn, SERVICE)
    found = 0
    for done, (material_id, venue, title, text) in enumerate(pending, 1):
        try:
            event_type, summary = to_finding(ask_model(venue, title, text))
        except Exception as error:
            conn.execute(
                "UPDATE materials SET status = 'failed', attempts = attempts + 1 WHERE id = %s", (material_id,)
            )
            db.log(SERVICE, f"материал {material_id}: модель не ответила: {error}")
            continue
        # SPEC decision 1: every event becomes a finding, the type is only a label
        conn.execute(
            """INSERT INTO findings (material_id, entity, summary, event_type, model, prompt_version)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (material_id) DO NOTHING""",
            (material_id, venue, summary, event_type, MODEL, PROMPT_VERSION),
        )
        conn.execute("UPDATE materials SET status = 'done' WHERE id = %s", (material_id,))
        found += 1
        db.log(SERVICE, f"событие {material_id} ({venue}) -> {event_type}: {summary}")
        if done % 10 == 0:
            db.progress_run(
                conn, SERVICE, run_id, found, f"разобрано {done} из {len(pending)}"
            )
    db.finish_run(
        conn, SERVICE, run_id, found, f"разобрано {len(pending)}, находок {found}"
    )


def retry_failed(conn):
    # T42: only upcoming events, at most MAX_ATTEMPTS times — no paid retries forever
    retried = conn.execute(
        """UPDATE materials SET status = 'new'
           WHERE status = 'failed' AND attempts < %s AND (starts_at IS NULL OR starts_at >= now())""",
        (MAX_ATTEMPTS,),
    ).rowcount
    if retried:
        db.log(
            SERVICE,
            f"вернул в разбор {retried} материалов, на которых модель не ответила",
        )


def check_changes(conn):
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key or not changes.rows(conn, "accepted"):
        return
    applied, failed, cost = changes.process_accepted(conn, key)
    db.log(SERVICE, f"изменения вкуса: применено {applied}, не прошло проверку {failed}, ${cost:.4f}")


def reconnect():
    """SPEC 2 part 5 T42: no database (restart, network) -> None and a line in the log, the loop goes on."""
    try:
        return db.connect()
    except Exception as error:  # noqa: BLE001
        db.log(SERVICE, f"нет базы: {error}; снова через {POLL_SECONDS} с")
        return None


def cycle(conn, jev, last_retry, clock=time.monotonic):
    """One round of the loop. Returns (connection, last_retry); a lost connection is replaced, never fatal."""
    if conn is None:
        conn = reconnect()
        if conn is None:
            return None, last_retry
    try:
        # materials the model failed on go back into the queue once an hour
        if clock() - last_retry >= RETRY_SECONDS:
            retry_failed(conn)
            last_retry = clock()
        process_new(conn)
        jev.process(conn)
        enrich(conn)  # SPEC 2 part 4: suspects read whole, Jev asks again in the next cycle
        dna.process(conn)  # SPEC 2 part 6 T45: the taste DNA of new votes
        why.process(conn)  # SPEC 2 part 7 T53: Kirill's own words why
        check_changes(conn)  # SPEC 2 part 6 T50 / T51: accepted changes, checked before they count
    except Exception as error:  # noqa: BLE001
        db.log(SERVICE, f"упал: {error}")
        conn = reconnect()
    return conn, last_retry


def main():
    conn = None
    while conn is None:
        conn = reconnect()
        if conn is None:
            time.sleep(POLL_SECONDS)
    db.init_schema(conn)
    db.log(SERVICE, f"жду новые материалы в базе, модель {MODEL}")
    last_retry = float("-inf")
    jev = Jev()
    while True:
        conn, last_retry = cycle(conn, jev, last_retry)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()

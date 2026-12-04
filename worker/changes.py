"""SPEC 2 part 6 T50 / T51: changes to the taste that Kirill accepts with one tap, checked before they count.

Kinds (table taste_changes):
- examples:   DNA words with 3+ 👍 become examples in a yes question of Jev ("… For example: oud, darbuka.")
- stop_words: DNA words with 2+ 👎 (music / format) and no 👍 become a learned stop group (never_learned)
- threshold:  a yes question's threshold moves by at most 0.05 (T51)
Life of a change: proposed (bot shows it) → accepted (Kirill: übernehmen) → checked by the worker on the labelled
events of 29.11 (all "go" still caught, false pushes ≤ 5 %) → applied, or failed. declined = Kirill said no.
taste.yaml stays the base; applied changes are laid over it (effective()).
"""

import copy
import json
from pathlib import Path

from worker import learn
from worker.taste import is_stop, wants_push

LEARNED_STOP = "never_learned"
STOP_THRESHOLD = 0.65
STOP_DISLIKES = 2
MAX_FALSE = 0.05
LABELLED = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "jev-calibration-answers.json"


def rows(conn, status=None):
    query = "SELECT id, kind, question, words, value, status FROM taste_changes"
    return conn.execute(query + (" WHERE status = %s ORDER BY id" if status else " ORDER BY id"),
                        (status,) if status else ()).fetchall()


def apply(taste, kind, question, words, value):
    """The taste with one change laid over it (a copy)."""
    taste = copy.deepcopy(taste)
    taste.setdefault("examples", {})
    if kind == "examples":
        taste["examples"].setdefault(question, [])
        taste["examples"][question] += [w for w in words if w not in taste["examples"][question]]
    elif kind == "stop_words":
        taste["never"].setdefault(LEARNED_STOP, [])
        taste["never"][LEARNED_STOP] += [w for w in words if w not in taste["never"][LEARNED_STOP]]
        taste["thresholds"].setdefault(LEARNED_STOP, STOP_THRESHOLD)
    elif kind == "threshold":
        taste["thresholds"][question] = value
    return taste


def effective(conn, taste):
    """taste.yaml with every applied change."""
    for _id, kind, question, words, value, _status in rows(conn, "applied"):
        taste = apply(taste, kind, question, words, value)
    return taste


def thresholds(conn, base):
    """The thresholds the bot uses: the base ones with applied threshold changes and the learned stop group."""
    return effective(conn, {"never": {}, "questions": {}, "thresholds": dict(base)})["thresholds"]


def proposed_words(conn, kind):
    return {learn.norm(w) for _id, k, _q, words, _v, _s in rows(conn) if k == kind for w in words}


def new_proposals(conn, base_thresholds):
    """T50: create proposals from the DNA (each word once, whatever Kirill answered). Returns their ids."""
    created = []
    taken = proposed_words(conn, "examples")
    per_question = {}
    for n, w in learn.liked(conn, at_least=learn.STAGE_JEV).items():
        question = next((q for q in w["questions"] if q in base_thresholds and not is_stop(q)), None)
        if question and n not in taken:
            per_question.setdefault(question, []).append(w["word"])
    for question, words in per_question.items():
        created.append(_insert(conn, "examples", question, words, None, f"je {learn.STAGE_JEV}+ 👍"))
    taken = proposed_words(conn, "stop_words")
    stop = [w["word"] for n, w in learn.words(conn).items()
            if w["dislikes"] >= STOP_DISLIKES and not w["likes"] and not w["muted"] and n not in taken]
    if stop:
        created.append(_insert(conn, "stop_words", LEARNED_STOP, stop, None, f"je {STOP_DISLIKES}+ 👎"))
    return created


def _insert(conn, kind, question, words, value, reason):
    return conn.execute(
        """INSERT INTO taste_changes (kind, question, words, value, reason, status)
           VALUES (%s, %s, %s, %s, %s, 'proposed') RETURNING id""",
        (kind, question, words, value, reason),
    ).fetchone()[0]


def labels(path=LABELLED):
    """{material id: (label, Jev's stored answers)} of the labelled events of 29.11."""
    return {int(k): (e["label"], e["jev"]) for k, e in json.loads(path.read_text(encoding="utf-8"))["events"].items()}


def check(answers, labelled, thresholds):
    """answers {material id: jev}. Passes when every 'go' is still pushed and ≤ 5 % of the 'no' are."""
    go = [mid for mid, (label, _) in labelled.items() if label == "go" and mid in answers]
    no = [mid for mid, (label, _) in labelled.items() if label == "no" and mid in answers]
    caught = sum(wants_push(answers[m], False, thresholds) for m in go)
    false = sum(wants_push(answers[m], False, thresholds) for m in no)
    passed = bool(go) and caught == len(go) and (false / len(no) if no else 0.0) <= MAX_FALSE
    return {"go": len(go), "caught": caught, "no": len(no), "false": false, "passed": passed}


def process_accepted(conn, key, ask_all=None, base=None):
    """Worker: check accepted changes and apply the ones that pass. Returns (applied, failed, cost)."""
    from tools.jev_ask import ask_all as default_ask_all
    from worker.taste import load

    ask_all = ask_all or default_ask_all
    applied = failed = 0
    cost = 0.0
    labelled = labels()
    for change_id, kind, question, words, value, _status in rows(conn, "accepted"):
        trial = apply(effective(conn, base or load()), kind, question, words, value)
        if kind == "threshold":  # the questions do not change: Jev's stored answers are enough
            answers = {mid: jev for mid, (_label, jev) in labelled.items()}
        else:
            asked, price = ask_all(conn, key, sorted(labelled), taste=trial)
            answers, cost = {int(k): v for k, v in asked.items()}, cost + price
        result = check(answers, labelled, trial["thresholds"])
        conn.execute(
            """UPDATE taste_changes SET status = %s, result = %s::jsonb, applied_at = CASE WHEN %s THEN now() END
               WHERE id = %s""",
            ("applied" if result["passed"] else "failed", json.dumps(result), result["passed"], change_id),
        )
        if result["passed"]:
            applied += 1
            if kind != "threshold":  # new question text: Jev asks every upcoming event again
                conn.execute(
                    """UPDATE findings f SET jev = NULL, jev_at = NULL, taste_artist = NULL FROM materials m
                       WHERE m.id = f.material_id AND m.starts_at >= now()"""
                )
        else:
            failed += 1
    return applied, failed, cost

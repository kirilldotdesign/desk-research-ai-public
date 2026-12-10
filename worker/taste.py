"""SPEC 2 v5: Kirill's taste profile (taste.yaml) — stop list, Jev questions, DADA DANCE artists."""

import re
import unicodedata
from pathlib import Path

import yaml

TASTE_FILE = Path(__file__).resolve().parents[1] / "taste.yaml"


def norm_artist(name):
    """Case, accents and punctuation do not matter: 'Abelardo Carbonó' == 'ABELARDO CARBONO'."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def load(path=TASTE_FILE):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return {
        "never": {group: list(styles or []) for group, styles in (data.get("never") or {}).items()},
        "questions": dict(data.get("questions") or {}),
        "artists": list(data.get("artists") or []),
        "thresholds": {k: float(v) for k, v in (data.get("thresholds") or {}).items()},
        "deep_venues": list(data.get("deep_venues") or []),
        # SPEC 2 part 10: acts from Sameheads (one-time snapshot, no house / techno) and the reminder on the day
        "sameheads": list(data.get("sameheads") or []),
        "sameheads_reminder": bool(data.get("sameheads_reminder", True)),
    }


def is_stop(question):
    """SPEC 2 part 3 T32: the stop list is several questions never_<group> (before: one question 'never')."""
    return question == "never" or question.startswith("never_")


def stop_max(jev, thresholds):
    """The highest answer to a stop question; a stop question without an answer counts as 1.0 (not asked yet)."""
    return max((jev.get(q, 1.0) for q in thresholds if is_stop(q)), default=0.0)


def stopped(jev, thresholds):
    """Any stop question at or above its own threshold."""
    return any(jev.get(q, 1.0) >= t for q, t in thresholds.items() if is_stop(q))


def near(jev, thresholds):
    """How close the event came to a push: max over the yes questions of answer / threshold (1.0 = at a threshold)."""
    return max((jev.get(q, 0.0) / t for q, t in thresholds.items() if not is_stop(q) and t > 0), default=0.0)


def seen(jev, thresholds):
    """SPEC 2 part 5 T39: what a vote refers to — Jev's answers and the yes question closest to its threshold
    (the one that fired for a push): {"jev", "question", "p", "t"}. None without answers."""
    if not jev:
        return None
    yes = [(q, t) for q, t in thresholds.items() if not is_stop(q) and t > 0]
    if not yes:
        return {"jev": jev}
    question, t = max(yes, key=lambda item: jev.get(item[0], 0.0) / item[1])
    return {"jev": jev, "question": question, "p": jev.get(question, 0.0), "t": t}


EVIDENCE_CHARS = 150  # SPEC 2 part 8 T55: description beyond the title that Jev had
KNOWN_MARGIN = 0.15  # a yes answer this far above its threshold: Jev knows the act (COMBICHRIST 0.89 / 0.70)
PROFILE = re.compile(r"(?:SoundCloud|Bandcamp) ")


def evidence(jev, taste_artist, thresholds, title, text, extra):
    """SPEC 2 part 8 T55: did Jev have more than a title? VinylTaxi (title only, vintage_dj 0.52 / 0.50): no."""
    if taste_artist:
        return True
    own = len((text or "").replace(title or "", "").strip()) + len(extra or "")
    if own >= EVIDENCE_CHARS or PROFILE.search(extra or ""):
        return True
    return any((jev or {}).get(q, 0.0) - t >= KNOWN_MARGIN for q, t in thresholds.items() if not is_stop(q))


def wants_push(jev, taste_artist, thresholds):
    """SPEC 2 v5: an act from DADA DANCE always; otherwise one yes question at or above its
    threshold and every stop question below its own. Not asked yet -> no push."""
    if taste_artist:
        return True
    if not jev:
        return False
    if stopped(jev, thresholds):
        return False
    return any(jev.get(q, 0.0) >= t for q, t in thresholds.items() if not is_stop(q))

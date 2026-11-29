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
        "never": list(data.get("never") or []),
        "questions": dict(data.get("questions") or {}),
        "artists": list(data.get("artists") or []),
        "thresholds": {k: float(v) for k, v in (data.get("thresholds") or {}).items()},
    }


def wants_push(jev, taste_artist, thresholds):
    """SPEC 2 v5: an act from DADA DANCE always; otherwise one yes question at or above its
    threshold and the stop-list question below its own. Not asked yet -> no push."""
    if taste_artist:
        return True
    if not jev:
        return False
    if jev.get("never", 1.0) >= thresholds["never"]:
        return False
    return any(jev.get(q, 0.0) >= t for q, t in thresholds.items() if q != "never")

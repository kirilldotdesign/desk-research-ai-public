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
    }

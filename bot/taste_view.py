"""SPEC 2 part 6 T47: /taste — Kirill's taste DNA as a word cloud, each word can be switched off (✕)."""

import html

from worker import learn

LABELS = {
    "harsh_noise": "Harsh Noise",
    "synth_industrial": "Synth-Punk / Electro-Industrial",
    "pure_regional": "Regional, traditionell",
    "roots_reggae": "Roots Reggae",
    "vintage_dj": "Vintage-DJ",
}
SHOWN = 15  # words in the message; more would not fit the buttons


def status(w):
    if w["muted"]:
        return "aus"
    if w["dislikes"]:
        return "👎"
    if w["likes"] >= learn.STAGE_JEV:
        return "stark"
    if w["likes"] >= learn.STAGE_RADAR:
        return "aktiv"
    return "neu"


def view(conn):
    """(text, keyboard) of /taste."""
    words = list(learn.words(conn).items())
    if not words:
        return ("<b>Deine Geschmacks-DNA</b>\n\nNoch leer. Drück 👍 oder 👎 unter einem Event und bestätige, "
                "was ich mir merken soll."), []
    lines = ["<b>Deine Geschmacks-DNA</b>", ""]
    for _n, w in words[:SHOWN]:
        counts = (f"👍{w['likes']}" if w["likes"] else "") + (f" 👎{w['dislikes']}" if w["dislikes"] else "")
        where = LABELS.get(w["questions"][0], "") if w["questions"] else ""
        lines.append(f"• <b>{html.escape(w['word'])}</b> {counts.strip()} · {status(w)}"
                     + (f" · {html.escape(where)}" if where else ""))
    lines += ["", "neu = Event wird ganz gelesen und zeigt das Wort · aktiv (2 👍) = weiter oben im Radar · "
              "stark (3 👍) = Vorschlag für Jevs Frage. ✕ schaltet ein Wort aus oder wieder an."]
    buttons = [{"text": ("↺ " if w["muted"] else "✕ ") + w["word"][:20], "callback_data": f"tm{learn.key(n)}"}
               for n, w in words[:SHOWN]]
    keyboard = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    return "\n".join(lines), keyboard


def press(conn, data):
    """'tm<key>' -> (toast, text, keyboard) after switching the word; None for a foreign button."""
    if not data or not data.startswith("tm") or len(data) != 10:
        return None
    word = learn.toggle(conn, data[2:])
    text, keyboard = view(conn)
    return (f"{word}: umgeschaltet" if word else ""), text, keyboard

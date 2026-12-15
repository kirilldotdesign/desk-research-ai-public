"""SPEC 2 part 6 T47: /taste — Kirill's taste DNA as a word cloud, each word can be switched off (✕).
SPEC 2 part 13 T70: the series a 👎 keeps out, each with ↺ to let it back in."""

import html

from bot import series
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


def thresholds_lines(conn):
    """T51: the yes questions' thresholds, base (taste.yaml) → current where a change was applied."""
    from bot import push

    base, current = push.taste_thresholds(), push.current_thresholds(conn)
    lines = []
    for q, label in LABELS.items():
        if q in current:
            moved = f"{base[q]:.2f} → {current[q]:.2f}" if q in base and abs(base[q] - current[q]) > 1e-9 else f"{current[q]:.2f}"
            lines.append(f"{html.escape(label)}: {moved}")
    return ["", "<b>Schwellen</b>"] + lines if lines else []


def texts_part(conn, chat_id):
    """SPEC 2 part 7 T54: Kirill's last "why" texts, each with a delete button."""
    from bot import why

    rows = why.recent(conn, chat_id) if chat_id else []
    if not rows:
        return [], []
    lines = ["", "<b>Deine letzten Warums</b>"]
    lines += [f"• {html.escape(title[:30])}: „{html.escape(text[:120])}“" for _id, title, text in rows]
    return lines, [[{"text": f"🗑 {title[:24]}", "callback_data": f"kd{text_id}"}] for text_id, title, _t in rows]


def series_part(conn):
    """T70: "Ausgeschlossen: Punkerstammtisch · Hafenklang" with [↺ Punkerstammtisch] per series."""
    rows = series.active(conn)
    if not rows:
        return [], []
    lines = ["", "<b>Ausgeschlossen</b> (👎 gilt für alle Termine)"]
    lines += [f"• {html.escape(title[:40])} · {html.escape(venue or '')}" for _fid, title, venue in rows]
    return lines, [[{"text": f"↺ {title[:24]}", "callback_data": f"so{fid}"}] for fid, title, _venue in rows]


def view(conn, chat_id=None):
    """(text, keyboard) of /taste."""
    words = list(learn.words(conn).items())
    why_lines, why_buttons = texts_part(conn, chat_id)
    out_lines, out_buttons = series_part(conn)
    why_lines, why_buttons = out_lines + why_lines, out_buttons + why_buttons
    if not words:
        text = ("<b>Deine Geschmacks-DNA</b>\n\nNoch leer. Drück 👍 oder 👎 unter einem Event und bestätige, "
                "was ich mir merken soll.")
        return "\n".join([text] + thresholds_lines(conn) + why_lines), why_buttons
    lines = ["<b>Deine Geschmacks-DNA</b>", ""]
    for _n, w in words[:SHOWN]:
        counts = (f"👍{w['likes']}" if w["likes"] else "") + (f" 👎{w['dislikes']}" if w["dislikes"] else "")
        where = LABELS.get(w["questions"][0], "") if w["questions"] else ""
        lines.append(f"• <b>{html.escape(w['word'])}</b> {counts.strip()} · {status(w)}"
                     + (f" · {html.escape(where)}" if where else ""))
    lines += ["", "neu = Event wird ganz gelesen und zeigt das Wort · aktiv (2 👍) = weiter oben im Radar · "
              "stark (3 👍) = Vorschlag für Jevs Frage. ✕ schaltet ein Wort aus oder wieder an."]
    lines += thresholds_lines(conn) + why_lines
    buttons = [{"text": ("↺ " if w["muted"] else "✕ ") + w["word"][:20], "callback_data": f"tm{learn.key(n)}"}
               for n, w in words[:SHOWN]]
    keyboard = [buttons[i:i + 3] for i in range(0, len(buttons), 3)] + why_buttons
    return "\n".join(lines), keyboard


def press(conn, data, chat_id=None):
    """'tm<key>' -> (toast, text, keyboard) after switching the word; 'so<finding id>' -> the series is back (T70);
    None for a foreign button."""
    if data and data.startswith("so") and data[2:].isdigit():
        title = series.lift(conn, int(data[2:]))
        text, keyboard = view(conn, chat_id)
        return (f"{title[:40]}: wieder dabei" if title else ""), text, keyboard
    if not data or not data.startswith("tm") or len(data) != 10:
        return None
    word = learn.toggle(conn, data[2:])
    text, keyboard = view(conn, chat_id)
    return (f"{word}: umgeschaltet" if word else ""), text, keyboard

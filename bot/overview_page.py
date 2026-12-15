"""SPEC 2 part 15 T79: the overview page — how every source collects, and every event of 14 days before the filter
with the filter's decision (bot/overview.py). Read only: Kirill says what to change in the chat (15.12).
Served by the bot at /, reachable only in the tailnet (T80). ?quelle=<name> and ?label=<label> narrow the table.
"""

import html
from datetime import datetime
from urllib.parse import quote, urlencode

from bot import overview
from bot.events import BERLIN, when
from bot.taste_view import LABELS as QUESTIONS

HISTORY = 14  # collector runs shown per source

STYLE = """
body { font: 14px/1.45 -apple-system, system-ui, sans-serif; margin: 0; background: #f6f5f1; color: #1a1a1a; }
main { max-width: 1280px; margin: 0 auto; padding: 24px 16px 64px; }
h1 { font-size: 24px; margin: 0 0 2px; } h2 { font-size: 18px; margin: 32px 0 8px; }
.muted { color: #6b6b6b; font-size: 13px; }
table { width: 100%; border-collapse: collapse; background: #fff; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e3e1da; vertical-align: top; }
th { font-weight: 600; background: #ecebe5; position: sticky; top: 0; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
a { color: #1a1a1a; } a.active { font-weight: 700; }
.bad { color: #b3261e; font-weight: 600; }
.runs span { display: inline-block; min-width: 22px; margin-right: 2px; padding: 0 3px; text-align: center;
  background: #ecebe5; font-size: 12px; font-variant-numeric: tabular-nums; }
.runs span.zero { background: #f6d5d1; } .runs span.err { background: #b3261e; color: #fff; }
.funnel { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 12px; }
.funnel a { background: #fff; border: 1px solid #d6d3c9; padding: 4px 8px; text-decoration: none; }
.funnel a b { font-variant-numeric: tabular-nums; }
.label { white-space: nowrap; padding: 1px 6px; background: #ecebe5; }
.label.go { background: #d9efc4; } .label.near { background: #fdf0c4; } .label.out { background: #efe1df; }
"""
GO = {overview.PUSHED, overview.PUSH_NEXT, overview.OWN_YES}
NEAR = {overview.RADAR_NEXT, overview.RADAR_SHOWN, overview.OUT_OF_RADAR, overview.WAITS}
OUT = {overview.STOP, overview.STOP_NEAR, overview.OWN_NO, overview.SERIES_OUT}


def e(text):
    return html.escape(str(text if text is not None else ""))


def link(params, **change):
    merged = {k: v for k, v in {**params, **change}.items() if v}
    return "/?" + urlencode(merged, quote_via=quote) if merged else "/"


def source_rows(conn, events):
    """[(name, kind, url, [(in_window, new, error)] oldest first, counts now)] for every active source."""
    history = {}
    for source_id, in_window, new, error in conn.execute(
        """SELECT source_id, in_window, new, error FROM (
               SELECT r.*, row_number() OVER (PARTITION BY source_id ORDER BY run_id DESC) AS n FROM source_runs r
           ) x WHERE n <= %s ORDER BY run_id""",
        (HISTORY,),
    ):
        history.setdefault(source_id, []).append((in_window, new, error))
    now = {}
    for row, _label in events:
        name, text, extra, jev, enriched = row[11], row[7], row[8], row[1], row[9]
        c = now.setdefault(name, {"events": 0, "jev": 0, "text": 0, "read": 0})
        c["events"] += 1
        c["jev"] += bool(jev)
        c["text"] += len((text or "").strip()) >= 150
        c["read"] += enriched is not None
    return [
        (name, kind, url, history.get(sid, []), now.get(name, {"events": 0, "jev": 0, "text": 0, "read": 0}))
        for sid, name, kind, url in conn.execute("SELECT id, name, kind, url FROM sources WHERE active ORDER BY name")
    ]


def runs_cell(history):
    if not history:
        return '<span class="muted">noch kein Lauf seit T77</span>'
    cells = []
    for in_window, new, error in history:
        if error:
            cells.append(f'<span class="err" title="{e(error)}">✕</span>')
        else:
            cls = ' class="zero"' if in_window == 0 else ""
            cells.append(f'<span{cls} title="{in_window} im Fenster, {new} neu">{in_window}</span>')
    return '<div class="runs">' + "".join(cells) + "</div>"


def sources_part(conn, events, params):
    lines = ["<h2>Quellen</h2>",
             '<p class="muted">Läufe: Events im 14-Tage-Fenster pro Sammellauf, älteste links; ✕ = Seite nicht erreichbar '
             "(Fehler beim Drüberfahren). Jetzt: Events im Fenster, davon von Jev beantwortet, mit eigenem Text "
             "≥ 150 Zeichen, Seite ganz gelesen (2. Stufe).</p>",
             "<table><tr><th>Quelle</th><th>Läufe</th><th class=num>jetzt</th><th class=num>Jev</th>"
             "<th class=num>Text ≥150</th><th class=num>gelesen</th></tr>"]
    for name, kind, url, history, c in source_rows(conn, events):
        last = history[-1] if history else None
        bad = bool(last and (last[2] or last[0] == 0))
        title = f'<a href="{e(link(params, quelle=name))}"{" class=active" if params.get("quelle") == name else ""}>{e(name)}</a>'
        lines.append(
            f"<tr><td>{title}{' <span class=bad>!</span>' if bad else ''}<br>"
            f'<span class="muted">{e(kind)} · <a href="{e(url)}">{e(url[:60])}</a></span></td>'
            f"<td>{runs_cell(history)}</td><td class=num>{c['events']}</td><td class=num>{c['jev']}</td>"
            f"<td class=num>{c['text']}</td><td class=num>{c['read']}</td></tr>"
        )
    return lines + ["</table>"]


def label_cell(label):
    cls = "go" if label in GO else "near" if label in NEAR else "out" if label in OUT else ""
    return f'<span class="label {cls}">{e(label)}</span>'


def events_part(events, counts, thresholds, params):
    lines = ["<h2>Events vor dem Filter (14 Tage)</h2>",
             '<p class="muted">Klick auf eine Zahl zeigt nur diese Events. Ja = die Frage, die am nächsten an ihrer Schwelle '
             "ist (Wert / Schwelle). Stopp = höchste Stopp-Frage (Push-Sperre ab 0.65, Radar-Sperre ab 0.40).</p>",
             '<div class="funnel">']
    lines.append(f'<a href="{e(link(params, label=None))}"{" class=active" if not params.get("label") else ""}>'
                 f"alle <b>{sum(counts.values())}</b></a>")
    for label, n in counts.items():
        if n:
            active = " class=active" if params.get("label") == label else ""
            lines.append(f'<a href="{e(link(params, label=label))}"{active}>{e(label)} <b>{n}</b></a>')
    lines.append("</div>")
    if params.get("quelle"):
        lines.append(f'<p>Nur Quelle <b>{e(params["quelle"])}</b> · <a href="{e(link(params, quelle=None))}">alle Quellen</a></p>')
    lines.append("<table><tr><th>Wann</th><th>Quelle</th><th>Location · Titel</th><th class=num>Text</th>"
                 "<th>Ja</th><th>Stopp</th><th>Entscheidung</th></tr>")
    shown = 0
    for row, label in events:
        fid, jev, _artist, _pushed, starts_at, venue, title, text, extra = row[:9]
        source, url, summary = row[11], row[12], row[13]
        if params.get("quelle") and source != params["quelle"]:
            continue
        if params.get("label") and label != params["label"]:
            continue
        shown += 1
        yes, stop = overview.strongest(jev, thresholds)
        yes_cell = f"{e(QUESTIONS.get(yes[0], yes[0]))} {yes[1]:.2f} / {yes[2]:.2f}" if yes else "—"
        stop_cell = (f'<span class="{"bad" if stop[1] >= 0.4 else ""}">{e(stop[0].removeprefix("never_") or "never")} '
                     f"{stop[1]:.2f}</span>") if stop else "—"
        own = len((text or "").strip())
        more = f" +{len(extra)}" if extra else ""
        about = f'<br><span class="muted">{e(summary[:140])}</span>' if summary and summary.strip().lower() != title.strip().lower() else ""
        lines.append(
            f"<tr><td>{e(when(starts_at))}</td><td>{e(source)}</td>"
            f'<td>{e(venue)} · <a href="{e(url)}">{e(title)}</a>{about}</td>'
            f'<td class=num title="eigener Text + 2. Stufe">{own}{more}</td><td>{yes_cell}</td><td>{stop_cell}</td>'
            f"<td>{label_cell(label)}</td></tr>"
        )
    if not shown:
        lines.append('<tr><td colspan=7 class="muted">Keine Events für diese Auswahl.</td></tr>')
    return lines + ["</table>"]


def render(conn, params=None, now=None):
    params = {k: v for k, v in (params or {}).items() if k in ("quelle", "label") and v}
    now = now or datetime.now(BERLIN)
    events, counts, ctx = overview.funnel(conn, now)
    lines = [
        "<!doctype html><html lang=de><head><meta charset=utf-8>",
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>Clubnacht · Übersicht</title><style>{STYLE}</style></head><body><main>",
        "<h1>Clubnacht · Übersicht</h1>",
        f'<p class="muted">Stand {now:%d.%m.%Y %H:%M} · nur ansehen, Änderungen im Chat</p>',
    ]
    lines += sources_part(conn, events, params)
    lines += events_part(events, counts, ctx["thresholds"], params)
    lines.append("</main></body></html>")
    return "\n".join(lines)

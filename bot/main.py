"""Bot: Telegram bot and a Mini App with the findings.

- remembers everyone who pressed Start (table subscribers);
- after each collection is sorted by the worker, sends one summary with the taste matches only
  (SPEC 2 v6 T29; a day without matches: silence) and marks findings.sent_at;
- answers /start and /status;
- pushes "Neu nach deinem Geschmack" with 👍 / 👎 and stores the votes (SPEC 2 v6, bot/push.py);
- every day 10:00 (5 fresh cards, SPEC 2 part 9 T56) and on /radar: the radar, events just below the threshold (bot/radar.py);
- on the day of a Sameheads act's show, 10:00: "Heute: …" with the reason (SPEC 2 part 10 T62, bot/reminder.py);
- serves the Mini App page on PORT, the bot opens it inside Telegram.
"""

import html
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import db
from bot import dna, overview_page, proposals, push, radar, reminder, taste_view, why
from bot.events import BERLIN, digest_days, digest_title, event_line, today_in_hamburg, window
from worker.taste import evidence, wants_push

SERVICE = "bot"
HERE = Path(__file__).resolve().parent
SEND_EVERY_SECONDS = 60
LATEST = 5  # events listed after /start, the rest are in the feed
MAX_MESSAGE = 3800  # Telegram allows 4096 characters
# a collection counts for the digest only if it finished after this bot started:
# right after a deploy the morning run of the old code must not trigger an empty digest
STARTED_AT = datetime.now(timezone.utc)

COMMANDS = [
    {"command": "start", "description": "подписаться на находки"},
    {"command": "status", "description": "что было в последних прогонах"},
    {"command": "radar", "description": "что чуть не прошло по вкусу (7 дней)"},
    {"command": "taste", "description": "Geschmacks-DNA: was ich aus deinen 👍 / 👎 gelernt habe"},
]


def setting(name):
    return os.environ.get(name, "").strip()


def page_url():
    """Address of the Mini App: set by hand or taken from the platform (Railway, Coolify)."""
    url = (
        setting("MINI_APP_URL")
        or setting("RAILWAY_PUBLIC_DOMAIN")
        or setting("COOLIFY_URL")
    )
    if not url:
        return ""
    url = url.split(",")[0].strip()  # Coolify lists several domains separated by commas
    if not url.startswith("http"):
        url = f"https://{url}"
    return url.rstrip("/") + "/"


# ---------- Telegram ----------


def api(method, payload=None, timeout=20):
    base = setting("TELEGRAM_API") or "https://api.telegram.org"
    request = urllib.request.Request(
        f"{base}/bot{setting('TELEGRAM_TOKEN')}/{method}",
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())["result"]


def say(chat_id, text, button=True):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if button and page_url():
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": "Открыть ленту", "web_app": {"url": page_url()}}]
            ]
        }
    api("sendMessage", payload)


def say_with_buttons(chat_id, text, keyboard):
    """Returns Telegram's message (its message_id: a reply to it is Kirill's "why", SPEC 2 part 7 T52)."""
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return api("sendMessage", payload)


EVENT_ROWS = (
    "SELECT m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url FROM findings f"
    " JOIN materials m ON m.id = f.material_id"
)


def finding_lines(rows):
    return [
        f'• <a href="{html.escape(url)}">{html.escape(event_line(starts_at, venue, title, summary))}</a>'
        for starts_at, venue, title, summary, url in rows
    ]


def digest_text(days, rows, others=0):
    """SPEC 2 v6 T29: the taste matches of the given days + 'ещё N в ленте', cut to fit Telegram.
    others = events of those days that are not matches."""
    title = f"<b>{html.escape(digest_title(days))}</b>"
    lines, text = finding_lines(rows), title + "\n"
    for shown, line in enumerate(lines):
        if len(text) + len(line) + 60 > MAX_MESSAGE:
            others += len(lines) - shown
            break
        text += "\n" + line
    if others:
        text += f"\n\n… и ещё {others} в ленте."
    return text


def setup(conn):
    """Menu commands, the permanent page button, and a starting point for sending."""
    api("setMyCommands", {"commands": COMMANDS})
    if page_url():
        api(
            "setChatMenuButton",
            {
                "menu_button": {
                    "type": "web_app",
                    "text": "Лента",
                    "web_app": {"url": page_url()},
                }
            },
        )
    else:  # SPEC 2 part 14 T73: no Mini App on our server — Telegram keeps the old "Лента" button until told
        api("setChatMenuButton", {"menu_button": {"type": "default"}})
    # before the first subscriber, old findings count as sent: the bot pushes only what comes later
    if not conn.execute("SELECT 1 FROM subscribers LIMIT 1").fetchone():
        marked = conn.execute(
            "UPDATE findings SET sent_at = now() WHERE sent_at IS NULL"
        ).rowcount
        if marked:
            db.log(
                SERVICE,
                f"подписчиков нет, {marked} старых находок лежат в ленте, рассылать их не буду",
            )
    me = api("getMe")
    db.log(SERVICE, f"@{me['username']} на связи, лента {page_url() or 'без адреса'}")


def send_new(conn, now=None, started_at=None):
    """Morning digest (SPEC decision 9): once a day, after today's collection is sorted by the worker."""
    today = today_in_hamburg(now)
    already = conn.execute(
        "SELECT 1 FROM runs WHERE service = 'bot' AND status = 'finished' AND note LIKE %s",
        (f"сводка за {today:%Y-%m-%d}%",),
    ).fetchone()
    if already:
        return
    collected_today = conn.execute(
        "SELECT 1 FROM runs WHERE service = 'collector' AND status = 'finished'"
        " AND (finished_at AT TIME ZONE 'Europe/Berlin')::date = %s AND finished_at > %s",
        (today, started_at or STARTED_AT),
    ).fetchone()
    busy = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM materials WHERE status = 'new')"
        " OR EXISTS (SELECT 1 FROM runs WHERE service = 'collector' AND status IN ('started', 'running')"
        "            AND started_at > now() - interval '30 minutes')"
    ).fetchone()[0]
    subscribers = [row[0] for row in conn.execute("SELECT chat_id FROM subscribers")]
    if not collected_today or busy or not subscribers:
        return
    days = digest_days(today)
    events = conn.execute(
        "SELECT m.starts_at, coalesce(m.venue, f.entity), m.title, f.summary, m.url, f.jev, f.taste_artist,"
        " m.text, f.extra FROM findings f JOIN materials m ON m.id = f.material_id"
        " WHERE (m.starts_at AT TIME ZONE 'Europe/Berlin')::date = ANY(%s)"
        " AND m.starts_at >= now() - interval '6 hours' ORDER BY m.starts_at, m.venue",
        (days,),
    ).fetchall()
    thresholds = push.current_thresholds(conn)
    rows = [  # SPEC 2 part 8 T55: a match needs evidence, not only a title
        event[:5] for event in events
        if wants_push(event[5], event[6], thresholds) and evidence(event[5], event[6], thresholds, event[2], event[7], event[8])
    ]
    run_id = db.start_run(conn, SERVICE)
    if not rows:  # SPEC 2 v6 T29: a day without matches — the bot stays silent
        conn.execute("UPDATE findings SET sent_at = now() WHERE sent_at IS NULL")
        db.finish_run(
            conn, SERVICE, run_id, 0,
            f"сводка за {today:%Y-%m-%d}: совпадений нет, молчу ({len(events)} событий в ленте)",
        )
        return
    text = digest_text(days, rows, len(events) - len(rows))
    delivered = 0
    for chat_id in subscribers:
        try:
            say(chat_id, text)
            delivered += 1
        except urllib.error.HTTPError as error:
            if error.code == 403:  # the person blocked the bot
                conn.execute("DELETE FROM subscribers WHERE chat_id = %s", (chat_id,))
            db.log(SERVICE, f"чат {chat_id}: не доставлено, ответ {error.code}")
    conn.execute("UPDATE findings SET sent_at = now() WHERE sent_at IS NULL")
    db.finish_run(
        conn, SERVICE, run_id, len(rows),
        f"сводка за {today:%Y-%m-%d}: {len(rows)} совпадений из {len(events)} событий,"
        f" получили {delivered} из {len(subscribers)}",
    )


def status_text(conn):
    lines = []
    for service, name in (
        ("collector", "Сбор"),
        ("worker", "Разбор"),
        ("bot", "Рассылка"),
    ):
        run = conn.execute(
            "SELECT started_at, status, note FROM runs WHERE service = %s ORDER BY id DESC LIMIT 1",
            (service,),
        ).fetchone()
        if run:
            state = {"finished": "завершен", "failed": "упал"}.get(run[1], "идет")
            lines.append(
                f"{name}: {run[0].astimezone(timezone.utc):%d.%m %H:%M} UTC, {state}. {html.escape(run[2] or '')}"
            )
        else:
            lines.append(f"{name}: еще не было")
    findings, subscribers = conn.execute(
        "SELECT (SELECT count(*) FROM findings), (SELECT count(*) FROM subscribers)"
    ).fetchone()
    lines.append(f"\nВсего находок {findings}, подписчиков {subscribers}.")
    return "\n".join(lines)


def handle(conn, message):
    chat = message["chat"]
    if chat.get("type") != "private":
        return
    titled = why.receive(conn, chat["id"], message)  # SPEC 2 part 7 T52: a reply to a push / DNA / "Warum?"
    if titled:
        say(chat["id"], f"Danke, ich lese dein Warum zu „{html.escape(titled)}“ und sage dir gleich, was ich mir merke.",
            button=False)
        return
    words = (message.get("text") or "").split()
    command = words[0].split("@")[0] if words else ""
    if command == "/start":
        name = chat.get("username") or chat.get("first_name") or ""
        conn.execute(
            "INSERT INTO subscribers (chat_id, name) VALUES (%s, %s) ON CONFLICT (chat_id) DO NOTHING",
            (chat["id"], name),
        )
        latest = conn.execute(
            EVENT_ROWS + " WHERE m.starts_at >= now() ORDER BY m.starts_at LIMIT %s", (LATEST,)
        ).fetchall()
        text = (
            "Готово, вы подписаны. Каждое утро пришлю, что из афиши клубов Гамбурга по вкусу: в будни — на сегодня,"
            " в пятницу — на все выходные, в субботу и воскресенье — на этот день. Нет совпадений — молчу."
        )
        if latest:
            text += "\n\nБлижайшее:\n" + "\n".join(finding_lines(latest))
        text += "\n\nВся афиша на 14 дней в ленте: кнопка ниже или «Лента» рядом с полем ввода. /status покажет, как работают блоки."
        say(chat["id"], text)
        db.log(SERVICE, f"новый подписчик {name or chat['id']}")
    elif command == "/status":
        say(chat["id"], status_text(conn))
    elif command == "/radar":
        radar.send_radar(conn, say_with_buttons, [chat["id"]])
    elif command == "/taste":  # SPEC 2 part 6 T47, part 7 T54
        text, keyboard = taste_view.view(conn, chat["id"])
        say_with_buttons(chat["id"], text, keyboard)
    elif command.startswith("/"):
        say(chat["id"], "Я понимаю /start, /status, /radar и /taste. Афиша в ленте:")
    else:  # SPEC 2 part 12 T68: a text without a reply, and no vote in the last 30 minutes
        say(chat["id"], why.UNKNOWN)


def handle_callback(conn, query):
    """A 👍 / 👎 button: store the vote, mark the pressed button, a short confirmation."""
    data, message = query.get("data"), query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id") or query["from"]["id"]
    asked = why.parse(data)  # SPEC 2 part 7 T52: [💬 letzte Stimme begründen] -> a "Warum?" message to reply to
    if asked:
        channel, finding_id = asked
        api("answerCallbackQuery", {"callback_query_id": query["id"], "text": ""})
        sent = api("sendMessage", {"chat_id": chat_id, "text": why.ask_text(conn, finding_id), "parse_mode": "HTML",
                                   "reply_markup": {"force_reply": True, "input_field_placeholder": "Warum?"}})
        why.remember(conn, chat_id, sent, finding_id, channel, "why")
        return
    decided = proposals.press(conn, data)  # SPEC 2 part 6 T50 / T51: [übernehmen] [nein]
    if decided:
        toast, note = decided
        api("answerCallbackQuery", {"callback_query_id": query["id"], "text": toast})
        if note and message.get("message_id"):
            api("editMessageText", {"chat_id": chat_id, "message_id": message["message_id"], "parse_mode": "HTML",
                                    "text": html.escape(message.get("text") or "Vorschlag") + f"\n\n{note}"})
        return
    confirmed = (
        dna.press(conn, chat_id, data)  # T46 DNA
        or why.press(conn, chat_id, data)  # T54 korrigieren / delete a why
        or taste_view.press(conn, data, chat_id)  # T47 ✕ in /taste
    )
    if confirmed and confirmed[1] is None and data.startswith("kd"):  # a why deleted from /taste: show /taste again
        confirmed = (confirmed[0], *taste_view.view(conn, chat_id))
    if confirmed:
        toast, text, keyboard = confirmed
        api("answerCallbackQuery", {"callback_query_id": query["id"], "text": toast})
        if text is not None and message.get("message_id"):
            payload = {"chat_id": chat_id, "message_id": message["message_id"], "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True}
            if keyboard:
                payload["reply_markup"] = {"inline_keyboard": keyboard}
            api("editMessageText", payload)
        return
    turned = radar.press(conn, chat_id, data, radar.sent_at(message))
    if turned:  # SPEC 2 v6 T27b: radar card — vote, then the same message shows the next card
        vote, text, keyboard = turned
        api("answerCallbackQuery", {"callback_query_id": query["id"], "text": {1: "👍", -1: "👎"}.get(vote, "") + (push.DONE if vote else "")})
        if message.get("message_id"):
            payload = {
                "chat_id": chat_id,
                "message_id": message["message_id"],
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            if keyboard:
                payload["reply_markup"] = {"inline_keyboard": keyboard}
            api("editMessageText", payload)
        return
    reason = push.record_reason(conn, chat_id, data)  # SPEC 2 part 6 T44: why 👎
    vote = None if reason else push.record_vote(conn, chat_id, data)
    if reason:
        toast = "Danke"
    else:
        toast = ("👍" if vote[1] > 0 else "👎") + push.DONE if vote else ""
    api("answerCallbackQuery", {"callback_query_id": query["id"], "text": toast})
    if (vote or reason) and message.get("message_id"):
        keyboard = (message.get("reply_markup") or {}).get("inline_keyboard") or []
        api(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message["message_id"],
                "reply_markup": {"inline_keyboard": push.marked(keyboard, data)},
            },
        )


def poll_forever():
    """Long polling: asks Telegram for new messages and answers them."""
    offset = None
    while True:
        try:
            updates = api(
                "getUpdates",
                {"timeout": 30, "offset": offset, "allowed_updates": ["message", "callback_query"]},
                timeout=40,
            )
            if updates:
                with db.connect() as conn:
                    for update in updates:
                        offset = update["update_id"] + 1
                        if "message" in update:
                            handle(conn, update["message"])
                        elif "callback_query" in update:
                            handle_callback(conn, update["callback_query"])
        except urllib.error.HTTPError as error:
            if error.code == 409:
                # Telegram gives updates to one program at a time
                db.log(SERVICE, "409: этот токен уже слушает другая программа, бот ждет, пока она остановится")
            else:
                db.log(SERVICE, f"ошибка связи с Telegram: ответ {error.code}")
            time.sleep(5)
        except Exception as error:
            db.log(SERVICE, f"ошибка связи с Telegram: {error}")
            time.sleep(5)


def send_forever():
    while True:
        try:
            with db.connect() as conn:
                send_new(conn)
        except Exception as error:
            db.log(SERVICE, f"рассылка не прошла: {error}")
        try:
            with db.connect() as conn:
                push.push_new(conn, say_with_buttons)
        except Exception as error:
            db.log(SERVICE, f"пуш по вкусу не прошёл: {error}")
        try:
            with db.connect() as conn:
                radar.send_daily(conn, say_with_buttons)
        except Exception as error:
            db.log(SERVICE, f"радар не прошёл: {error}")
        try:
            with db.connect() as conn:
                reminder.send_today(conn, say_with_buttons)  # SPEC 2 part 10 T62
        except Exception as error:
            db.log(SERVICE, f"напоминание не прошло: {error}")
        try:
            with db.connect() as conn:
                dna.ask_new(conn, say_with_buttons)  # SPEC 2 part 6 T46
        except Exception as error:
            db.log(SERVICE, f"ДНК не показана: {error}")
        try:
            with db.connect() as conn:
                proposals.send_new(conn, say_with_buttons)  # SPEC 2 part 6 T50 / T51
                proposals.notify(conn, say_with_buttons)
                why.notify(conn, say_with_buttons)  # SPEC 2 part 7 T54
        except Exception as error:
            db.log(SERVICE, f"предложения не прошли: {error}")
        time.sleep(SEND_EVERY_SECONDS)


# ---------- Mini App page ----------


def iso(moment):
    return (
        moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if moment
        else None
    )


def page_data(conn):
    fields = (
        "id",
        "material_id",
        "summary",
        "reason",
        "title",
        "url",
        "date",
        "run_id",
        "source_id",
        "source",
        "source_url",
        "text",
        "sent_at",
        "model",
        "event_type",
    )
    first, last = window()
    findings = []
    # SPEC 1: only upcoming events in the 14-day window, the soonest first
    for row in conn.execute(
        "SELECT f.id, m.id, f.summary, coalesce(m.venue, f.entity), m.title, m.url, m.starts_at, m.run_id,"
        " s.id, s.name, s.url, left(m.text, 600), f.sent_at, f.model, f.event_type"
        " FROM findings f JOIN materials m ON m.id = f.material_id JOIN sources s ON s.id = m.source_id"
        " WHERE m.starts_at >= %s AND m.starts_at < %s"
        " ORDER BY m.starts_at, m.venue LIMIT 500",
        (first, last),
    ):
        finding = dict(zip(fields, row))
        finding["line"] = event_line(finding["date"], finding["reason"], finding["title"], finding["summary"])
        finding["date"], finding["sent_at"] = (
            iso(finding["date"]),
            iso(finding["sent_at"]),
        )
        findings.append(finding)

    run = conn.execute(
        "SELECT id, finished_at, status, items FROM runs WHERE service = 'collector' AND status <> 'started'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    run_info, sources = None, []
    if run:
        statuses = dict(
            conn.execute(
                "SELECT status, count(*) FROM materials WHERE run_id = %s GROUP BY status",
                (run[0],),
            ).fetchall()
        )
        added = sum(statuses.values())
        kept = conn.execute(
            "SELECT count(*) FROM findings f JOIN materials m ON m.id = f.material_id WHERE m.run_id = %s",
            (run[0],),
        ).fetchone()[0]
        sent = conn.execute(
            "SELECT count(*) FROM findings f JOIN materials m ON m.id = f.material_id"
            " WHERE m.run_id = %s AND f.sent_at IS NOT NULL",
            (run[0],),
        ).fetchone()[0]
        run_info = {
            "id": run[0],
            "finished_at": iso(run[1]),
            "status": run[2],
            "added": added,
            "processed": statuses.get("done", 0)
            + statuses.get("skipped", 0)
            + statuses.get("failed", 0),
            "kept": kept,
            "skipped": statuses.get("skipped", 0),
            "failed": statuses.get("failed", 0),
            "waiting": statuses.get("new", 0),
            "sent": sent,
        }
        sources = [
            {"name": name, "new": new}
            for name, new in conn.execute(
                "SELECT s.name, count(m.id) FROM sources s"
                " LEFT JOIN materials m ON m.source_id = s.id AND m.run_id = %s WHERE s.active GROUP BY s.id ORDER BY s.id",
                (run[0],),
            )
        ]
    totals = dict(
        zip(
            ("sources", "materials", "findings", "runs", "subscribers"),
            conn.execute(
                "SELECT (SELECT count(*) FROM sources WHERE active), (SELECT count(*) FROM materials),"
                " (SELECT count(*) FROM findings), (SELECT count(*) FROM runs), (SELECT count(*) FROM subscribers)"
            ).fetchone(),
        )
    )
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "totals": totals,
        "run": run_info,
        "sources": sources,
        "findings": findings,
    }


def render_page(conn):
    page = (
        (HERE / "template.html")
        .read_text(encoding="utf-8")
        .replace("/*BRAND*/", (HERE / "brand.css").read_text(encoding="utf-8"))
    )
    payload = json.dumps(page_data(conn), ensure_ascii=False).replace("</", "<\\/")
    return page.replace("/*DATA*/null/*END*/", payload)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path, _, query = self.path.partition("?")
        try:
            with db.connect() as conn:
                if path == "/health":
                    conn.execute("SELECT 1")
                    body, status, kind = b"ok", 200, "text/plain"
                elif path == "/":  # SPEC 2 part 15 T79: the overview; the old feed moved to /lenta
                    params = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
                    body, status, kind = (
                        overview_page.render(conn, params).encode("utf-8"),
                        200,
                        "text/html; charset=utf-8",
                    )
                elif path == "/lenta":
                    body, status, kind = (
                        render_page(conn).encode("utf-8"),
                        200,
                        "text/html; charset=utf-8",
                    )
                else:
                    body, status, kind = b"not found", 404, "text/plain"
        except Exception as error:
            db.log(SERVICE, f"страница не собралась: {error}")
            body, status, kind = b"database unavailable", 503, "text/plain"
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    with db.connect() as conn:
        db.init_schema(conn)
        if setting("TELEGRAM_TOKEN"):
            try:
                setup(conn)
            except Exception as error:
                db.log(SERVICE, f"не настроил бота: {error}")
    if setting("TELEGRAM_TOKEN"):
        threading.Thread(target=poll_forever, daemon=True).start()
        threading.Thread(target=send_forever, daemon=True).start()
    else:
        db.log(
            SERVICE,
            "переменная TELEGRAM_TOKEN пустая: бот молчит, работает только лента",
        )
    port = int(os.environ.get("PORT", "8080"))
    db.log(SERVICE, f"лента открыта на порту {port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()

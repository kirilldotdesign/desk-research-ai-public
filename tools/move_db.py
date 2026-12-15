"""SPEC 2 part 14 T74: move the database from the course's Coolify to our own server, without pg_dump.

The Coolify containers have no pg_dump for Postgres 17 and no way to download a file. So:

    python -m tools.move_db export --send     # in the bot container on Coolify: archive -> Kirill's Telegram chat
    python -m tools.move_db import FILE       # on the new server, in the worker container

export: every table of the public schema as CSV (COPY … TO STDOUT, with header) in one .tar.gz, plus counts.json.
import: the schema from db/schema.sql, every table emptied, the CSVs loaded in foreign-key order (parents first),
the SERIAL counters and radar_ids moved past the largest id. Prints the row counts, compared with counts.json.
No keys are in the base (they live in the environment), so the archive can go through Telegram.
"""

import argparse
import io
import json
import os
import sys
import tarfile
import urllib.request
import uuid
from datetime import datetime, timezone

import db

FREE_SEQUENCES = {"radar_ids": ("radar_cards", "radar_id")}  # sequences no column owns


def tables(conn):
    """The public tables, parents before children (foreign keys)."""
    names = [r[0] for r in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    )]
    parents = {name: set() for name in names}
    for child, parent in conn.execute(
        """SELECT c.conrelid::regclass::text, c.confrelid::regclass::text FROM pg_constraint c
           JOIN pg_namespace n ON n.oid = c.connamespace WHERE c.contype = 'f' AND n.nspname = 'public'"""
    ):
        if child in parents and parent != child:
            parents[child].add(parent)
    ordered, done = [], set()
    while len(ordered) < len(names):
        ready = [n for n in names if n not in done and parents[n] <= done]
        if not ready:
            raise RuntimeError(f"foreign key cycle among {sorted(set(names) - done)}")
        ordered += ready
        done.update(ready)
    return ordered


def count(conn, table):
    return conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]


def export(conn):
    """(archive bytes, {table: rows})."""
    buffer, counts = io.BytesIO(), {}
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for table in tables(conn):
            data = io.BytesIO()
            with conn.cursor().copy(f'COPY "{table}" TO STDOUT WITH (FORMAT csv, HEADER true)') as copy:
                for chunk in copy:
                    data.write(chunk)
            counts[table] = count(conn, table)
            _add(tar, f"{table}.csv", data.getvalue())
        _add(tar, "counts.json", json.dumps(counts, indent=1).encode())
    return buffer.getvalue(), counts


def _add(tar, name, data):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def restore(conn, archive):
    """Load an export into this base (schema first). Returns ({table: rows now}, {table: rows in the archive})."""
    db.init_schema(conn)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
    expected = json.loads(files.pop("counts.json"))
    order = tables(conn)
    missing = [t for t in expected if t not in order]
    if missing:
        raise RuntimeError(f"tables in the archive but not in schema.sql: {missing}")
    conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in order) + " RESTART IDENTITY CASCADE")
    for table in order:
        data = files.get(f"{table}.csv")
        if not data:
            continue
        header = data.split(b"\n", 1)[0].decode().strip()
        columns = ", ".join(f'"{c}"' for c in header.split(","))
        with conn.cursor().copy(f'COPY "{table}" ({columns}) FROM STDIN WITH (FORMAT csv, HEADER true)') as copy:
            copy.write(data)
    _counters(conn, order)
    return {t: count(conn, t) for t in order}, expected


def _counters(conn, order):
    """SERIAL counters and the free sequences past the largest value, so the next INSERT does not collide."""
    for table in order:
        for (column,) in conn.execute(
            """SELECT a.attname FROM pg_attribute a
               WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
                 AND pg_get_serial_sequence(%s, a.attname) IS NOT NULL""",
            (f'"{table}"', f'"{table}"'),
        ).fetchall():
            conn.execute(
                f"""SELECT setval(pg_get_serial_sequence(%s, %s), coalesce(max("{column}"), 1),
                                  max("{column}") IS NOT NULL) FROM "{table}" """,
                (f'"{table}"', column),
            )
    for sequence, (table, column) in FREE_SEQUENCES.items():
        if table in order:
            conn.execute(
                f"""SELECT setval(%s, coalesce(max("{column}"), 1), max("{column}") IS NOT NULL) FROM "{table}" """,
                (sequence,),
            )


def send(archive, name, chat_ids, token, base="https://api.telegram.org"):
    """The archive as a Telegram document (multipart) to every chat."""
    for chat_id in chat_ids:
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{name}\"\r\n"
            "Content-Type: application/gzip\r\n\r\n"
        ).encode() + archive + f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(
            f"{base}/bot{token}/sendDocument", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            json.loads(response.read())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    out = sub.add_parser("export")
    out.add_argument("--send", action="store_true", help="send the archive to every subscriber's Telegram chat")
    out.add_argument("--file", help="also write the archive here")
    into = sub.add_parser("import")
    into.add_argument("file")
    args = parser.parse_args(argv)
    conn = db.connect()
    if args.command == "export":
        archive, counts = export(conn)
        name = f"clubnacht-{datetime.now(timezone.utc):%Y%m%d-%H%M}.tar.gz"
        if args.file:
            with open(args.file, "wb") as f:
                f.write(archive)
        if args.send:
            chats = [r[0] for r in conn.execute("SELECT chat_id FROM subscribers")]
            send(archive, name, chats, os.environ["TELEGRAM_TOKEN"])
        print(f"{name}: {len(archive)} bytes, {sum(counts.values())} rows")
        for table, n in counts.items():
            print(f"{table}: {n}")
        return 0
    with open(args.file, "rb") as f:
        now, expected = restore(conn, f.read())
    wrong = {t: (n, now.get(t)) for t, n in expected.items() if now.get(t) != n}
    for table, n in now.items():
        print(f"{table}: {n}" + ("" if expected.get(table, 0) == n else f"  (archive: {expected.get(table, 0)})"))
    print("OK" if not wrong else f"DIFFERENT: {wrong}")
    return 0 if not wrong else 1


if __name__ == "__main__":
    sys.exit(main())

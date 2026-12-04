"""Create the database and tables, then import any data left over from the old JSON files.

    .\\.venv\\Scripts\\python.exe setup_db.py

Safe to run more than once: the database and tables are only created if missing, and rows that are
already there are left alone. Nothing under data/ is deleted — the JSON files stay as a backup.
"""

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import conninfo_to_dict, make_conninfo  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from app import db  # noqa: E402

DATA = ROOT / "data"


def ensure_database(url: str) -> str:
    """Create the target database if it doesn't exist. Returns its name."""
    info = conninfo_to_dict(url)
    name = info.get("dbname")
    if not name:
        sys.exit("DATABASE_URL has no database name, e.g. .../ai_bot")
    admin = make_conninfo(**{**info, "dbname": "postgres"})
    with psycopg.connect(admin, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists:
            print(f"  database '{name}' already exists")
        else:
            # The name comes from the operator's own .env, but quote it properly anyway.
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            print(f"  created database '{name}'")
    return name


def _stamp(seconds) -> datetime:
    return datetime.fromtimestamp(float(seconds or time.time()), timezone.utc)


def migrate_conversations(cur) -> int:
    folder = DATA / "conversations"
    if not folder.exists():
        return 0
    done = 0
    for path in sorted(folder.glob("*.json")):
        try:
            conv = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  skipped {path.name}: {exc}")
            continue
        cur.execute(
            """INSERT INTO conversations (id, title, created_at, updated_at, messages)
                    VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (conv["id"], conv.get("title", ""), _stamp(conv.get("created_at")),
             _stamp(conv.get("updated_at")), Jsonb(conv.get("messages", []))),
        )
        done += cur.rowcount
    return done


def migrate_files(cur) -> int:
    folder = DATA / "files"
    if not folder.exists():
        return 0
    done = 0
    for path in sorted(folder.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  skipped {path.name}: {exc}")
            continue
        cur.execute(
            """INSERT INTO files (id, kind, name, ext, size, chars, meta, created_at, text, mime, stored)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (doc["id"], doc.get("kind", "document"), doc["name"], doc.get("ext", ""),
             doc.get("size", 0), doc.get("chars", 0), Jsonb(doc.get("meta", {})),
             _stamp(doc.get("created_at")), doc.get("text"), doc.get("mime"), doc.get("stored")),
        )
        done += cur.rowcount
    return done


def migrate_notes(cur) -> int:
    path = DATA / "notes.json"
    if not path.exists():
        return 0
    try:
        notes = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"  skipped notes.json: {exc}")
        return 0
    done = 0
    for note in notes:
        saved = note.get("saved_at")
        cur.execute(
            """INSERT INTO notes (title, content, saved_at)
                    VALUES (%s, %s, COALESCE(%s::timestamptz, now()))
               ON CONFLICT (lower(title)) DO NOTHING""",
            (note["title"], note.get("content", ""), saved),
        )
        done += cur.rowcount
    return done


TABLES = ("conversations", "files", "notes")


def legacy_json() -> list[Path]:
    """Whatever is left of the old file-based store. Empty once it has been cleaned up."""
    found = sorted((DATA / "conversations").glob("*.json"))
    found += sorted((DATA / "files").glob("*.json"))
    if (DATA / "notes.json").exists():
        found.append(DATA / "notes.json")
    return found


def main() -> None:
    try:
        url = db.dsn()
    except RuntimeError as exc:
        sys.exit(str(exc))

    print("PostgreSQL setup")
    ensure_database(url)

    db.init_schema()
    print("  tables ready")

    leftover = legacy_json()
    if leftover:
        print(f"Importing {len(leftover)} JSON file(s) from the old file-based store ...")
        with db.cursor() as cur:
            counts = {
                "conversations": migrate_conversations(cur),
                "files": migrate_files(cur),
                "notes": migrate_notes(cur),
            }
        for table, n in counts.items():
            print(f"  {table}: {n} imported" + ("" if n else " (nothing new)"))
    else:
        print("No leftover JSON files under data/ — nothing to import.")

    with db.cursor() as cur:
        for table in TABLES:
            total = cur.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
            print(f"  {table}: {total} rows now")
    db.close()

    if leftover:
        print("\nDone. The JSON files under data/ were left in place as a backup; "
              "delete them once you're happy.")
    else:
        print("\nDone.")


if __name__ == "__main__":
    main()

"""Conversation persistence: one row per conversation in the PostgreSQL `conversations` table.

Messages are stored as a single jsonb column rather than a child table. The app only ever reads
and writes a conversation's history as a whole — it goes straight to the OpenAI API in that
shape — so splitting it into rows would add a mapping layer and buy nothing. jsonb keeps it
queryable if that changes.

Timestamps are timestamptz in the database and float epoch seconds at this module's boundary,
which is what the HTTP API and the UI already expect.
"""

import re
import time
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from . import db

ID_PATTERN = r"^[a-f0-9]{32}$"
_ID = re.compile(ID_PATTERN)


def valid_id(conv_id: str) -> bool:
    return bool(conv_id and _ID.match(conv_id))


def _check(conv_id: str) -> str:
    if not valid_id(conv_id):
        raise ValueError("invalid conversation id")
    return conv_id


def _stamp(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


def new(conv_id: str) -> dict:
    now = time.time()
    return {"id": conv_id, "title": "", "created_at": now, "updated_at": now, "messages": []}


def load(conv_id: str) -> dict | None:
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, title, created_at, updated_at, messages FROM conversations WHERE id = %s",
            (_check(conv_id),),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "title": row["title"],
        "created_at": row["created_at"].timestamp(),
        "updated_at": row["updated_at"].timestamp(),
        "messages": row["messages"],
    }


def save(conv: dict, touch: bool = True) -> None:
    if touch:
        conv["updated_at"] = time.time()
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO conversations (id, title, created_at, updated_at, messages)
                 VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE
                    SET title = EXCLUDED.title,
                        updated_at = EXCLUDED.updated_at,
                        messages = EXCLUDED.messages
            """,
            (_check(conv["id"]), conv["title"], _stamp(conv["created_at"]),
             _stamp(conv["updated_at"]), Jsonb(conv["messages"])),
        )


def delete(conv_id: str) -> bool:
    with db.cursor() as cur:
        cur.execute("DELETE FROM conversations WHERE id = %s", (_check(conv_id),))
        return cur.rowcount > 0


def list_all() -> list[dict]:
    with db.cursor() as cur:
        cur.execute(
            """SELECT id, COALESCE(NULLIF(title, ''), 'New chat') AS title, updated_at
                 FROM conversations
             ORDER BY updated_at DESC"""
        )
        return [{"id": r["id"], "title": r["title"], "updated_at": r["updated_at"].timestamp()}
                for r in cur]


def fallback_title(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 50 else text[:47].rstrip() + "…"

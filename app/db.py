"""PostgreSQL storage: connection pool and schema.

Everything the app persists — conversations, uploaded files and the agent's notes — lives in
PostgreSQL. Image binaries are the one exception: they stay on disk under data/files/ and the
database holds the filename, because streaming a file beats pushing megabytes through the DB.

Set DATABASE_URL in .env, e.g.
    DATABASE_URL=postgresql://postgres:secret@localhost:5432/ai_bot

The pool is synchronous. Every query here is a primary-key lookup or a single-row write against a
local server, so the sub-millisecond block of the event loop is no worse than the file reads this
replaced, and it keeps store.py / files.py callable from both sync and async code.
"""

import os
from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# Ids are the 32-char hex uuid4 the app already generates. The CHECK is belt-and-braces: the
# callers validate too, but a malformed id should never reach a row.
SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id          text        PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    title       text        NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    messages    jsonb       NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS conversations_updated_at_idx ON conversations (updated_at DESC);

CREATE TABLE IF NOT EXISTS files (
    id          text        PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    kind        text        NOT NULL DEFAULT 'document',
    name        text        NOT NULL,
    ext         text        NOT NULL,
    size        bigint      NOT NULL,
    chars       integer     NOT NULL DEFAULT 0,
    meta        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    text        text,
    mime        text,
    stored      text
);

CREATE TABLE IF NOT EXISTS notes (
    id        bigserial   PRIMARY KEY,
    title     text        NOT NULL,
    content   text        NOT NULL,
    saved_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS notes_title_lower_idx ON notes (lower(title));
"""

MISSING_URL = (
    "DATABASE_URL is not set. Add it to .env, for example:\n"
    "    DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/ai_bot\n"
    "Then create the database and tables with:  python setup_db.py"
)

_pool: ConnectionPool | None = None


def dsn() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(MISSING_URL)
    return url


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(dsn(), min_size=1, max_size=10, open=True,
                               kwargs={"row_factory": dict_row})
    return _pool


@contextmanager
def cursor():
    """A cursor in its own transaction: it commits on success, rolls back on an exception."""
    with pool().connection() as conn:
        with conn.cursor() as cur:
            yield cur


def init_schema() -> None:
    """Create the tables if they aren't there yet. Safe to run on every start."""
    with pool().connection() as conn:
        conn.execute(SCHEMA)  # no params, so psycopg sends it as one multi-statement batch


def close() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None

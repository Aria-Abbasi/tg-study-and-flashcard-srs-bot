"""Async SQLite access with WAL pragmas, ordered migrations and transactions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

from time_utils import to_iso, utc_now

PRAGMA_STATEMENTS: tuple[str, ...] = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=5000",
    "PRAGMA synchronous=NORMAL",
)


@dataclass(frozen=True, slots=True)
class Migration:
    """One ordered, forward-only schema change."""

    version: int
    description: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        description="core decks, cards, reviews, quiz sessions and reminders",
        statements=(
            """
            CREATE TABLE IF NOT EXISTS decks (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                source_name TEXT,
                card_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS cards (
                id TEXT PRIMARY KEY,
                deck_id TEXT NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                explanation TEXT NOT NULL DEFAULT '',
                options_json TEXT,
                correct_index INTEGER,
                kind TEXT NOT NULL CHECK (kind IN ('qa', 'mcq')),
                ease_factor REAL NOT NULL DEFAULT 2.5,
                interval_days INTEGER NOT NULL DEFAULT 0,
                repetitions INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                due_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_reviewed_at TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_cards_due_at ON cards(due_at)",
            "CREATE INDEX IF NOT EXISTS idx_cards_deck_id ON cards(deck_id)",
            """
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                rating INTEGER NOT NULL,
                reviewed_at TEXT NOT NULL,
                prev_interval INTEGER NOT NULL,
                next_interval INTEGER NOT NULL,
                prev_ease REAL NOT NULL,
                next_ease REAL NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_reviews_card_id ON reviews(card_id, reviewed_at)",
            """
            CREATE TABLE IF NOT EXISTS quiz_sessions (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                deck_id TEXT NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
                mode TEXT NOT NULL CHECK (mode IN ('free', 'due', 'mcq')),
                started_at TEXT NOT NULL,
                completed_at TEXT,
                answered INTEGER NOT NULL DEFAULT 0,
                correct INTEGER NOT NULL DEFAULT 0
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_quiz_sessions_user_id ON quiz_sessions(user_id)",
            """
            CREATE TABLE IF NOT EXISTS session_items (
                session_id TEXT NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
                card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                answered_at TEXT,
                rating INTEGER,
                PRIMARY KEY (session_id, card_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_session_items_position "
            "ON session_items(session_id, position)",
            """
            CREATE TABLE IF NOT EXISTS review_reminders (
                user_id INTEGER NOT NULL,
                sent_on TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (user_id, sent_on)
            )
            """,
        ),
    ),
    Migration(
        version=2,
        description="one open quiz session per user and deck",
        statements=(
            """
            UPDATE quiz_sessions SET completed_at = started_at
            WHERE completed_at IS NULL
              AND rowid NOT IN (
                  SELECT MAX(rowid) FROM quiz_sessions
                  WHERE completed_at IS NULL
                  GROUP BY user_id, deck_id
              )
            """,
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_quiz_sessions_open "
            "ON quiz_sessions(user_id, deck_id) WHERE completed_at IS NULL",
        ),
    ),
)


class Database:
    """A single aiosqlite connection configured for a WAL journal."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._connection: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()
        self._initialized = False

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Database.connect() must be awaited before use")
        return self._connection

    async def connect(self) -> aiosqlite.Connection:
        if self._connection is not None:
            return self._connection
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(self.path)
        connection.row_factory = aiosqlite.Row
        for pragma in PRAGMA_STATEMENTS:
            await connection.execute(pragma)
        await connection.commit()
        self._connection = connection
        return connection

    async def initialize(self) -> None:
        """Open the connection, apply pragmas and run pending migrations."""

        await self.connect()
        await self._apply_migrations()
        self._initialized = True

    async def _apply_migrations(self) -> None:
        connection = self.connection
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        await connection.commit()
        cursor = await connection.execute("SELECT version FROM schema_migrations")
        rows = await cursor.fetchall()
        applied = {int(row["version"]) for row in rows}
        for migration in MIGRATIONS:
            if migration.version in applied:
                continue
            async with self.transaction() as transaction:
                for statement in migration.statements:
                    await transaction.execute(statement)
                await transaction.execute(
                    "INSERT INTO schema_migrations (version, description, applied_at)"
                    " VALUES (?, ?, ?)",
                    (migration.version, migration.description, to_iso(utc_now())),
                )

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialise writers and commit or roll back atomically."""

        connection = self.connection
        async with self._write_lock:
            await connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                await connection.rollback()
                raise
            else:
                await connection.commit()

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self.transaction() as connection:
            cursor = await connection.execute(sql, tuple(params))
            return int(cursor.lastrowid or 0)

    async def execute_update(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self.transaction() as connection:
            cursor = await connection.execute(sql, tuple(params))
            return int(cursor.rowcount or 0)

    async def fetch_one(
        self, sql: str, params: Sequence[Any] = ()
    ) -> aiosqlite.Row | None:
        cursor = await self.connection.execute(sql, tuple(params))
        row = await cursor.fetchone()
        await cursor.close()
        return row

    async def fetch_all(
        self, sql: str, params: Sequence[Any] = ()
    ) -> list[aiosqlite.Row]:
        cursor = await self.connection.execute(sql, tuple(params))
        rows = await cursor.fetchall()
        await cursor.close()
        return list(rows)

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None
        self._initialized = False

    @property
    def initialized(self) -> bool:
        return self._initialized

"""SQLite persistence for Resident AI conversations and messages."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from orion.conversations.models import Conversation, ConversationMessage


class ConversationStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._migrate()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.db_path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _migrate(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversation_schema_migrations (
                    version INTEGER PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    message_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id)
                        ON DELETE CASCADE,
                    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(
                        status IN ('pending','complete','cancelled','failed')
                    )
                );
                CREATE INDEX IF NOT EXISTS ix_conversation_messages_order
                    ON conversation_messages(conversation_id, created_at, message_id);
                INSERT OR IGNORE INTO conversation_schema_migrations(version) VALUES (1);
                """
            )
            # A process interruption may leave a pending assistant turn. Keep
            # its partial text and make the interruption visible on next open.
            connection.execute(
                "UPDATE conversation_messages SET status='failed' "
                "WHERE role='assistant' AND status='pending'"
            )

    def create(self, conversation: Conversation) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO conversations VALUES (?,?,?,?)",
                (
                    conversation.conversation_id,
                    conversation.title,
                    conversation.created_at,
                    conversation.updated_at,
                ),
            )

    def list(self) -> list[Conversation]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM conversations ORDER BY updated_at DESC, conversation_id"
            ).fetchall()
        return [Conversation(**dict(row)) for row in rows]

    def get(self, conversation_id: str) -> Conversation | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM conversations WHERE conversation_id=?", (conversation_id,)
            ).fetchone()
        return Conversation(**dict(row)) if row else None

    def messages(
        self, conversation_id: str, *, limit: int | None = None
    ) -> list[ConversationMessage]:
        """Return messages in order; ``limit`` keeps only the most recent ones."""
        with self._lock, self._connect() as connection:
            if limit is None:
                rows = connection.execute(
                    "SELECT * FROM conversation_messages WHERE conversation_id=? ORDER BY rowid",
                    (conversation_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT m.* FROM conversation_messages m "
                    "JOIN (SELECT rowid AS rid FROM conversation_messages "
                    "WHERE conversation_id=? ORDER BY rowid DESC LIMIT ?) w "
                    "ON m.rowid = w.rid ORDER BY m.rowid",
                    (conversation_id, max(1, int(limit))),
                ).fetchall()
        return [ConversationMessage(**dict(row)) for row in rows]

    def add_message(self, message: ConversationMessage) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO conversation_messages VALUES (?,?,?,?,?,?)",
                (
                    message.message_id,
                    message.conversation_id,
                    message.role,
                    message.content,
                    message.created_at,
                    message.status,
                ),
            )
            connection.execute(
                "UPDATE conversations SET updated_at=? WHERE conversation_id=?",
                (message.created_at, message.conversation_id),
            )

    def finish_message(self, message_id: str, *, content: str, status: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE conversation_messages SET content=?, status=? WHERE message_id=?",
                (content, status, message_id),
            )

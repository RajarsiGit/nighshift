"""Checkpointer + the Slack-thread -> incident index, on SQLite or Postgres."""

from __future__ import annotations

import sqlite3
import threading


def is_postgres(url: str) -> bool:
    return url.startswith(("postgres://", "postgresql://"))


def make_checkpointer(url: str):
    """Return (checkpointer, closer)."""
    if is_postgres(url):
        from langgraph.checkpoint.postgres import PostgresSaver  # pip install 'nightshift[postgres]'
        from psycopg import Connection
        from psycopg.rows import dict_row

        conn = Connection.connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row)
        saver = PostgresSaver(conn)
        saver.setup()
        return saver, conn.close
    from langgraph.checkpoint.sqlite import SqliteSaver

    conn = sqlite3.connect(url, check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    return saver, conn.close


class ThreadIndex:
    """Maps a Slack (channel, thread_ts) to the incident id / LangGraph thread_id."""

    def __init__(self, url: str):
        self._lock = threading.Lock()
        if is_postgres(url):
            import psycopg

            self.conn = psycopg.connect(url, autocommit=True)
            self.ph = "%s"
        else:
            self.conn = sqlite3.connect(url, check_same_thread=False, isolation_level=None)
            self.ph = "?"
        self._exec(
            "CREATE TABLE IF NOT EXISTS nightshift_threads ("
            " channel TEXT NOT NULL, thread_ts TEXT NOT NULL, incident_id TEXT NOT NULL,"
            " PRIMARY KEY (channel, thread_ts))"
        )

    def _exec(self, sql: str, params: tuple = ()):
        with self._lock:
            cur = self.conn.cursor()
            cur.execute(sql.replace("?", self.ph), params)
            return cur.fetchone() if cur.description else None

    def put(self, channel: str, thread_ts: str, incident_id: str) -> None:
        self._exec(
            "INSERT INTO nightshift_threads (channel, thread_ts, incident_id) VALUES (?, ?, ?) "
            "ON CONFLICT (channel, thread_ts) DO UPDATE SET incident_id = excluded.incident_id",
            (channel, thread_ts, incident_id),
        )

    def get(self, channel: str, thread_ts: str) -> str | None:
        row = self._exec("SELECT incident_id FROM nightshift_threads WHERE channel = ? AND thread_ts = ?", (channel, thread_ts))
        return row[0] if row else None

    def close(self) -> None:
        self.conn.close()

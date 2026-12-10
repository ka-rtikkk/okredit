"""Pure-Python PostgreSQL connection adapter (pg8000) and schema initializer for Okredit on Neon."""

from __future__ import annotations

import os
import ssl
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pg8000.dbapi
from dotenv import load_dotenv

DB_DIR = Path(__file__).resolve().parent
BACKEND_DIR = DB_DIR.parent.parent
ENV_PATH = BACKEND_DIR / ".env"
SCHEMA_PATH = DB_DIR / "schema.sql"


def get_database_url(*, prefer_unpooled: bool = False) -> str:
    """Load DATABASE_URL from environment / backend/.env.

    Per Neon Postgres best practices, schema migrations prefer DATABASE_URL_UNPOOLED
    (direct compute connection) when available, while runtime OLTP queries use the
    pooled DATABASE_URL.
    """
    load_dotenv(ENV_PATH, override=False)
    if prefer_unpooled:
        unpooled = os.getenv("DATABASE_URL_UNPOOLED")
        if unpooled:
            return unpooled
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError(
            f"DATABASE_URL is not set in environment or {ENV_PATH}. "
            "Run `neon env pull --file backend/.env` first."
        )
    return db_url


class DictCursor:
    """PEP-249 cursor wrapper returning rows as `dict[str, Any]`."""

    def __init__(self, raw_cursor: Any) -> None:
        self._cur = raw_cursor

    def __enter__(self) -> DictCursor:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def execute(self, query: str, params: Sequence[Any] | None = None) -> DictCursor:
        if params is not None:
            self._cur.execute(query, tuple(params))
        else:
            self._cur.execute(query)
        return self

    def executemany(self, query: str, param_seq: Iterable[Sequence[Any]]) -> DictCursor:
        self._cur.executemany(query, [tuple(p) for p in param_seq])
        return self

    def _columns(self) -> list[str]:
        desc = self._cur.description
        if not desc:
            return []
        return [
            col[0].decode("utf-8") if isinstance(col[0], bytes) else str(col[0]) for col in desc
        ]

    def fetchone(self) -> dict[str, Any] | None:
        row = self._cur.fetchone()
        if row is None:
            return None
        cols = self._columns()
        return dict(zip(cols, row, strict=True))

    def fetchall(self) -> list[dict[str, Any]]:
        rows = self._cur.fetchall()
        if not rows:
            return []
        cols = self._columns()
        return [dict(zip(cols, r, strict=True)) for r in rows]

    def close(self) -> None:
        self._cur.close()


class DictConnection:
    """Thin ACID transaction wrapper over pg8000.dbapi.Connection."""

    def __init__(self, raw_conn: pg8000.dbapi.Connection) -> None:
        self._conn = raw_conn

    def __enter__(self) -> DictConnection:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is not None:
                self._conn.rollback()
        finally:
            self.close()

    def cursor(self) -> DictCursor:
        return DictCursor(self._conn.cursor())

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        try:
            yield
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def get_connection(*, prefer_unpooled: bool = False) -> DictConnection:
    """Open a TLS-verified PostgreSQL connection to Neon configured with dict rows."""
    url = get_database_url(prefer_unpooled=prefer_unpooled)
    parsed = urlparse(url)
    if not parsed.hostname or not parsed.path:
        raise ValueError("Invalid DATABASE_URL format")

    query_params = parse_qs(parsed.query)
    sslmode = (query_params.get("sslmode", ["require"])[0]).lower()
    ssl_ctx: ssl.SSLContext | None = None
    if sslmode != "disable":
        ssl_ctx = ssl.create_default_context()

    raw_conn = pg8000.dbapi.connect(
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        host=parsed.hostname,
        port=parsed.port or 5432,
        database=parsed.path.lstrip("/"),
        ssl_context=ssl_ctx,
        timeout=30,
    )
    return DictConnection(raw_conn)


def _split_sql_statements(sql_script: str) -> list[str]:
    """Strip `--` line comments and split a DDL script into individual SQL statements."""
    cleaned_lines = [
        line for line in sql_script.splitlines() if not line.strip().startswith("--")
    ]
    joined = "\n".join(cleaned_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def init_db(schema_path: Path = SCHEMA_PATH) -> list[str]:
    """Execute schema.sql against Neon using direct connection and verify created tables."""
    sql_script = schema_path.read_text(encoding="utf-8")
    statements = _split_sql_statements(sql_script)

    with get_connection(prefer_unpooled=True) as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                for stmt in statements:
                    cur.execute(stmt)

                # Seed singleton system accounts idempotently
                cur.execute(
                    """
                    INSERT INTO accounts (owner_type, owner_id)
                    VALUES ('LENDER_POOL', 'SYSTEM'), ('INTEREST_INCOME', 'SYSTEM')
                    ON CONFLICT (owner_type, owner_id) DO NOTHING
                    """
                )
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name IN ('accounts', 'loans', 'repayment_schedule', 'ledger_entries')
                    ORDER BY table_name
                    """
                )
                tables = [str(row["table_name"]) for row in cur.fetchall()]
    return tables


if __name__ == "__main__":
    created_tables = init_db()
    print(f"Initialized Okredit Neon PostgreSQL schema. Verified tables: {created_tables}")

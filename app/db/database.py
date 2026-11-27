"""PostgreSQL persistence setup for the Azapata reservation MVP.

All writers must acquire the transaction-scoped advisory lock
``pg_advisory_xact_lock(60162026)`` before expiring holds, checking availability,
and changing reservations. This serializes the MVP's critical section across
application workers while keeping expiry and a new claim atomic.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row


_WRITE_LOCK_KEY = 60162026

_SCHEMA_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS seats (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS reservations (
        id TEXT PRIMARY KEY,
        seat_id INTEGER NOT NULL REFERENCES seats(id),
        start_at TIMESTAMPTZ NOT NULL,
        end_at TIMESTAMPTZ NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('held', 'confirmed')),
        expires_at TIMESTAMPTZ,
        owner_token TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        CONSTRAINT ck_reservations_valid_slot CHECK (
            end_at - start_at = INTERVAL '30 minutes'
            AND (start_at AT TIME ZONE 'UTC')::date = (end_at AT TIME ZONE 'UTC')::date
            AND EXTRACT(MINUTE FROM (start_at AT TIME ZONE 'UTC')) IN (0, 30)
            AND EXTRACT(SECOND FROM (start_at AT TIME ZONE 'UTC')) = 0
            AND EXTRACT(SECOND FROM (end_at AT TIME ZONE 'UTC')) = 0
            AND (start_at AT TIME ZONE 'UTC')::time >= TIME '09:00'
            AND (end_at AT TIME ZONE 'UTC')::time <= TIME '19:00'
        ),
        CONSTRAINT ck_reservations_expiration_by_status CHECK (
            (status = 'held' AND expires_at IS NOT NULL)
            OR (status = 'confirmed' AND expires_at IS NULL)
        ),
        CONSTRAINT uq_reservations_seat_start_at UNIQUE (seat_id, start_at)
    )""",
    """CREATE INDEX IF NOT EXISTS ix_reservations_overlap_lookup
        ON reservations (seat_id, start_at, end_at)""",
    """CREATE INDEX IF NOT EXISTS ix_reservations_calendar_lookup
        ON reservations (start_at, end_at)""",
    """CREATE INDEX IF NOT EXISTS ix_reservations_held_expiration
        ON reservations (expires_at) WHERE status = 'held'""",
)

_SEED_SEATS = (
    (1, "El Saloon"),
    (2, "La Diligencia"),
    (3, "El Forajido"),
)


def _database_url() -> str:
    """Return the required PostgreSQL URL without ever echoing it in errors."""
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL is required to connect to PostgreSQL.")

    try:
        scheme = urlsplit(database_url).scheme.lower()
    except ValueError:
        scheme = ""
    if scheme not in {"postgresql", "postgres"}:
        raise RuntimeError("DATABASE_URL must use the postgresql:// or postgres:// scheme.")
    return database_url


def get_connection() -> psycopg.Connection:
    """Open a dict-row PostgreSQL connection; the caller must close it."""
    database_url = _database_url()
    try:
        connection = psycopg.connect(database_url, row_factory=dict_row, autocommit=False)
        connection.execute(
            "SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ COMMITTED"
        )
        connection.commit()
    except psycopg.Error:
        # Driver diagnostics can contain connection details. Keep credentials
        # and the configured URI out of surfaced application errors.
        if "connection" in locals():
            connection.close()
        raise RuntimeError("Could not connect to PostgreSQL using DATABASE_URL.") from None
    return connection


def init_db() -> None:
    """Create the schema and seed seats, safely repeatable across workers."""
    connection = get_connection()
    try:
        # The same transaction-scoped lock is required by all reservation
        # writers; using it here serializes first-time DDL across app workers.
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (_WRITE_LOCK_KEY,))
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO seats (id, name) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                _SEED_SEATS,
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

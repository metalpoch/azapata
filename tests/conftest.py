from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import uuid

import pytest
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
from psycopg import sql


@pytest.fixture
def client(monkeypatch):
    """Run each integration test in its own isolated PostgreSQL schema."""
    test_database_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not test_database_url:
        pytest.skip("PostgreSQL requerido: define TEST_DATABASE_URL para tests de integración.")

    # Force the application (including its .env loader) to use the dedicated
    # test database. Never fall back to DATABASE_URL, which may be production.
    monkeypatch.setenv("DATABASE_URL", test_database_url)
    schema = f"azapata_test_{uuid.uuid4().hex}"
    options = f"-c search_path={schema}"

    # Create and drop the schema using quoted identifiers. Schema names are
    # random per test, so concurrent test clients cannot share reservation data.
    with psycopg.connect(test_database_url, row_factory=dict_row, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

    def test_connection():
        connection = psycopg.connect(
            test_database_url,
            options=options,
            row_factory=dict_row,
            autocommit=False,
        )
        connection.execute(
            "SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ COMMITTED"
        )
        connection.commit()
        return connection

    try:
        # Patch both symbols: init_db resolves database.get_connection while
        # the service module imported its own get_connection reference.
        import app.db.database as database
        import app.services as services

        monkeypatch.setattr(database, "get_connection", test_connection)
        monkeypatch.setattr(services, "get_connection", test_connection)

        # Import only after selecting DATABASE_URL and patching both connection
        # entry points; TestClient enters the app lifespan and initializes schema.
        from app.main import app

        with TestClient(app) as test_client:
            test_client.test_schema = schema
            yield test_client
    finally:
        with psycopg.connect(test_database_url, row_factory=dict_row, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )


def next_slot(
    *, days: int = 0, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """Return the next valid UTC half-hour slot, safely inside the horizon."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now debe tener zona horaria")
    now = now.astimezone(timezone.utc)
    start = now.replace(
        minute=(now.minute // 30) * 30,
        second=0,
        microsecond=0,
    ) + timedelta(minutes=30)
    if start.hour < 9:
        start = start.replace(hour=9, minute=0)
    elif start.hour >= 19:
        start = (start + timedelta(days=1)).replace(hour=9, minute=0)
    start += timedelta(days=days)
    return start, start + timedelta(minutes=30)


def as_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def hold_payload(start: datetime, end: datetime, *, seat_id: int = 1) -> dict:
    return {"seat_id": seat_id, "start_at": as_z(start), "end_at": as_z(end)}

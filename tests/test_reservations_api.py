from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from conftest import hold_payload, next_slot


def _db_connect(client: TestClient):
    """Open a dict-row connection scoped to this test's PostgreSQL schema."""
    return psycopg.connect(
        os.environ["TEST_DATABASE_URL"],
        options=f"-c search_path={client.test_schema}",
        row_factory=dict_row,
    )


def _expire_reservation(client: TestClient, reservation_id: str) -> None:
    expired = datetime.now(timezone.utc) - timedelta(seconds=1)
    with _db_connect(client) as connection:
        connection.execute(
            "UPDATE reservations SET expires_at = %s WHERE id = %s",
            (expired, reservation_id),
        )


def _create_owner_holds(client: TestClient, count: int = 3) -> list[dict]:
    """Create non-overlapping future holds under one client's owner cookie."""
    holds = []
    for day_offset in range(count):
        start, end = next_slot(days=day_offset)
        response = client.post("/api/holds", json=hold_payload(start, end))
        assert response.status_code == 201, response.text
        holds.append(response.json()["reservation"])
    return holds


def test_next_slot_before_opening_uses_0900_utc():
    now = datetime(2026, 6, 15, 8, 10, tzinfo=timezone.utc)
    start, end = next_slot(now=now)

    assert start == datetime(2026, 6, 15, 9, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 6, 15, 9, 30, tzinfo=timezone.utc)


def test_owner_can_have_at_most_three_active_holds(client):
    _create_owner_holds(client, count=3)
    fourth_start, fourth_end = next_slot(days=3)

    fourth = client.post(
        "/api/holds", json=hold_payload(fourth_start, fourth_end)
    )

    assert fourth.status_code == 429


@pytest.mark.parametrize("release_action", ["confirm", "cancel", "expire"])
def test_confirm_cancel_or_expire_frees_owner_hold_capacity(client, release_action):
    holds = _create_owner_holds(client, count=3)
    target = holds[0]
    reservation_id = target["id"]

    if release_action == "confirm":
        response = client.post(f"/api/reservations/{reservation_id}/confirm")
        assert response.status_code == 200
        assert response.json()["reservation"]["status"] == "confirmed"
    elif release_action == "cancel":
        response = client.delete(f"/api/reservations/{reservation_id}")
        assert response.status_code == 204
    else:
        _expire_reservation(client, reservation_id)

    fourth_start, fourth_end = next_slot(days=3)
    fourth = client.post(
        "/api/holds", json=hold_payload(fourth_start, fourth_end)
    )
    assert fourth.status_code == 201, fourth.text


def test_concurrent_requests_from_same_owner_never_exceed_three_active_holds(client):
    # Establish one owner cookie before distributing it to concurrent clients.
    today = datetime.now(timezone.utc).date().isoformat()
    client.get(f"/api/availability?date={today}")
    owner_token = client.cookies.get("azapata_owner")
    assert owner_token

    start_dates = [next_slot(days=offset) for offset in range(4)]
    contenders = [TestClient(client.app) for _ in range(4)]
    for contender in contenders:
        contender.cookies.set("azapata_owner", owner_token)

    barrier = Barrier(len(contenders))

    def attempt(index: int):
        start, end = start_dates[index]
        barrier.wait(timeout=5)
        response = contenders[index].post(
            "/api/holds", json=hold_payload(start, end)
        )
        return response.status_code, response.json()

    try:
        with ThreadPoolExecutor(max_workers=len(contenders)) as pool:
            futures = [pool.submit(attempt, index) for index in range(len(contenders))]
            outcomes = [future.result(timeout=15) for future in futures]
    finally:
        for contender in contenders:
            contender.close()

    assert sorted(status for status, _ in outcomes) == [201, 201, 201, 429]
    with _db_connect(client) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM reservations "
            "WHERE owner_token = %s AND status = 'held'",
            (owner_token,),
        ).fetchone()["count"]
    assert count == 3


def test_hold_is_visible_as_temporarily_blocked_and_owner_is_identified(client):
    start, end = next_slot()
    requested_at = datetime.now(timezone.utc)
    response = client.post("/api/holds", json=hold_payload(start, end))
    received_at = datetime.now(timezone.utc)

    assert response.status_code == 201
    held = response.json()["reservation"]
    assert held["status"] == "held"
    assert held["seat_id"] == 1
    assert held["is_mine"] is True
    assert held["expires_at"]
    expires_at = datetime.fromisoformat(held["expires_at"].replace("Z", "+00:00"))
    assert timedelta(seconds=175) <= expires_at - requested_at <= timedelta(seconds=185)
    assert expires_at > received_at
    assert "httponly" in response.headers["set-cookie"].lower()

    same_owner = client.get(f"/api/availability?date={start.date().isoformat()}")
    assert same_owner.status_code == 200
    own_reservation = next(
        item for item in same_owner.json()["reservations"] if item["id"] == held["id"]
    )
    assert own_reservation["is_mine"] is True

    other_user = TestClient(client.app)
    try:
        other_day = other_user.get(f"/api/availability?date={start.date().isoformat()}")
        assert other_day.status_code == 200
        shared_reservation = next(
            item for item in other_day.json()["reservations"] if item["id"] == held["id"]
        )
        assert shared_reservation["status"] == "held"
        assert shared_reservation["is_mine"] is False

        conflict = other_user.post("/api/holds", json=hold_payload(start, end))
        assert conflict.status_code == 409
        assert "reserv" in conflict.json()["detail"].lower() or "reten" in conflict.json()["detail"].lower()
    finally:
        other_user.close()


def test_hold_expiration_uses_database_clock_when_process_clock_is_offset(
    client, monkeypatch
):
    import app.services as services

    # Keep slot validation safely in the past relative to the selected future
    # slot, while making a process-clock-based TTL visibly wrong by one hour.
    monkeypatch.setattr(
        services,
        "utc_now",
        lambda: datetime.now(timezone.utc) - timedelta(hours=1),
    )
    start, end = next_slot()
    with _db_connect(client) as connection:
        database_now = connection.execute(
            "SELECT clock_timestamp() AS now"
        ).fetchone()["now"]

    response = client.post("/api/holds", json=hold_payload(start, end))

    assert response.status_code == 201, response.text
    expiration = datetime.fromisoformat(
        response.json()["reservation"]["expires_at"].replace("Z", "+00:00")
    )
    assert database_now + timedelta(seconds=175) <= expiration
    assert expiration <= database_now + timedelta(seconds=185)


def test_expired_hold_cannot_be_confirmed_and_slot_is_fully_released(client):
    start, end = next_slot()
    created = client.post("/api/holds", json=hold_payload(start, end))
    assert created.status_code == 201
    reservation_id = created.json()["reservation"]["id"]

    _expire_reservation(client, reservation_id)
    confirmation = client.post(f"/api/reservations/{reservation_id}/confirm")
    assert confirmation.status_code in (404, 409)

    with _db_connect(client) as connection:
        row = connection.execute(
            "SELECT status FROM reservations WHERE id = %s", (reservation_id,)
        ).fetchone()
    assert row is None, "expiración debe borrar el hold completo, no dejarlo a medias"

    reclaimed = client.post("/api/holds", json=hold_payload(start, end))
    assert reclaimed.status_code == 201
    assert reclaimed.json()["reservation"]["status"] == "held"


def test_confirmation_is_persistent_and_blocks_the_same_slot(client, monkeypatch):
    start, end = next_slot()
    created = client.post("/api/holds", json=hold_payload(start, end))
    assert created.status_code == 201
    reservation_id = created.json()["reservation"]["id"]

    confirmed = client.post(f"/api/reservations/{reservation_id}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["reservation"]["status"] == "confirmed"

    # Advance the service clock past the original hold TTL. Confirmed rows have
    # expires_at=NULL, so do not mutate the row into a state rejected by the DB
    # CHECK constraint merely to exercise expiry cleanup.
    import app.services as services

    advanced_now = datetime.now(timezone.utc) + timedelta(minutes=4)
    real_database_now = services.database_now
    monkeypatch.setattr(
        services, "database_now", lambda connection: advanced_now
    )
    day = client.get(f"/api/availability?date={start.date().isoformat()}")
    assert day.status_code == 200
    persisted = next(
        item for item in day.json()["reservations"] if item["id"] == reservation_id
    )
    assert persisted["status"] == "confirmed"

    # Restore the real DB clock before the competing request. Its slot may be
    # only a few minutes away near a calendar boundary.
    monkeypatch.setattr(services, "database_now", real_database_now)
    competing = client.post("/api/holds", json=hold_payload(start, end))
    assert competing.status_code == 409


def test_only_reservation_owner_can_confirm_or_cancel_and_owner_can_release_hold(client):
    start, end = next_slot()
    created = client.post("/api/holds", json=hold_payload(start, end))
    assert created.status_code == 201
    reservation_id = created.json()["reservation"]["id"]

    other_user = TestClient(client.app)
    try:
        denied_confirm = other_user.post(f"/api/reservations/{reservation_id}/confirm")
        denied_cancel = other_user.delete(f"/api/reservations/{reservation_id}")
        assert denied_confirm.status_code == 404
        assert denied_cancel.status_code == 404
    finally:
        other_user.close()

    still_held = client.post("/api/holds", json=hold_payload(start, end))
    assert still_held.status_code == 409

    cancelled = client.delete(f"/api/reservations/{reservation_id}")
    assert cancelled.status_code == 204
    available_again = client.post("/api/holds", json=hold_payload(start, end))
    assert available_again.status_code == 201


def test_two_clients_racing_for_same_seat_have_exactly_one_winner(client):
    start, end = next_slot()
    second_client = TestClient(client.app)
    barrier = Barrier(2)

    def attempt(test_client: TestClient):
        barrier.wait(timeout=5)
        response = test_client.post("/api/holds", json=hold_payload(start, end))
        return response.status_code, response.json()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt, test_client) for test_client in (client, second_client)]
            outcomes = [future.result(timeout=15) for future in futures]
    finally:
        second_client.close()

    statuses = sorted(status for status, _ in outcomes)
    assert statuses == [201, 409]
    conflict = next(body for status, body in outcomes if status == 409)
    assert isinstance(conflict.get("detail"), str) and conflict["detail"]

    with _db_connect(client) as connection:
        rows = connection.execute(
            "SELECT COUNT(*) FROM reservations WHERE seat_id = 1 AND status = 'held'"
        ).fetchone()["count"]
    assert rows == 1


@pytest.mark.parametrize(
    "invalid_slot",
    [
        "past",
        "missing_timezone",
        "not_aligned",
        "outside_opening_hours",
        "crosses_utc_day",
        "too_far_ahead",
        "non_positive_duration",
    ],
)
def test_invalid_slots_are_rejected_without_creating_a_reservation(client, invalid_slot):
    future_start, future_end = next_slot(days=2)
    if invalid_slot == "past":
        start = datetime.now(timezone.utc) - timedelta(days=2)
        start = start.replace(minute=(start.minute // 30) * 30, second=0, microsecond=0)
        payload = hold_payload(start, start + timedelta(minutes=30))
    elif invalid_slot == "missing_timezone":
        payload = hold_payload(future_start, future_end)
        payload["start_at"] = future_start.replace(tzinfo=None).isoformat()
    elif invalid_slot == "not_aligned":
        payload = hold_payload(future_start + timedelta(minutes=10), future_end + timedelta(minutes=10))
    elif invalid_slot == "outside_opening_hours":
        start = future_start.replace(hour=8, minute=30)
        payload = hold_payload(start, start + timedelta(minutes=30))
    elif invalid_slot == "crosses_utc_day":
        day = future_start.replace(hour=23, minute=30)
        payload = hold_payload(day, day + timedelta(minutes=30))
    elif invalid_slot == "too_far_ahead":
        start = datetime.now(timezone.utc) + timedelta(days=61)
        start = start.replace(hour=10, minute=0, second=0, microsecond=0)
        payload = hold_payload(start, start + timedelta(minutes=30))
    else:
        payload = hold_payload(future_start, future_start)

    response = client.post("/api/holds", json=payload)
    assert response.status_code == 422
    with _db_connect(client) as connection:
        count = connection.execute("SELECT COUNT(*) FROM reservations").fetchone()["count"]
    assert count == 0


def test_sixty_minute_reservation_is_rejected(client):
    start, _ = next_slot(days=2)
    start = start.replace(hour=10, minute=0)
    response = client.post(
        "/api/holds",
        json=hold_payload(start, start + timedelta(minutes=60)),
    )

    assert response.status_code == 422
    with _db_connect(client) as connection:
        assert connection.execute("SELECT COUNT(*) FROM reservations").fetchone()["count"] == 0


@pytest.mark.parametrize("hour,minute", [(9, 0), (18, 30)])
def test_opening_and_closing_boundaries_are_valid(client, hour, minute):
    start, _ = next_slot(days=2)
    start = start.replace(hour=hour, minute=minute)
    response = client.post(
        "/api/holds",
        json=hold_payload(start, start + timedelta(minutes=30)),
    )
    assert response.status_code == 201


def test_timezone_offsets_are_normalized_to_utc(client):
    start, end = next_slot(days=2)
    offset = timezone(timedelta(hours=5, minutes=30))
    payload = {
        "seat_id": 1,
        "start_at": start.astimezone(offset).isoformat(),
        "end_at": end.astimezone(offset).isoformat(),
    }

    response = client.post("/api/holds", json=payload)
    assert response.status_code == 201
    reservation = response.json()["reservation"]
    assert reservation["start_at"].endswith("Z")
    assert datetime.fromisoformat(reservation["start_at"].replace("Z", "+00:00")) == start


def test_availability_rejects_invalid_calendar_date(client):
    response = client.get("/api/availability?date=not-a-date")
    assert response.status_code == 422


def test_availability_rejects_maximum_calendar_date(client):
    response = client.get("/api/availability?date=9999-12-31")
    assert response.status_code == 422


def test_homepage_renders_jinja_template_if_frontend_template_exists(client):
    from app.main import APP_DIR

    template = APP_DIR / "templates" / "index.html"
    if not template.exists():
        pytest.skip("Jinja2 index.html aún no está integrado en app/templates")

    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]

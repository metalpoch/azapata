"""Reservation rules for the Azapata demo.

PostgreSQL stores timestamps as timezone-aware values. Reservation mutations
share a transaction-scoped advisory lock so expiry, quota, overlap checks and
the write are serialized across application workers.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, TypeVar

from psycopg import IntegrityError

from .db.database import get_connection

HOLD_TTL = timedelta(seconds=180)
BOOKING_HORIZON = timedelta(days=60)
SLOT_MINUTES = 30
MAX_ACTIVE_HOLDS_PER_OWNER = 3
OPEN_TIME = time(9, 0)
CLOSE_TIME = time(19, 0)

T = TypeVar("T")


class ReservationError(Exception):
    """Expected business-rule failure, safe to turn into an HTTP response."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime) -> str:
    """Serialize an aware datetime to a lexically sortable canonical UTC form."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware datetime is required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_utc_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value or len(value) > 64:
        raise ReservationError(422, f"{field} debe ser una fecha ISO-8601 con zona horaria.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ReservationError(422, f"{field} debe ser una fecha ISO-8601 válida.") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ReservationError(422, f"{field} debe incluir zona horaria.")
    return parsed.astimezone(timezone.utc)


def _open_connection():
    """Open a PostgreSQL connection configured with dict rows."""
    return get_connection()


def database_now(connection) -> datetime:
    """Return PostgreSQL's wall clock for consistent decisions across workers.

    Kept as a small helper so QA can replace it when exercising hold expiry
    without depending on application-worker clocks or sleeping in real time.
    """
    row = connection.execute("SELECT clock_timestamp() AS now").fetchone()
    return row["now"]


def _expire_holds(
    connection,
    now: datetime,
    preserve_id: str | None = None,
    preserve_owner_token: str | None = None,
) -> int:
    if preserve_id is not None and preserve_owner_token is not None:
        cursor = connection.execute(
            """DELETE FROM reservations
               WHERE status = 'held' AND expires_at <= %s
                  AND (id <> %s OR owner_token <> %s)""",
            (now, preserve_id, preserve_owner_token),
        )
        return max(cursor.rowcount, 0)
    cursor = connection.execute(
        "DELETE FROM reservations WHERE status = 'held' AND expires_at <= %s",
        (now,),
    )
    return max(cursor.rowcount, 0)


def _write(
    operation: Callable[[Any, datetime], T],
    preserve_expired_id: str | None = None,
    preserve_expired_owner: str | None = None,
) -> T:
    """Run an operation atomically, including expiry cleanup, across workers."""
    connection = _open_connection()
    try:
        # psycopg starts a READ COMMITTED transaction on the first statement;
        # this xact lock serializes all app-level reservation decisions.
        connection.execute("SELECT pg_advisory_xact_lock(60162026)")
        # Sample the database clock only after acquiring the shared lock. The
        # lock may have waited, and worker clocks are not a safe expiry source.
        now = database_now(connection)
        _expire_holds(connection, now, preserve_expired_id, preserve_expired_owner)
        try:
            result = operation(connection, now)
        except ReservationError:
            # Expiration is independent of the requested operation and should
            # remain committed even when that operation conflicts or is denied.
            connection.commit()
            raise
        except IntegrityError as exc:
            # A database uniqueness constraint is the final concurrency guard.
            # Roll back the aborted PostgreSQL transaction before surfacing a
            # domain-level conflict; expiry cleanup may be retried next request.
            connection.rollback()
            if exc.sqlstate == "23505":
                raise ReservationError(409, "Ese asiento ya está reservado o retenido en ese horario.") from exc
            raise
        connection.commit()
        return result
    except Exception:
        # Safe when the transaction already committed or was rolled back.
        connection.rollback()
        raise
    finally:
        connection.close()


def _reservation_dict(row) -> dict[str, Any]:
    def frontend_timestamp(value):
        if value is None:
            return None
        # Keep the existing API contract (canonical ISO-8601 ending in Z)
        # while the PostgreSQL driver supplies native aware datetimes.
        if isinstance(value, datetime):
            return iso_utc(value)
        return value

    return {
        "id": row["id"],
        "seat_id": row["seat_id"],
        "start_at": frontend_timestamp(row["start_at"]),
        "end_at": frontend_timestamp(row["end_at"]),
        "status": row["status"],
        "expires_at": frontend_timestamp(row["expires_at"]),
    }


def _validate_slot(
    start_value: Any, end_value: Any, now: datetime | None
) -> tuple[datetime, datetime]:
    start = parse_utc_datetime(start_value, "start_at")
    end = parse_utc_datetime(end_value, "end_at")
    if end <= start:
        raise ReservationError(422, "end_at debe ser posterior a start_at.")
    if end - start != timedelta(minutes=SLOT_MINUTES):
        raise ReservationError(422, "Cada reserva debe durar exactamente 30 minutos.")
    if start.date() != end.date():
        raise ReservationError(422, "La reserva debe quedar dentro de un mismo día UTC.")
    if start.second or start.microsecond or end.second or end.microsecond:
        raise ReservationError(422, "Las franjas deben empezar y terminar en punto o a y media.")
    if start.minute % SLOT_MINUTES or end.minute % SLOT_MINUTES:
        raise ReservationError(422, "Las franjas deben alinearse a intervalos de 30 minutos.")
    if start.time() < OPEN_TIME or end.time() > CLOSE_TIME:
        raise ReservationError(422, "El horario disponible es de 09:00 a 19:00 UTC.")
    if now is not None:
        if start <= now:
            raise ReservationError(422, "No se pueden reservar horarios pasados.")
        if start > now + BOOKING_HORIZON:
            raise ReservationError(422, "Solo se puede reservar con hasta 60 días de anticipación.")
    return start, end


def _validate_reservation_id(reservation_id: str) -> str:
    try:
        return str(uuid.UUID(reservation_id))
    except (ValueError, AttributeError, TypeError):
        raise ReservationError(404, "Reserva no encontrada.") from None


def availability(day: date, owner_token: str) -> dict[str, list[dict[str, Any]]]:
    """Return seats and non-expired reservations intersecting a UTC calendar day."""
    now = utc_now()
    if day < now.date() or day > (now + BOOKING_HORIZON).date():
        raise ReservationError(422, "La fecha debe estar entre hoy y los próximos 60 días UTC.")
    day_start = datetime.combine(day, time.min, tzinfo=timezone.utc)
    day_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=timezone.utc)

    def read(connection, now):
        seats = connection.execute("SELECT id, name FROM seats ORDER BY id").fetchall()
        rows = connection.execute(
            """SELECT id, seat_id, start_at, end_at, status, expires_at, owner_token
               FROM reservations
               WHERE start_at < %s AND end_at > %s
                  AND (status = 'confirmed' OR (status = 'held' AND expires_at > %s))
               ORDER BY start_at, seat_id""",
            (day_end, day_start, now),
        ).fetchall()
        reservations = []
        for row in rows:
            item = _reservation_dict(row)
            item["is_mine"] = row["owner_token"] == owner_token
            reservations.append(item)
        return {
            "seats": [{"id": row["id"], "name": row["name"]} for row in seats],
            "reservations": reservations,
        }

    return _write(read)


def create_hold(seat_id: int, start_value: Any, end_value: Any, owner_token: str) -> dict[str, Any]:
    """Atomically claim a seat for 180 seconds if no active overlap exists."""
    if isinstance(seat_id, bool) or not isinstance(seat_id, int) or seat_id < 1:
        raise ReservationError(422, "seat_id debe ser un entero positivo.")
    # Validate immutable slot structure up front; moving time bounds are
    # checked again against PostgreSQL's clock inside the advisory lock.
    _validate_slot(start_value, end_value, None)
    reservation_id = str(uuid.uuid4())

    def insert(connection, _locked_now):
        # Recheck the moving time bounds after acquiring the write lock; a
        # request may have waited behind another reservation transaction.
        locked_start, locked_end = _validate_slot(start_value, end_value, _locked_now)
        active_holds = connection.execute(
            """SELECT COUNT(*) AS count FROM reservations
               WHERE owner_token = %s AND status = 'held' AND expires_at > %s""",
            (owner_token, _locked_now),
        ).fetchone()["count"]
        if active_holds >= MAX_ACTIVE_HOLDS_PER_OWNER:
            raise ReservationError(429, "Ya tienes 3 retenciones activas. Confirma o cancela una antes de continuar.")
        seat = connection.execute("SELECT id FROM seats WHERE id = %s", (seat_id,)).fetchone()
        if seat is None:
            raise ReservationError(404, "El asiento solicitado no existe.")
        overlap = connection.execute(
            """SELECT 1 FROM reservations
               WHERE seat_id = %s AND start_at < %s AND end_at > %s
                  AND (status = 'confirmed' OR (status = 'held' AND expires_at > %s))
               LIMIT 1""",
            (seat_id, locked_end, locked_start, _locked_now),
        ).fetchone()
        if overlap:
            raise ReservationError(409, "Ese asiento ya está reservado o retenido en ese horario.")
        expires_at = _locked_now + HOLD_TTL
        connection.execute(
            """INSERT INTO reservations
               (id, seat_id, start_at, end_at, status, expires_at, owner_token, created_at)
                VALUES (%s, %s, %s, %s, 'held', %s, %s, %s)""",
            (reservation_id, seat_id, locked_start, locked_end, expires_at, owner_token, _locked_now),
        )
        row = connection.execute(
            "SELECT id, seat_id, start_at, end_at, status, expires_at FROM reservations WHERE id = %s",
            (reservation_id,),
        ).fetchone()
        reservation = _reservation_dict(row)
        reservation["is_mine"] = True
        return reservation

    return _write(insert)


def confirm_reservation(reservation_id: str, owner_token: str) -> dict[str, Any]:
    """Confirm the owner's active hold; this MVP does not process real payments."""
    normalized_id = _validate_reservation_id(reservation_id)

    def confirm(connection, now):
        row = connection.execute(
            "SELECT id, seat_id, start_at, end_at, status, expires_at, owner_token FROM reservations WHERE id = %s",
            (normalized_id,),
        ).fetchone()
        if row is None or row["owner_token"] != owner_token:
            raise ReservationError(404, "Reserva no encontrada.")
        if row["status"] == "confirmed":
            reservation = _reservation_dict(row)
            reservation["is_mine"] = True
            return reservation
        if row["status"] != "held" or row["expires_at"] <= now:
            connection.execute("DELETE FROM reservations WHERE id = %s", (normalized_id,))
            raise ReservationError(409, "La retención expiró; vuelve a elegir una franja.")
        connection.execute(
            "UPDATE reservations SET status = 'confirmed', expires_at = NULL WHERE id = %s AND status = 'held'",
            (normalized_id,),
        )
        updated = connection.execute(
            "SELECT id, seat_id, start_at, end_at, status, expires_at, owner_token FROM reservations WHERE id = %s",
            (normalized_id,),
        ).fetchone()
        reservation = _reservation_dict(updated)
        reservation["is_mine"] = updated["owner_token"] == owner_token
        return reservation

    return _write(confirm, preserve_expired_id=normalized_id, preserve_expired_owner=owner_token)


def cancel_reservation(reservation_id: str, owner_token: str) -> None:
    """Release an owner's held or confirmed reservation."""
    normalized_id = _validate_reservation_id(reservation_id)

    def cancel(connection, _now):
        row = connection.execute(
            "SELECT owner_token FROM reservations WHERE id = %s", (normalized_id,)
        ).fetchone()
        if row is None or row["owner_token"] != owner_token:
            raise ReservationError(404, "Reserva no encontrada.")
        connection.execute("DELETE FROM reservations WHERE id = %s", (normalized_id,))

    _write(cancel)


def clean_expired_holds() -> int:
    """Persist expiration cleanup; safe to invoke from every worker."""
    return _write(lambda connection, now: _expire_holds(connection, now))

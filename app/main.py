"""FastAPI entry point for the Azapata seat-reservation MVP."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from .chat import ChatRequest, complete_chat
from .db.database import init_db
from .services import (
    ReservationError,
    availability,
    cancel_reservation,
    confirm_reservation,
    create_hold,
    iso_utc,
    utc_now,
)

logger = logging.getLogger(__name__)
APP_DIR = Path(__file__).resolve().parent
COOKIE_NAME = "azapata_owner"
COOKIE_MAX_AGE = 365 * 24 * 60 * 60


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Load local environment configuration, then initialize PostgreSQL."""
    load_dotenv(override=False)
    init_db()
    yield


app = FastAPI(title="Azapata", version="0.1.0", lifespan=lifespan)
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
app.mount(
    "/static",
    StaticFiles(directory=str(APP_DIR / "static"), check_dir=False),
    name="static",
)


class HoldRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seat_id: StrictInt
    start_at: StrictStr = Field(min_length=1, max_length=64)
    end_at: StrictStr = Field(min_length=1, max_length=64)


def _get_owner_token(request: Request, response: Response) -> str:
    token = request.cookies.get(COOKIE_NAME, "")
    try:
        token = str(uuid.UUID(token))
    except (ValueError, AttributeError, TypeError):
        token = str(uuid.uuid4())
        response.set_cookie(
            key=COOKIE_NAME,
            value=token,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            path="/",
        )
    return token


def _check_same_origin(request: Request) -> None:
    """Reject cross-origin browser mutations when an Origin header is present."""
    origin = request.headers.get("origin")
    if origin is None:
        return
    try:
        parsed = urlsplit(origin)
        request_host = request.headers.get("host", "")
        current = urlsplit(f"{request.url.scheme}://{request_host}")
        if (
            parsed.scheme.lower() not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or not current.hostname
            or parsed.scheme.lower() != current.scheme.lower()
        ):
            raise ValueError("invalid origin")
        origin_port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        current_port = current.port or (443 if current.scheme.lower() == "https" else 80)
        if parsed.hostname.lower() != current.hostname.lower() or origin_port != current_port:
            raise ValueError("origin mismatch")
    except (ValueError, TypeError):
        raise HTTPException(status_code=403, detail="La solicitud debe provenir de este mismo origen.") from None


def _raise_service_error(error: ReservationError) -> None:
    raise HTTPException(status_code=error.status_code, detail=error.message) from None


@app.get("/", include_in_schema=False)
async def index(request: Request):
    """Serve Federico's Jinja2 calendar page without exposing backend state."""
    return templates.TemplateResponse(request=request, name="index.html", context={})


def _availability_payload(day: date, owner_token: str):
    try:
        return availability(day, owner_token)
    except ReservationError as exc:
        _raise_service_error(exc)


@app.get("/api/availability")
def get_availability_for_day(
    request: Request,
    response: Response,
    date: date,
):
    """List seats and reservations overlapping one UTC calendar day."""
    response.headers["Cache-Control"] = "no-store"
    owner_token = _get_owner_token(request, response)
    return _availability_payload(date, owner_token)


@app.post("/api/holds", status_code=201)
def post_hold(payload: HoldRequest, request: Request, response: Response):
    """Create a 180-second seat hold; overlapping holds conflict atomically."""
    _check_same_origin(request)
    response.headers["Cache-Control"] = "no-store"
    owner_token = _get_owner_token(request, response)
    try:
        return {"reservation": create_hold(payload.seat_id, payload.start_at, payload.end_at, owner_token)}
    except ReservationError as exc:
        _raise_service_error(exc)


@app.post("/api/reservations/{reservation_id}/confirm")
def post_confirm(reservation_id: str, request: Request, response: Response):
    """Confirm an owned hold for demo purposes; no payment is collected."""
    _check_same_origin(request)
    response.headers["Cache-Control"] = "no-store"
    owner_token = _get_owner_token(request, response)
    try:
        return {"reservation": confirm_reservation(reservation_id, owner_token)}
    except ReservationError as exc:
        _raise_service_error(exc)


@app.delete("/api/reservations/{reservation_id}", status_code=204)
def delete_reservation(reservation_id: str, request: Request, response: Response):
    """Release an owned hold or confirmed reservation."""
    _check_same_origin(request)
    owner_token = _get_owner_token(request, response)
    try:
        cancel_reservation(reservation_id, owner_token)
    except ReservationError as exc:
        _raise_service_error(exc)
    return Response(status_code=204)


@app.get("/api/events")
async def events(request: Request):
    """Stream availability invalidations every ~2 seconds, including across workers."""
    async def stream():
        while not await request.is_disconnected():
            try:
                payload = json.dumps({"at": iso_utc(utc_now())}, separators=(",", ":"))
                yield f"event: availability\ndata: {payload}\n\n"
            except asyncio.CancelledError:
                raise
            except Exception:
                # Do not send DB paths, SQL, or exception details over SSE.
                logger.exception("SSE availability refresh failed")
                yield "event: availability\ndata: {}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat")
async def post_chat(payload: ChatRequest, request: Request):
    """Return a schema-validated navigation answer from the server-side chat model."""
    _check_same_origin(request)
    return await complete_chat(payload)

"""Lab 5 Exam Scheduler: request tracing, retryable downstream calls and idempotent POST /exams."""
import asyncio
import hashlib
import json
import os
import re
import socket
import time
import uuid
from datetime import date

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from messaging import publish_exam_scheduled

ROOM_BOOKING_URL = os.getenv("ROOM_BOOKING_URL", "http://booking:8001").rstrip("/")
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "3"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
BACKOFF_BASE_SECONDS = float(os.getenv("BACKOFF_BASE_SECONDS", "0.1"))
LOSE_FIRST_REPLY = os.getenv("LOSE_FIRST_REPLY", "0") == "1"
LOSS_DELAY_SECONDS = float(os.getenv("LOSS_DELAY_SECONDS", "3"))
app = FastAPI(title="Lab 5 Exam Scheduler")

# In-memory stores are deliberate for this lab. Keep both services running between batch runs.
idempotency_records: dict[str, dict] = {}
idempotency_lock = asyncio.Lock()
seen_reply_request_ids: set[str] = set()


def log(**data):
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "service": "exam-scheduler", **data}
    line = json.dumps(entry, ensure_ascii=False)
    filename = os.getenv("LOG_FILE")
    if filename:
        with open(filename, "a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    else:
        print(line, flush=True)


@app.middleware("http")
async def observe(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = rid
    start = time.perf_counter()
    response = await call_next(request)

    # Process the exam request first, then hold the first response. The client times out,
    # while the saved idempotency answer remains available to the retry.
    if (LOSE_FIRST_REPLY and request.method == "POST" and request.url.path == "/exams"
            and rid not in seen_reply_request_ids):
        seen_reply_request_ids.add(rid)
        log(event="reply_loss_injected", request_id=rid, delay_seconds=LOSS_DELAY_SECONDS)
        await asyncio.sleep(LOSS_DELAY_SECONDS)

    response.headers["X-Request-ID"] = rid
    log(event="request", request_id=rid, method=request.method, path=request.url.path,
        status_code=response.status_code,
        duration_ms=round((time.perf_counter() - start) * 1000, 2))
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={
        "error": "validation_error", "message": "Request validation failed",
        "request_id": getattr(request.state, "request_id", "unknown"),
        "details": [{"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
                    for item in exc.errors()]
    })


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, dict):
        code = detail.get("error", "request_error")
        message = detail.get("message", "Request failed")
        details = detail.get("details", [])
    else:
        code, message, details = "request_error", str(detail), []
    return JSONResponse(status_code=exc.status_code, content={
        "error": code, "message": message,
        "request_id": getattr(request.state, "request_id", "unknown"), "details": details
    }, headers=exc.headers)


class ExamRequest(BaseModel):
    exam_id: str = Field(pattern=r"^EXAM-[0-9]{3}$")
    course_code: str = Field(pattern=r"^[A-Z]{4}[0-9]{4}$")
    day: date
    start_hour: int = Field(ge=8, le=20)
    end_hour: int = Field(ge=8, le=20)
    students_count: int = Field(ge=1, le=500)

    @model_validator(mode="after")
    def validate_exam(self):
        problems = []
        if self.day < date.today():
            problems.append("day cannot be in the past")
        if self.end_hour <= self.start_hour:
            problems.append("end_hour must be greater than start_hour")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def fingerprint(exam: ExamRequest) -> str:
    canonical = json.dumps(exam.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def call_booking(method: str, path: str, request_id: str, **kwargs) -> httpx.Response:
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["X-Request-ID"] = request_id
    last_error = None
    for attempt in range(1, MAX_RETRIES + 2):
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                response = await client.request(method, f"{ROOM_BOOKING_URL}{path}",
                                                headers=headers, **kwargs)
            if response.status_code < 500:
                return response
            last_error = f"HTTP {response.status_code}"
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            last_error = type(exc).__name__
        if attempt <= MAX_RETRIES:
            log(event="downstream_retry", request_id=request_id, attempt=attempt,
                next_attempt=attempt + 1, reason=last_error, path=path)
            await asyncio.sleep(min(1.0, BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))))
    raise HTTPException(502, {
        "error": "upstream_failure", "message": f"Room Booking failed after retries: {last_error}",
        "details": [{"field": "room_booking", "message": str(last_error)}]
    })


async def book_exam(exam: ExamRequest, request_id: str) -> tuple[int, dict]:
    booking_id = f"exam-{exam.exam_id}"

    # Check the stable booking ID first, before searching for another free room. This also
    # protects repeats that arrive with a fresh key after a client restart.
    existing = await call_booking("GET", f"/bookings/{booking_id}", request_id)
    if existing.status_code == 200:
        booking = existing.json()
        room_response = await call_booking("GET", f"/rooms/{booking['room_id']}", request_id)
        room = room_response.json()
        same_operation = (
            booking["date"] == exam.day.isoformat()
            and booking["start_hour"] == exam.start_hour
            and booking["end_hour"] == exam.end_hour
            and booking["purpose"] == f"Exam {exam.course_code}"
            and room["capacity"] >= exam.students_count
        )
        if not same_operation:
            raise HTTPException(422, {
                "error": "exam_id_conflict",
                "message": "This exam ID already has a booking with different details",
                "details": [{"field": "exam_id", "message": "Use a new exam ID for a different exam"}]
            })
        return 200, {"exam_id": exam.exam_id, "course_code": exam.course_code,
                     "room": room, "booking": booking}
    if existing.status_code != 404:
        raise HTTPException(502, "Unexpected Room Booking response while checking existing booking")

    rooms_response = await call_booking("GET", "/rooms", request_id)
    rooms = sorted(rooms_response.json(), key=lambda item: item["capacity"])
    for room in rooms:
        if room["capacity"] < exam.students_count:
            continue
        response = await call_booking("GET", f"/rooms/{room['id']}/bookings", request_id)
        has_conflict = any(
            item["date"] == exam.day.isoformat()
            and exam.start_hour < item["end_hour"]
            and item["start_hour"] < exam.end_hour
            for item in response.json()
        )
        if not has_conflict:
            chosen_room = room
            break
    else:
        raise HTTPException(409, "No suitable room is available")

    saved = await call_booking("PUT", f"/bookings/{booking_id}", request_id, json={
        "room_id": chosen_room["id"], "date": exam.day.isoformat(),
        "start_hour": exam.start_hour, "end_hour": exam.end_hour,
        "purpose": f"Exam {exam.course_code}"
    })
    if saved.status_code == 409:
        raise HTTPException(409, "Room became unavailable while scheduling")
    if saved.status_code not in (200, 201):
        raise HTTPException(502, "Unexpected Room Booking response while creating booking")
    return 201, {"exam_id": exam.exam_id, "course_code": exam.course_code,
                 "room": chosen_room, "booking": saved.json()}


async def publish_scheduled_exam(exam: ExamRequest, result: dict) -> None:
    """Publish after booking; broker outages are logged and never undo the booking."""
    event = {
        **exam.model_dump(mode="json"),
        "room_id": result["room"]["id"],
        "room_capacity": result["room"]["capacity"],
        "booking_id": result["booking"]["id"],
    }
    try:
        message_id = await asyncio.to_thread(publish_exam_scheduled, event)
        log(event="exam_event_published", exam_id=exam.exam_id,
            message_id=message_id, routing_key="exam.scheduled")
    except Exception as error:
        log(level="ERROR", event="exam_event_publish_failed", exam_id=exam.exam_id,
            error=type(error).__name__, message=str(error))


@app.get("/health")
@app.get("/health/live")
async def live():
    """Liveness is independent of dependencies; Docker should not restart for their outage."""
    return {"status": "ok", "container": socket.gethostname()}


@app.get("/health/ready")
async def ready():
    """Ready to accept exam requests when the Room Booking dependency is reachable.

    RabbitMQ is deliberately not a readiness gate: Lab 6 requires successful bookings to
    remain successful when the broker is unavailable, with publication failure logged.
    """
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            response = await client.get(f"{ROOM_BOOKING_URL}/health/ready")
            response.raise_for_status()
        return {"status": "ready", "container": socket.gethostname(),
                "room_booking": response.json()}
    except httpx.HTTPError as error:
        raise HTTPException(503, {"error": "dependency_unavailable",
                                  "message": "Room Booking is not ready",
                                  "details": [{"dependency": "booking",
                                               "error": type(error).__name__}]})


@app.get("/config")
async def config():
    return {"room_booking_url": ROOM_BOOKING_URL, "request_timeout": REQUEST_TIMEOUT,
            "max_retries": MAX_RETRIES, "lose_first_reply": LOSE_FIRST_REPLY,
            "loss_delay_seconds": LOSS_DELAY_SECONDS}


@app.post("/exams")
async def create_exam(exam: ExamRequest, request: Request,
                      idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                                           min_length=8, max_length=128)):
    request_id = request.state.request_id
    if not idempotency_key:
        status, body = await book_exam(exam, request_id)
        if status in (200, 201):
            await publish_scheduled_exam(exam, body)
        return JSONResponse(status_code=status, content={**body, "request_id": request_id})

    async with idempotency_lock:
        body_fingerprint = fingerprint(exam)
        saved = idempotency_records.get(idempotency_key)
        if saved:
            if saved["fingerprint"] != body_fingerprint:
                raise HTTPException(422, {
                    "error": "idempotency_key_conflict",
                    "message": "This Idempotency-Key was already used with a different request body",
                    "details": [{"field": "Idempotency-Key",
                                 "message": "Use the original body or a new key"}]
                })
            log(event="idempotency_replay", request_id=request_id,
                idempotency_key=idempotency_key, exam_id=exam.exam_id)
            return JSONResponse(status_code=saved["status_code"],
                                content={**saved["body"], "request_id": request_id},
                                headers={"Idempotent-Replayed": "true"})

        status, result = await book_exam(exam, request_id)
        if status in (200, 201):
            await publish_scheduled_exam(exam, result)
        answer = {**result, "request_id": request_id}
        if status in (200, 201):
            idempotency_records[idempotency_key] = {
                "fingerprint": body_fingerprint, "status_code": status, "body": result
            }
        return JSONResponse(status_code=status, content=answer)


@app.get("/exams/{exam_id}")
async def show_exam(exam_id: str, request: Request):
    request_id = request.state.request_id
    booking_id = f"exam-{exam_id}"
    booking_response = await call_booking("GET", f"/bookings/{booking_id}", request_id)
    if booking_response.status_code == 404:
        raise HTTPException(404, f"No booking found for {exam_id}")
    if booking_response.status_code != 200:
        raise HTTPException(502, "Room Booking returned an unexpected response")
    booking = booking_response.json()
    room_response = await call_booking("GET", f"/rooms/{booking['room_id']}", request_id)
    return {"exam_id": exam_id, "booking": booking, "room": room_response.json(),
            "request_id": request_id}

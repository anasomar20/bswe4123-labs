"""Lab 5 Room Booking Service, adapted from this repository's Lab 4 service."""
import json
import os
import random
import socket
import time
import uuid
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

app = FastAPI(title="Lab 5 Room Booking Service")
rooms: dict[str, dict] = {}
bookings: dict[str, dict] = {}


def log(**data):
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "service": "room-booking", **data}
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
    rate = float(os.getenv("ROOM_BOOKING_FAILURE_RATE", "0"))
    if not request.url.path.startswith("/health") and random.random() < rate:
        response = JSONResponse(status_code=503, content={
            "error": "service_unavailable", "message": "Injected temporary failure",
            "request_id": rid, "details": []
        })
    else:
        response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    response.headers["X-Service-Instance"] = socket.gethostname()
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
    return JSONResponse(status_code=exc.status_code, content={
        "error": "request_error", "message": str(exc.detail),
        "request_id": getattr(request.state, "request_id", "unknown"), "details": []
    }, headers=exc.headers)


class RoomCreate(BaseModel):
    id: str = Field(pattern=r"^[A-Z][0-9]{3}$")
    building: str = Field(min_length=1)
    capacity: int = Field(gt=0, le=500)


class BookingCreate(BaseModel):
    room_id: str
    date: date
    start_hour: int = Field(ge=8, le=20)
    end_hour: int = Field(ge=8, le=20)
    purpose: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_booking(self):
        problems = []
        if self.end_hour <= self.start_hour:
            problems.append("end_hour must be greater than start_hour")
        if self.date < date.today():
            problems.append("date cannot be in the past")
        if problems:
            raise ValueError("; ".join(problems))
        return self


@app.get("/health")
@app.get("/health/live")
def live():
    """Liveness: the process and HTTP event loop are responding."""
    return {"status": "ok", "container": socket.gethostname()}


@app.get("/health/ready")
def ready():
    """Readiness: this in-memory service is ready as soon as it is running."""
    return {"status": "ready", "container": socket.gethostname(),
            "rooms": len(rooms), "bookings": len(bookings)}


@app.get("/rooms")
def list_rooms():
    return sorted(rooms.values(), key=lambda item: item["id"])


@app.post("/rooms", status_code=201)
def create_room(room: RoomCreate):
    if room.id in rooms:
        raise HTTPException(409, "Room already exists")
    rooms[room.id] = room.model_dump()
    return rooms[room.id]


@app.get("/rooms/{room_id}")
def get_room(room_id: str):
    if room_id not in rooms:
        raise HTTPException(404, "Room not found")
    return rooms[room_id]


@app.get("/bookings")
def list_bookings():
    """Audit endpoint: booking IDs are unique keys in the backing store."""
    return list(bookings.values())


@app.put("/bookings/{booking_id}")
def save_booking(booking_id: str, booking: BookingCreate, response: Response):
    if booking.room_id not in rooms:
        raise HTTPException(404, "Room not found")
    payload = booking.model_dump(mode="json")
    for existing_id, old in bookings.items():
        if existing_id == booking_id:
            continue
        overlap = booking.start_hour < old["end_hour"] and old["start_hour"] < booking.end_hour
        if old["room_id"] == booking.room_id and old["date"] == payload["date"] and overlap:
            raise HTTPException(409, "Room is already booked during this time")
    is_new = booking_id not in bookings
    bookings[booking_id] = {"id": booking_id, **payload}
    response.status_code = 201 if is_new else 200
    return bookings[booking_id]


@app.get("/bookings/{booking_id}")
def get_booking(booking_id: str):
    if booking_id not in bookings:
        raise HTTPException(404, "Booking not found")
    return bookings[booking_id]


@app.get("/rooms/{room_id}/bookings")
def room_bookings(room_id: str):
    if room_id not in rooms:
        raise HTTPException(404, "Room not found")
    return [item for item in bookings.values() if item["room_id"] == room_id]

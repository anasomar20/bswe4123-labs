import json, os, random, time, uuid
from datetime import date
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

app = FastAPI(title="Campus Room Booking Service")
rooms, bookings = {}, {}

def log(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)

@app.middleware("http")
async def observe(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = rid
    start = time.perf_counter()
    rate = float(os.getenv("ROOM_BOOKING_FAILURE_RATE", "0"))
    if request.url.path != "/health" and random.random() < rate:
        response = JSONResponse(status_code=503, content={"error":"service_unavailable","message":"Injected temporary failure","request_id":rid,"details":[]})
    else:
        response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    log(service="room-booking", event="request", request_id=rid, method=request.method,
        path=request.url.path, status_code=response.status_code,
        duration_ms=round((time.perf_counter()-start)*1000, 2))
    return response

@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse(status_code=422, content={"error":"validation_error","message":"Request validation failed",
        "request_id":getattr(request.state,"request_id","unknown"),
        "details":[{"field":".".join(map(str,e["loc"])),"message":e["msg"]} for e in exc.errors()]})

@app.exception_handler(HTTPException)
async def http_error(request, exc):
    return JSONResponse(status_code=exc.status_code, content={"error":"request_error",
        "message":exc.detail if isinstance(exc.detail,str) else "Request failed",
        "request_id":getattr(request.state,"request_id","unknown"),"details":[]}, headers=exc.headers)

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
    def valid_booking(self):
        if self.end_hour <= self.start_hour: raise ValueError("end_hour must be greater than start_hour")
        if self.date < date.today(): raise ValueError("date cannot be in the past")
        return self

@app.get("/health")
def health(): return {"status":"ok"}
@app.get("/rooms")
def get_rooms(): return list(rooms.values())
@app.post("/rooms", status_code=201)
def create_room(room: RoomCreate):
    if room.id in rooms: raise HTTPException(409, "Room already exists")
    rooms[room.id] = room.model_dump()
    return rooms[room.id]
@app.get("/rooms/{room_id}")
def get_room(room_id: str):
    if room_id not in rooms: raise HTTPException(404, "Room not found")
    return rooms[room_id]
@app.put("/bookings/{booking_id}")
def save_booking(booking_id: str, booking: BookingCreate, response: Response):
    if booking.room_id not in rooms: raise HTTPException(404, "Room not found")
    data = booking.model_dump(mode="json")
    for key, old in bookings.items():
        if key == booking_id: continue
        overlap = booking.start_hour < old["end_hour"] and old["start_hour"] < booking.end_hour
        if old["room_id"] == booking.room_id and old["date"] == data["date"] and overlap:
            raise HTTPException(409, "Room is already booked during this time")
    new = booking_id not in bookings
    bookings[booking_id] = {"id":booking_id, **data}
    response.status_code = 201 if new else 200
    return bookings[booking_id]
@app.get("/bookings/{booking_id}")
def get_booking(booking_id: str):
    if booking_id not in bookings: raise HTTPException(404, "Booking not found")
    return bookings[booking_id]
@app.get("/rooms/{room_id}/bookings")
def room_bookings(room_id: str):
    if room_id not in rooms: raise HTTPException(404, "Room not found")
    return [b for b in bookings.values() if b["room_id"] == room_id]
@app.delete("/bookings/{booking_id}", status_code=204)
def delete_booking(booking_id: str):
    if booking_id not in bookings: raise HTTPException(404, "Booking not found")
    del bookings[booking_id]
    return Response(status_code=204)

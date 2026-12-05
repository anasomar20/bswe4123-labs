import asyncio, json, os, re, time, uuid
from datetime import date
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

ROOM_BOOKING_URL=os.getenv("ROOM_BOOKING_URL","http://127.0.0.1:8001")
REQUEST_TIMEOUT=float(os.getenv("REQUEST_TIMEOUT","3"))
MAX_RETRIES=int(os.getenv("MAX_RETRIES","3"))
BACKOFF_BASE_SECONDS=float(os.getenv("BACKOFF_BASE_SECONDS","0.25"))
app=FastAPI(title="Observable Exam Scheduler")

def log(**data): print(json.dumps(data,ensure_ascii=False),flush=True)

@app.middleware("http")
async def observe(request: Request, call_next):
    rid=request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id=rid
    start=time.perf_counter()
    response=await call_next(request)
    response.headers["X-Request-ID"]=rid
    log(service="exam-scheduler",event="request",request_id=rid,method=request.method,
        path=request.url.path,status_code=response.status_code,
        duration_ms=round((time.perf_counter()-start)*1000,2))
    return response

@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse(status_code=422,content={"error":"validation_error","message":"Request validation failed",
        "request_id":getattr(request.state,"request_id","unknown"),
        "details":[{"field":".".join(map(str,e["loc"])),"message":e["msg"]} for e in exc.errors()]})

class ExamRequest(BaseModel):
    exam_id: str
    course_code: str
    day: date
    start_hour: int
    end_hour: int
    students_count: int
    @model_validator(mode="before")
    @classmethod
    def validate_all(cls, values):
        if not isinstance(values,dict): return values
        errors=[]
        if not isinstance(values.get("exam_id"),str) or not re.fullmatch(r"EXAM-[0-9]{3}",values.get("exam_id","")):
            errors.append("exam_id must match EXAM-001 format")
        if not isinstance(values.get("course_code"),str) or not re.fullmatch(r"[A-Z]{4}[0-9]{4}",values.get("course_code","")):
            errors.append("course_code must be four uppercase letters followed by four digits")
        try:
            day=date.fromisoformat(str(values.get("day")))
            if day < date.today(): errors.append("day cannot be in the past")
        except (TypeError,ValueError): errors.append("day must be a valid ISO date")
        for name in ("start_hour","end_hour"):
            v=values.get(name)
            if not isinstance(v,int) or not 8 <= v <= 20: errors.append(f"{name} must be between 8 and 20")
        a,b=values.get("start_hour"),values.get("end_hour")
        if isinstance(a,int) and isinstance(b,int) and b<=a: errors.append("end_hour must be greater than start_hour")
        count=values.get("students_count")
        if not isinstance(count,int) or not 1<=count<=500: errors.append("students_count must be between 1 and 500")
        if errors: raise ValueError("; ".join(errors))
        return values

async def call_booking(method,url,rid,**kwargs):
    headers=dict(kwargs.pop("headers",{}) or {})
    headers["X-Request-ID"]=rid
    for attempt in range(1,MAX_RETRIES+2):
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                response=await client.request(method,url,headers=headers,**kwargs)
            if response.status_code < 500: return response
            reason=f"HTTP {response.status_code}"
            if attempt>MAX_RETRIES:
                raise httpx.HTTPStatusError(reason,request=response.request,response=response)
        except (httpx.TimeoutException,httpx.ConnectError) as error:
            reason=type(error).__name__
            if attempt>MAX_RETRIES: raise
        log(service="exam-scheduler",event="retry",request_id=rid,attempt=attempt,
            next_attempt=attempt+1,reason=reason)
        await asyncio.sleep(BACKOFF_BASE_SECONDS*(2**(attempt-1)))
    raise RuntimeError("Retry loop ended unexpectedly")

@app.get("/health")
async def health(): return {"status":"ok"}
@app.get("/config")
async def config():
    return {"room_booking_url":ROOM_BOOKING_URL,"request_timeout":REQUEST_TIMEOUT,
            "max_retries":MAX_RETRIES,"backoff_base_seconds":BACKOFF_BASE_SECONDS}

async def available_rooms(exam,rid):
    response=await call_booking("GET",f"{ROOM_BOOKING_URL}/rooms",rid)
    available=[]
    for room in response.json():
        if room["capacity"]<exam.students_count: continue
        res=await call_booking("GET",f"{ROOM_BOOKING_URL}/rooms/{room['id']}/bookings",rid)
        conflict=any(b["date"]==exam.day.isoformat() and exam.start_hour<b["end_hour"]
                     and b["start_hour"]<exam.end_hour for b in res.json())
        if not conflict:
            available.append(room)
            break
    return sorted(available,key=lambda x:x["capacity"])

@app.post("/exams",status_code=201)
async def create_exam(exam: ExamRequest, request: Request):
    rid=request.state.request_id
    try:
        choices=await available_rooms(exam,rid)
        if not choices: raise HTTPException(409,"No suitable room available")
        booking_id=f"exam-{exam.exam_id}"
        existing=await call_booking("GET",f"{ROOM_BOOKING_URL}/bookings/{booking_id}",rid)
        if existing.status_code==200:
            old=existing.json()
            room=await call_booking("GET",f"{ROOM_BOOKING_URL}/rooms/{old['room_id']}",rid)
            return JSONResponse(status_code=200,content={"exam_id":exam.exam_id,"course_code":exam.course_code,
                                    "room":room.json(),"booking":old,"request_id":rid})
        room=choices[0]
        booked=await call_booking("PUT",f"{ROOM_BOOKING_URL}/bookings/{booking_id}",rid,json={
            "room_id":room["id"],"date":exam.day.isoformat(),"start_hour":exam.start_hour,
            "end_hour":exam.end_hour,"purpose":f"Exam {exam.course_code}"})
        if booked.status_code==409: raise HTTPException(409,"Room is no longer available")
        if booked.status_code not in (200,201): raise HTTPException(502,"Unexpected Room Booking response")
        return {"exam_id":exam.exam_id,"course_code":exam.course_code,"room":room,
                "booking":booked.json(),"request_id":rid}
    except HTTPException: raise
    except httpx.TimeoutException: raise HTTPException(504,"Room Booking timed out after retries")
    except httpx.ConnectError: raise HTTPException(503,"Room Booking is unreachable")
    except httpx.HTTPStatusError as error:
        raise HTTPException(502,f"Room Booking failed after retries (last status {error.response.status_code})")

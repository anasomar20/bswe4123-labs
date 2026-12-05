# Lab Assignment 4 - Making the Exam Scheduler Observable

## Contents
- `booking_service.py`: Room Booking API, validation, request IDs, JSON logs, and configurable failure injection.
- `exam_scheduler.py`: Exam Scheduler API, combined validation, propagated request IDs, retries, and upstream status mapping.
- `load_test.py`: creates test rooms, sends 50 exam requests, and measures POST /exams latency.
- Logs are printed to terminals; do not commit log files.

## Install
Python 3.10+:

```powershell
python -m pip install fastapi uvicorn httpx pydantic
```

## Run services
Open two PowerShell windows in this directory. Activate your project environment in each if desired:

```powershell
..\lab2-assignment\.venv\Scripts\Activate.ps1
```

Window 1 (Room Booking):

```powershell
$env:ROOM_BOOKING_FAILURE_RATE="0.3"
uvicorn booking_service:app --port 8001
```

Window 2 (Exam Scheduler):

```powershell
$env:ROOM_BOOKING_URL="http://127.0.0.1:8001"
$env:REQUEST_TIMEOUT="3"
$env:MAX_RETRIES="3"
uvicorn exam_scheduler:app --port 8000
```

Check both health endpoints: `http://127.0.0.1:8001/health` and `http://127.0.0.1:8000/health`.

## Step 1 - Validation rules
- Exam ID: `EXAM-001` format (three digits).
- Course code: four uppercase letters and four digits, e.g. `BSWE4123`.
- Exam day cannot be in the past.
- Start/end hours must be between 8 and 20; end must be after start.
- Student count must be between 1 and 500.
- The Exam Scheduler pre-validator checks all fields and combines detected problems into one 422 validation response.

Both APIs use a consistent error envelope with an error code, message, request ID, and details array. Example:

```json
{"error":"validation_error","message":"Request validation failed","request_id":"...","details":[{"field":"body","message":"all detected validation problems"}]}
```

## Step 2 - Request IDs and JSON logs
The middleware accepts `X-Request-ID` or creates a UUID. The same ID is returned in the response header. The scheduler forwards it to every Room Booking request and retry. Each service writes one JSON request log per incoming request. The scheduler also writes a JSON retry event containing the attempt number and reason.

## Step 3 - Status-code decision table

| Scenario | Status | Office action |
|---|---:|---|
| Exam successfully booked | 201 | Confirm room and notify course coordinator. |
| No suitable room / room conflict | 409 | Select another time or arrange a larger room. |
| Invalid exam input | 422 | Correct the exam ID, course code, date, hours, or count. |
| Room Booking returns 5xx after all retries | 502 | Escalate upstream failure and retry after recovery. |
| Room Booking cannot be reached | 503 | Check service process, host, port, and URL. |
| Room Booking request times out | 504 | Check service load/network, then retry after recovery. |

## Step 4 - Failure experiment (50 requests)
1. Keep Room Booking running with `ROOM_BOOKING_FAILURE_RATE=0.3`.
2. Start Exam Scheduler.
3. In a third PowerShell window run:

```powershell
python load_test.py
```

The script creates 50 rooms and submits 50 exams. It prints response status counts, each request ID and latency, p50, p95, and successful request IDs.

### Measured results
Run on 2026-12-05 with `ROOM_BOOKING_FAILURE_RATE=0.3`, `MAX_RETRIES=3`, and `REQUEST_TIMEOUT=3` seconds. Values vary between runs because failure injection is random and latency depends on the machine.

- Total requests: **50**
- Status counts: **48 returned 201; 2 returned 502** after exhausting retries.
- Requests successful only after retry: **40** (unique request IDs with at least one scheduler retry event and final status 201).
- p50 POST /exams latency: **815.35 ms**
- p95 POST /exams latency: **2568.15 ms**
- Example recovered request ID: **`006f485c-721f-49e2-b2c9-bed922be1329`**

To count recovered requests, find each successful scheduler request ID in the scheduler logs. Count a unique ID once if it has at least one retry event and ultimately finishes with 200/201. To build one full trail, paste the scheduler request log, retry event(s), matching Room Booking request logs, and final scheduler request log for the same ID.

## Why request IDs are useful
A single ID connects the original exam request to every downstream Room Booking call and retry. It makes interleaved logs from concurrent requests traceable and helps identify where a failure occurred.

## Notes
- Both services use in-memory storage; restarting Room Booking clears rooms and bookings.
- Failure injection is random on each Room Booking request, so retry counts and latency vary.
- Percentiles use the indexed sorted observations implemented in the load-test script.

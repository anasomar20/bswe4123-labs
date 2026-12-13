# Lab Assignment 5 — A Safe Client for the Exams Office

This folder adapts the repository's Lab 4 Room Booking and Exam Scheduler services to support a safe CLI client. `exams.py` retries `POST /exams` only with an `Idempotency-Key`; a repeated key/body returns the saved response, while the same key with a different body is rejected with 422. A timeout with no final response is printed as **UNKNOWN**, not as failure.

## Files

- `exams.py` — CLI commands: `rooms`, `schedule`, `show`, `schedule-batch`, plus `seed-rooms` and `verify` helpers.
- `exam_scheduler.py` — scheduling API, body-fingerprinted idempotency keys, propagated request IDs, and optional lost-first-reply simulation.
- `booking_service.py` — in-memory rooms/bookings API with conflict checks and JSON request logs.
- `exams.csv` — 40 valid exam requests (update dates if they are in the past when you run it).
- `analyze_results.py` — computes client/scheduler/booking-service p50 and p95 from JSONL logs, grouped by request ID, and can print an end-to-end trace.

Logs are written to `client.jsonl`, `scheduler.jsonl`, and `booking.jsonl`. They are generated during runs and must not be committed.

## Install

Python 3.10+ is recommended. From this directory, create/activate your environment and install:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install fastapi uvicorn httpx pydantic
```

On macOS/Linux, activate with `source .venv/bin/activate` instead.

## Run the services

Use three terminals, all with the working directory set to `lab5-assignment`. Keep both services running through the interrupted and resumed batch runs because the lab services use in-memory state.

**Terminal 1 — Room Booking Service (PowerShell):**

```powershell
$env:ROOM_BOOKING_FAILURE_RATE="0"
$env:LOG_FILE="booking.jsonl"
python -m uvicorn booking_service:app --port 8001
```

**Terminal 2 — Exam Scheduler (normal run):**

```powershell
$env:ROOM_BOOKING_URL="http://127.0.0.1:8001"
$env:REQUEST_TIMEOUT="3"
$env:MAX_RETRIES="3"
$env:LOSE_FIRST_REPLY="0"
$env:LOG_FILE="scheduler.jsonl"
python -m uvicorn exam_scheduler:app --port 8000
```

**Terminal 3 — Client settings and room setup:**

```powershell
$env:EXAM_SCHEDULER_URL="http://127.0.0.1:8000"
$env:ROOM_BOOKING_URL="http://127.0.0.1:8001"
$env:EXAM_CLIENT_TIMEOUT="2"
$env:EXAM_CLIENT_RETRIES="3"
$env:CLIENT_LOG_FILE="client.jsonl"
python exams.py seed-rooms --count 50 --capacity 300
python exams.py rooms
```

For each new experiment, remove old logs first so measurements contain only one run:

```powershell
Remove-Item client.jsonl,scheduler.jsonl,booking.jsonl -ErrorAction SilentlyContinue
```

## CLI examples

```powershell
python exams.py schedule EXAM-001 BSWE4123 2027-01-20 8 9 100
python exams.py show EXAM-001
python exams.py schedule-batch exams.csv
python exams.py verify exams.csv
python exams.py -h
```

The client prints one result line with the request ID for every exam; validation failures list every detected problem. `schedule` and `schedule-batch` derive a stable SHA-256 idempotency key from the exam ID. The same key is reused on every retry. A keyed replay is marked `REPLAYED`; a final missing answer is `UNKNOWN`.

## Experiment 1 — stop and resume a batch safely

Start with fresh services and 50 rooms. The `--limit` option creates a repeatable half-batch stop (equivalent to stopping the process part-way through without killing an HTTP request):

```powershell
python exams.py schedule-batch exams.csv --limit 20
python exams.py schedule-batch exams.csv
python exams.py verify exams.csv
```

Record the `BATCH SUMMARY` from each invocation. In the first invocation, completed rows are new. In the second invocation, those same rows should be replayed from the saved answers and the remaining rows should be new. No duplicate booking IDs should appear in `verify`. You can also press Ctrl+C during a full batch; if an in-flight result is interrupted, the client reports it as UNKNOWN and the stable CSV key makes that row safe to retry.

## Experiment 2 — first scheduler replies are lost

For an isolated, clean experiment, stop **both** services and restart them (this clears their in-memory data and keys). Start the Room Booking Service as above and seed 50 rooms again. In Terminal 2, use these settings instead:

```powershell
$env:LOSE_FIRST_REPLY="1"
$env:LOSS_DELAY_SECONDS="3"
$env:REQUEST_TIMEOUT="3"
$env:MAX_RETRIES="3"
$env:LOG_FILE="scheduler.jsonl"
python -m uvicorn exam_scheduler:app --port 8000
```

In Terminal 3, set a client timeout shorter than the injected delay, clear the logs, and run the batch:

```powershell
$env:EXAM_CLIENT_TIMEOUT="1"
Remove-Item client.jsonl,scheduler.jsonl,booking.jsonl -ErrorAction SilentlyContinue
python exams.py schedule-batch exams.csv
python exams.py verify exams.csv
```

Each first POST does the booking and saves its response, then delays the reply for three seconds. The client times out, retries with the **same** request ID and key, and receives the saved answer without booking again. The first server attempt may still be finishing its delayed response after the CLI has moved on, so wait a few seconds before analyzing the logs.

## Measurements and trace

After the lost-reply run, analyze the three service/client views:

```powershell
python analyze_results.py
python analyze_results.py --trail <request-id-from-a-REPLAYED-line>
```

The analyzer groups by exam `X-Request-ID`; it sums all Exam Scheduler `/exams` attempt durations and all Room Booking request durations for that operation. Percentiles use the same nearest-index sorted-observation approach as Lab 4. Record the resulting p50 and p95 in the table below. The client duration includes waiting, timeouts, backoff, and retry time. The scheduler duration includes its first delayed response even after the client has timed out. Room Booking measures only its own inbound calls, so its summed time excludes client↔scheduler waiting and reply-loss delay.

Measured 2026-12-13 in the sandbox with 40 exams, `EXAM_CLIENT_TIMEOUT=1`, `LOSS_DELAY_SECONDS=3`, and `LOSE_FIRST_REPLY=1`. Your local timings will differ.

| View of one exam operation | p50 (ms) | p95 (ms) |
|---|---:|---:|
| Client `POST /exams` | 1212.19 | 1223.99 |
| Exam Scheduler (sum of attempts) | 3136.82 | 3145.49 |
| Room Booking (sum of calls) | 4.20 | 4.56 |

### Recorded batch outcomes

Recorded `BATCH SUMMARY` values from the sandbox run on 2026-12-13. Timings above are machine-specific; rerun locally and replace them if your instructor expects measurements from your computer.

| Run | New | Replayed | Rejected | Unknown | Notes |
|---|---:|---:|---:|---:|---|
| Half batch (`--limit 20`) | 20 | 0 | 0 | 0 | First 20 rows |
| Resume (all rows) | 20 | 20 | 0 | 0 | Reuses the same CSV keys |
| Lost first replies | 0 | 40 | 0 | 0 | Each first attempt booked once; client received its saved answer on retry |

Audit result: **40 booking rows, 40 unique exam IDs, 0 duplicate IDs, 0 missing IDs** (`python exams.py verify exams.csv`). A separate same-key/different-body check returned **422** as required.

### One lost-reply trace

One actual trace from the lost-reply run (`analyze_results.py --trail ...`):

- Request ID: **`1be224e5-f644-4e47-8568-fcd8726bf52f`** (`EXAM-001`)
- Room Booking handled `GET /bookings/exam-EXAM-001` (404), then `GET /rooms`, `GET /rooms/R001/bookings`, and exactly one `PUT /bookings/exam-EXAM-001` (201).
- The Exam Scheduler logged `reply_loss_injected` for 3 seconds after doing the work. The retry with the same request ID/key produced an `idempotency_replay` event and returned 201 in about 1.02 ms; the original delayed scheduler attempt later logged about 3144 ms.
- The client log shows two attempts, `replayed: true`, status 201, and about 1258.40 ms total. It received the saved answer rather than creating a second booking.

## Why the timings differ

The client sees the complete user-facing operation: network delay, its timeout, backoff, and any retry. The scheduler sees the incoming HTTP attempts and its downstream work; under reply-loss injection, the first attempt continues on the server even after the client times out. Room Booking sees only the individual room/booking API calls, not the client's wait or the scheduler's withheld response. In this run the scheduler's summed duration is above 3 seconds because its first reply was deliberately delayed, while the client finished after timing out once and receiving the quick replay. Room Booking's roughly 4 ms summed time is only its own request handling. Consequently the three numbers measure different portions of the same end-to-end operation.

## Important limitations

- Both services keep rooms, bookings, and idempotency records in memory. Do not restart them between the interrupted and resumed batch runs; a restart clears state.
- A stable key is derived from `exam_id`; reusing an exam ID with a changed body returns 422 instead of silently changing an existing booking.
- The CSV uses future sample dates. Update the `day` column if these dates are in the past when you run the assignment.
- Do not commit JSONL logs or virtual-environment files.

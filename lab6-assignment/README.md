# Lab Assignment 6 — Exam Events for Everyone Who Needs Them

This folder builds on `lab5-assignment`: the Room Booking service, Exam Scheduler API, exam validation/idempotency, CSV client, and `exams.csv` are carried forward. RabbitMQ decouples the scheduler from the notification and timetable consumers.

## Files

- `exam_scheduler.py`, `booking_service.py`, `exams.py`, `exams.csv`: Lab 5 foundation.
- `messaging.py`: durable topic exchange, durable queue/DLQ declarations, persistent publishing, stable unique event IDs.
- `notifier.py`: competing email-notifier workers; simulated email lines are stored in `outbox.jsonl` and deduplicated through `notifier.sqlite3`.
- `timetable_service.py`: separate consumer writing the exam list grouped by day in `timetable.json`.
- `peek_dead.py`: inspect a dead-letter queue and put inspected messages back without removing them.
- `send_poison.py`: optional malformed-message test.

Generated logs, the outbox, SQLite state, and timetable data are runtime files; do not commit them.

## Requirements and install

Python 3.10+, Docker Desktop, and RabbitMQ are needed for the local manual experiment. From this directory:

```bash
python -m pip install fastapi uvicorn httpx pydantic pika

docker run -d --name rabbitmq -p 5672:5672 -p 15672:15672 rabbitmq:3-management
```

If the container already exists, use `docker start rabbitmq`. Wait for RabbitMQ to become ready. Management UI: <http://localhost:15672> (`guest` / `guest`). The default broker URL is `amqp://guest:guest@localhost:5672/%2F`; set `RABBIT_URL` if needed.

## Start the services

Open separate terminals with this folder as the current directory. Set environment variables in each terminal as shown. Declare the consumer queues by starting each consumer at least once **before scheduling exams**. RabbitMQ retains messages in durable queues while consumers are stopped, but an exchange cannot retain a message when no bound queue exists yet.

**Terminal 1 — Room Booking:**

```bash
# PowerShell: $env:ROOM_BOOKING_FAILURE_RATE="0"; $env:LOG_FILE="booking.jsonl"
export ROOM_BOOKING_FAILURE_RATE=0 LOG_FILE=booking.jsonl
python -m uvicorn booking_service:app --port 8001
```

**Terminal 2 — Exam Scheduler:**

```bash
# PowerShell: $env:ROOM_BOOKING_URL="http://127.0.0.1:8001"; $env:LOG_FILE="scheduler.jsonl"
export ROOM_BOOKING_URL=http://127.0.0.1:8001 LOG_FILE=scheduler.jsonl
python -m uvicorn exam_scheduler:app --port 8000
```

**Terminal 3 — notifier worker A (required 30% failure experiment):**

```bash
# PowerShell: $env:WORKER="A"; $env:NOTIFY_FAIL_RATE="0.3"; $env:NOTIFY_DELAY="0.1"
export WORKER=A NOTIFY_FAIL_RATE=0.3 NOTIFY_DELAY=0.1
python notifier.py
```

**Terminal 4 — notifier worker B:**

```bash
# PowerShell: $env:WORKER="B"; $env:NOTIFY_FAIL_RATE="0.3"; $env:NOTIFY_DELAY="0.1"
export WORKER=B NOTIFY_FAIL_RATE=0.3 NOTIFY_DELAY=0.1
python notifier.py
```

**Terminal 5 — timetable service:**

```bash
python timetable_service.py
```

Each consumer queue is durable, bound to `exam.scheduled`, and configured with its own dead-letter queue. `basic_qos(prefetch_count=1)` lets the two notifier processes compete fairly for work. The timetable has its own subscription queue and therefore receives each published event independently of notifier delivery.

## Schedule the exams with the Lab 5 client

The copied CSV has 40 requests. Its example dates may be in the past when you run the lab, so edit the `day` column to a future date first. Run these commands in another terminal:

```bash
export EXAM_SCHEDULER_URL=http://127.0.0.1:8000
export ROOM_BOOKING_URL=http://127.0.0.1:8001
python exams.py seed-rooms --count 50 --capacity 300
python exams.py schedule-batch exams.csv
python exams.py verify exams.csv
```

PowerShell equivalent for the variables:

```powershell
$env:EXAM_SCHEDULER_URL="http://127.0.0.1:8000"
$env:ROOM_BOOKING_URL="http://127.0.0.1:8001"
```

For the required run, use a fresh service state and at least 30 valid CSV rows. For a visible interruption, set `NOTIFY_DELAY=0.5` for both notifiers, start both workers and the timetable consumer, then run `python exams.py schedule-batch exams.csv` with at least 30 rows. Watch the outbox/worker terminals; after roughly half the notifications have been written, stop notifier A with Ctrl+C while it is still processing or has an unacked message. Keep notifier B and the timetable service running until they drain their queues, then restart A and wait for it to become idle. Count only final outbox rows by worker. Do not restart the Room Booking service during a run: its bookings are in-memory. The Lab 5 client also supports `--limit` for controlled partial submissions, but use the full batch for the assignment's 30-exam measurement.

The scheduler publishes only after a successful room booking. It uses a stable UUID derived from `exam_id` as `message_id`; a replay can republish the same event ID, which the consumers treat idempotently. Publisher failures are logged as `exam_event_publish_failed` and do not change the successful booking response. Publishing is confirmed by RabbitMQ and mandatory routing reports an event with no bound queue as a failure.

## Reliability behavior

- Events and queues are durable; AMQP messages use persistent delivery mode.
- Consumers acknowledge only after writing the outbox or timetable. Both consumers enable RabbitMQ publisher confirms before consuming, so a retry publish must be broker-confirmed before the original delivery is acknowledged. If the retry is nacked or unroutable, the callback fails with the original delivery still unacked, allowing RabbitMQ redelivery.
- Malformed JSON or a malformed event is rejected without requeue and routed directly to the corresponding `.dead` queue.
- Temporary failures retry with delays of 0.5 s and 1.0 s; after the third failed attempt the message is dead-lettered. Override `MAX_ATTEMPTS` to change the limit.
- Duplicate `message_id`s are acknowledged without a second simulated email or timetable row. The notifier stores handled IDs in SQLite and atomically regenerates `outbox.jsonl`; the timetable checks IDs in its atomically replaced JSON file.
- `NOTIFY_FAIL_RATE` defaults to 0; set it to `0.3` for the required run. Each event creates one simulated message to the course mailing-list alias `course:<course_code>-students`. The provided Lab 5 request model contains `students_count` but no student roster or addresses, so this lab represents the cohort as a mailing-list alias rather than inventing individual addresses.

## Inspect output and dead-letter queues

Wait for both consumers to become idle, then inspect:

```bash
python peek_dead.py exam.notifications.dead
python peek_dead.py exam.timetable.dead
python -c "import json; d=json.load(open('timetable.json')); rows=[r for v in d['days'].values() for r in v]; print('rows=',len(rows),'unique=',len({r['message_id'] for r in rows})); assert len(rows)==len({r['message_id'] for r in rows})"
python -c "import json,collections; rows=[json.loads(x) for x in open('outbox.jsonl')]; print('email rows=',len(rows),'unique=',len({r['message_id'] for r in rows})); print(collections.Counter(r['worker'] for r in rows)); assert len(rows)==len({r['message_id'] for r in rows})"
```

To test poison handling, with consumers online run `python send_poison.py`, then inspect the relevant DLQs. The message should go to `exam.notifications.dead` and `exam.timetable.dead` immediately, because both queues are bound to the same event.

## Broker reliability smoke test

Run `python test_rabbitmq_confirm.py` with RabbitMQ available to verify publisher confirms, retry-before-ack ordering, and dead-letter routing for both consumer queues. Run `python test_lab6_end_to_end.py` to exercise 40 exams, two competing notifier workers, 30% simulated notification failures, a crash after a durable write but before ack, worker restart, deduplication, and timetable/DLQ accounting. The GitHub Actions workflow `.github/workflows/lab6-rabbitmq.yml` runs both tests against a disposable RabbitMQ service and compiles the Lab 6 Python files.

## CI verification

The automated GitHub Actions run completed successfully on 26 December 2026:

- [Successful workflow run](https://github.com/anasomar20/bswe4123-labs/actions/runs/51944203265)
- Publisher confirms, retry-before-ack ordering, and both DLQ checks: **PASS**.
- Full end-to-end reliability scenario: **PASS**.
- Scheduled exams: 40; timetable rows / unique IDs: 40 / 40.
- Unique simulated emails: 39; notification DLQ: 1; timetable DLQ: 0.
- Notifier A crash-after-write and immediate restart: **PASS**.
- Both work queues drained: **PASS**.
- The CI log included actual temporary-failure retry entries for attempts 1 and 2.

These are results from the automated GitHub Actions environment, not a claim that the local manual experiment was run. Fill in the table below only with measurements from your own manual run.

## Report your actual run (fill in after the experiment)

Do not reuse anyone else's random-failure counts. Record the output from your own run in this table and include one actual event's retry log lines (copy them from the notifier terminal). `outbox.jsonl` records which worker completed each email. After the queues drain, the timetable should contain every successfully published exam exactly once (with zero timetable DLQ entries in this run). The number of notifier outbox rows plus the number of notification-DLQ events should equal the number of successfully published exam events; report DLQ events separately because they did not produce an email.

| Measure | Your run |
|---|---|
| Exams submitted / successful | ___ / ___ |
| Notifier A emails | ___ |
| Notifier B emails | ___ |
| Temporary retry attempts (count retry log lines) | ___ |
| Messages in `exam.notifications.dead` (IDs/reasons) | ___ |
| Messages in `exam.timetable.dead` (IDs/reasons) | ___ |
| Timetable rows / unique `message_id`s | ___ / ___ |
| One event's retry log lines | Paste exact lines here |

Example retry log format (illustrative only; **not** an experimental result):

```text
<timestamp> [A] <id-prefix> attempt 1 failed (simulated temporary mail failure); retry in 0.5s
<timestamp> [A] <id-prefix> attempt 2 failed (simulated temporary mail failure); retry in 1s
```

## Important scope note

RabbitMQ durable queues protect events after they have reached RabbitMQ; this implementation does not add a database-backed transactional outbox to Lab 5. Therefore, if RabbitMQ is unavailable during the scheduler's publish, the booking still succeeds and the publish failure is logged as the assignment requests, but that event is not automatically recovered later. The assignment's requested behavior is implemented; a transactional outbox would be the extension needed to guarantee eventual publication across that broker-outage window.

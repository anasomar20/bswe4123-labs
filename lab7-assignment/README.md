# BSWE 4123 — Lab Assignment 7: The Exam System in One Command

This folder packages the Lab 6 Exam Scheduler, Room Booking service, RabbitMQ publisher, notifier, and timetable consumer. The Docker image contains the Lab 5 client as well, so the 30-exam run can be performed without installing Python on the host.

> **Verification status:** GitHub Actions successfully built and started the Docker Compose stack and passed the automated smoke tests listed in the “Automated Docker verification” section below. The full Task 3 outage/recovery experiment, Task 4 30-exam/three-worker distribution experiment, and Booking replica-scaling experiment have **not** yet been run. Do not fill their result tables with expected or invented values.

> **Security note:** the committed `.env` is intended only for this local classroom exercise and contains demonstration credentials. Do not reuse these credentials in a real deployment or expose the management port publicly.

### Automated Docker verification

A real Docker Compose run was executed by GitHub Actions on an Ubuntu runner (run #1, commit `077d7b8`). The workflow compiled the Python files, validated the Compose configuration, built the application image, started all five services, ran the Booking API checks, checked Scheduler readiness, printed service logs, and shut the stack down. The run completed successfully.

| Automated check | Actual result |
|---|---|
| Python source compilation | PASS |
| `docker compose config -q` | PASS |
| Docker image build and all five services started with health checks | PASS |
| Booking readiness | PASS — HTTP 200 |
| Room creation | PASS — HTTP 201 |
| Booking creation | PASS — HTTP 201 |
| Repeating the same booking ID | PASS — HTTP 200 update |
| Overlapping booking rejected | PASS — HTTP 409 |
| Invalid booking rejected | PASS — HTTP 422 |
| Scheduler readiness | PASS — HTTP 200; Booking dependency reported ready |
| Workflow result | **SUCCESS** |

The workflow and full job logs are available at [GitHub Actions — Lab 7 Docker Compose verification](https://github.com/anasomar20/bswe4123-labs/actions/runs/52279204300). This is genuine Docker/Compose evidence, but it is a smoke-test run, not the complete manual Task 3/Task 4 experiment. It does not measure cold/rebuild times or image size, does not simulate the Booking outage/recovery sequence, does not run the 30-exam batch with three Notifiers, and does not test Booking scaling.

### Earlier direct application checks (not a Docker run)

Python syntax compilation and YAML parsing passed in the earlier non-container check. The Booking and Scheduler Python services were also launched directly (not as containers) to exercise the outage path: with Booking stopped, Scheduler `/health/live` returned 200, `/health/ready` returned 503, and a fresh exam POST returned 502. After restarting Booking, readiness returned 200 but its room count was zero; after reseeding one room, the exam POST returned 201 even though RabbitMQ was unreachable. These are application-level observations and must not be presented as Docker/Compose measurements.

## Contents

- `compose.yaml` — Room Booking, Exam Scheduler, RabbitMQ, notifier, and timetable services.
- `Dockerfile`, `requirements.txt`, `.dockerignore` — cached Python dependency layer, small build context, and a non-root application user.
- `.env` — local lab settings and throwaway RabbitMQ credentials. Do not reuse these credentials outside this lab.
- `booking_service.py`, `exam_scheduler.py`, `messaging.py`, `notifier.py`, `timetable_service.py` — Lab 6 services with service-name URLs, health routes, and RabbitMQ reconnect backoff.
- `exams.py`, `exams.csv` — copied Lab 5 client and 40 exam requests; the first 30 rows are used below.
- `seed_rooms.py` — seeds Room Booking from inside the Compose network (Room Booking has no host-published port).
- `probe_booking_replicas.py` — reports per-container memory state and booking responses after scaling Room Booking.
- `peek_dead.py` — inspects a DLQ without removing its messages.

Runtime data is stored in the named `exam_data` volume: notifier SQLite/outbox, timetable JSON, and client log. RabbitMQ data is stored in `rabbitmq_data`. These are not copied into the image or committed to Git.

## One-command start

Install Docker Desktop (or Docker Engine with the Compose plugin), clone/pull this repository, change into this folder, then run the one required command:

```bash
docker compose up --build -d
```

If you need the cold-build duration for Task 1, time the first `docker compose build` before this start command; the build in the command above will then use the cache.

The checked-in `.env` is a local classroom configuration so the stack can start without creating additional files. It configures service discovery URLs such as `http://booking:8001` and `amqp://lab7user:lab7localpassword@rabbitmq:5672/%2F`; no container uses a host IP or `localhost` to contact another service. `localhost` is used only by self-health checks inside the same container and by commands run from the host.

Wait for health checks and for both consumers to log `connected; consuming`:

```bash
docker compose ps
docker compose logs --tail=30 notifier timetable
```

Only these host ports are published:

- Exam Scheduler: `http://localhost:8000`.
- RabbitMQ management page: `http://localhost:15672` (local lab login: `lab7user` / `lab7localpassword`).

Room Booking port 8001 and RabbitMQ AMQP port 5672 are available only on the private Compose network. The `booking`, `scheduler`, `rabbitmq`, `notifier`, and `timetable` names are Compose DNS names. `notifier` has no `container_name` and can be scaled.

### Compose startup and health design

`rabbitmq` is healthy when `rabbitmq-diagnostics -q ping` succeeds. Room Booking exposes `/health/live` and `/health/ready`; readiness is true while the in-memory API can serve requests. Exam Scheduler exposes the same routes; its readiness probe calls `http://booking:8001/health/ready` and returns 503 while Room Booking is unavailable. The scheduler deliberately does not make RabbitMQ a readiness gate: Lab 6 requires a booking to remain successful when the broker is down, with publish failure logged.

Compose uses `depends_on: condition: service_healthy`: the scheduler waits for both RabbitMQ and Room Booking, while each consumer waits for RabbitMQ. Consumer health checks test RabbitMQ connectivity. The consumers also handle startup delays and later connection loss themselves: they log a wait and retry with exponential delays of 1, 2, 4, 8, 16, then 30 seconds (capped at 30) without needing a process restart. They redeclare durable queues after reconnecting.

## Docker image and build measurements — Task 1

The Dockerfile copies and installs `requirements.txt` before copying source files. Therefore a Python source edit rebuilds the code-copy layer but can reuse the Python dependency-install layer. The `.dockerignore` allow-list excludes the Git repository, local environment, logs, and runtime data. The image sets `USER app:app` (UID 10001); RabbitMQ uses the official image's unprivileged runtime user.

Record actual values from your machine:

```bash
# First image build (time this command separately from container startup)
# PowerShell:
Measure-Command { docker compose build }
# Bash/macOS/Linux: use `time docker compose build`

docker image ls bswe4123-lab7:latest
# PowerShell exact image size in bytes:
docker image inspect bswe4123-lab7:latest --format '{{.Size}}'
```

For the rebuild experiment, add a harmless comment to one `.py` file, save it, and time:

```powershell
Measure-Command { docker compose build }
```

In the build output, confirm that the `pip install` layer is `CACHED` and the source `COPY` step is rerun. Record your elapsed time; then remove the comment (the next build should again copy the source but not reinstall libraries).

| Measurement | Actual result from your run |
|---|---|
| First `docker compose build` elapsed time | **TO RECORD** |
| Image size (`docker image inspect`, bytes) | **TO RECORD** |
| Rebuild time after changing one `.py` file | **TO RECORD** |
| Dependency-install layer reused? (copy the `CACHED` line) | **TO RECORD** |

Do not enter a guessed size or time; these depend on Docker, network, and hardware.

## Deployment verification — Compose, networking, and health

After starting the stack, verify that all five services are present and that the expected ports are published:

```bash
docker compose ps
docker compose config --services
docker compose port scheduler 8000
docker compose port rabbitmq 15672
```

Expected configuration (confirm it against the actual output): the Scheduler publishes host port 8000, RabbitMQ Management publishes host port 15672, and Room Booking port 8001 plus RabbitMQ AMQP port 5672 remain internal to the Compose network. Containers communicate using Compose service names such as `booking` and `rabbitmq`, not host IP addresses.

Check the two Scheduler health endpoints from the host:

```bash
curl -i http://localhost:8000/health/live
curl -i http://localhost:8000/health/ready
```

The liveness endpoint checks that the Scheduler process is responding. The readiness endpoint also checks Room Booking, so it should return a successful response when Booking is healthy and a 503 response when Booking is unavailable. RabbitMQ is intentionally not a Scheduler readiness dependency: exam booking can succeed while event publication is unavailable, and publication failure is logged.

| Deployment check | Actual output / evidence |
|---|---|
| Services listed by `docker compose config --services` | **PASTE OUTPUT** |
| Container status from `docker compose ps` | **PASTE OUTPUT** |
| Published Scheduler port | **PASTE OUTPUT** |
| Published RabbitMQ Management port | **PASTE OUTPUT** |
| Scheduler liveness status/body | **PASTE OUTPUT** |
| Scheduler readiness status/body | **PASTE OUTPUT** |
| Evidence that Booking and AMQP ports are not published to the host | **PASTE OUTPUT** |

## Task 3 — Stop and recover Room Booking

First seed 50 rooms through the scheduler container; this makes an internal request to the `booking` service name and needs no host-published Room Booking port:

```bash
docker compose exec scheduler python seed_rooms.py
```

Capture the healthy baseline:

```bash
docker compose ps
curl -i http://localhost:8000/health/live
curl -i http://localhost:8000/health/ready
```

Stop Room Booking and allow three scheduler health-check failures to be observed (about 20 seconds):

```bash
docker compose stop booking
# wait about 20 seconds
docker compose ps
curl -i http://localhost:8000/health/live
curl -i http://localhost:8000/health/ready
```

Expected interpretation (record the actual status and output): the booking container is stopped; Exam Scheduler's process is still alive, so `/health/live` remains 200, but its dependency-based `/health/ready` returns 503 and Compose eventually marks `scheduler` `unhealthy`. Compose does not automatically stop or restart the scheduler just because a dependency stopped; `depends_on` controls startup order.

To capture a direct POST result during the outage, use a fresh exam ID and an idempotency key. The server's Exam Scheduler makes four Room Booking attempts (`MAX_RETRIES=3`, plus the first attempt) and then returns 502 `upstream_failure`:

```powershell
$body = '{"exam_id":"EXAM-990","course_code":"BSWE4123","day":"2027-01-24","start_hour":8,"end_hour":9,"students_count":100}'
curl.exe -i -X POST http://localhost:8000/exams `
  -H "Content-Type: application/json" `
  -H "Idempotency-Key: lab7-exam-990" `
  --data-raw $body
```

The Lab 5 CLI retries keyed 5xx responses too; if all its retries fail, it can display `UNKNOWN` because it has no final successful answer. Use the direct request above to see the scheduler's 502 itself.

Recover the service:

```bash
docker compose start booking
# wait until booking and scheduler are healthy again
docker compose ps
curl -i http://localhost:8000/health/ready
```

Important Lab 5 limitation: Room Booking stores rooms and bookings in process memory. `stop`/`start` starts a new process, so its previous rooms and bookings are lost. The readiness probe can recover as soon as the API responds, but a new booking still cannot succeed until rooms are seeded again. Seed rooms and repeat the same fresh exam request; because the failed request was not saved by the scheduler, it should now return 201 and publish the event:

```bash
docker compose exec scheduler python seed_rooms.py
```

Record actual `docker compose ps` output, both health responses, the outage POST status/body, the recovery health output, and the successful post-recovery response. Also copy the corresponding scheduler log lines (`docker compose logs --since=5m scheduler booking`). The expected status narrative above is not a substitute for capturing your run.

| Task 3 observation | Actual output / values |
|---|---|
| `docker compose ps` before stopping booking | **PASTE OUTPUT** |
| Scheduler `/health/live` while booking is stopped | **PASTE status/body** |
| Scheduler `/health/ready` while booking is stopped | **PASTE status/body and unhealthy timing** |
| Direct `POST /exams` while booking is stopped | **PASTE status/body and elapsed time** |
| Booking/scheduler readiness after `docker compose start booking` | **PASTE output** |
| Re-seed and retry response | **PASTE status/body** |
| Relevant scheduler/booking log lines | **PASTE ACTUAL LINES** |
| Explanation of memory loss and recovery | Booking health recovers, but rooms/bookings are lost and rooms must be seeded again. |

## Task 4 — Share 30 exams among three Notifiers

To keep the 30-exam counts clean after the separate outage/recovery experiment above, remove the lab's containers and named runtime volumes, then start a fresh stack. **`down -v` deletes this Compose project's RabbitMQ queues and lab output volume. Use it only if you do not need those lab results.**

```bash
docker compose down -v
docker compose up --build -d
# wait until all checked services are healthy and consumers say they are consuming
docker compose ps
docker compose logs --tail=30 notifier timetable
```

Scale the notifier service to three containers. The queue remains a single competing-consumer queue; messages are shared among available workers, not broadcast to each notifier:

```bash
docker compose up -d --scale notifier=3
docker compose ps
docker compose logs --no-log-prefix notifier
```

Seed rooms, then schedule the first 30 Lab 5 CSV rows from inside the scheduler container. No host Python installation is required:

```bash
docker compose exec scheduler python seed_rooms.py
docker compose exec scheduler python exams.py schedule-batch exams.csv --limit 30
```

Wait until the notifier and timetable logs are idle. Capture the batch summary, worker log lines, and the following checks. The shared `/data` volume allows the scheduler container to read the outbox and timetable written by the consumers.

```bash
# Count completed emails per worker/container and check duplicate message IDs.
docker compose exec scheduler python -c 'import json,collections; r=[json.loads(x) for x in open("/data/outbox.jsonl",encoding="utf-8")]; print("emails by worker:",collections.Counter(x["worker"] for x in r)); print("email rows/unique IDs:",len(r),len({x["message_id"] for x in r}))'

# Verify 30 unique timetable rows.
docker compose exec scheduler python -c 'import json; d=json.load(open("/data/timetable.json")); r=[x for day in d["days"].values() for x in day]; print("timetable rows/unique IDs:",len(r),len({x["message_id"] for x in r})); assert len(r)==30 and len({x["message_id"] for x in r})==30'

# Inspect both DLQs; peek_dead reports contents and puts inspected messages back.
docker compose exec scheduler python peek_dead.py exam.notifications.dead
docker compose exec scheduler python peek_dead.py exam.timetable.dead

docker compose logs --no-log-prefix notifier timetable
```

The default `.env` sets notifier and timetable failure injection to zero for this Compose scaling measurement; retry behavior is still present, and consumers reconnect on broker outages. If you change failure rates, include messages reaching the DLQ when reconciling counts. For the normal no-poison run, the timetable should contain 30 unique exam message IDs. The outbox row count plus notification-DLQ event count should account for all successfully published events. Worker counts need not be exactly equal.

| Task 4 result | Actual value from your run |
|---|---|
| Batch summary: new / replayed / rejected / unknown | **PASTE OUTPUT** |
| Notifier replica 1 emails | **TO RECORD** |
| Notifier replica 2 emails | **TO RECORD** |
| Notifier replica 3 emails | **TO RECORD** |
| Notification DLQ count and IDs/reasons | **TO RECORD** |
| Timetable DLQ count and IDs/reasons | **TO RECORD** |
| Timetable rows / unique IDs | **TO RECORD (expect 30 / 30)** |
| Notifier worker log lines showing distribution | **PASTE ACTUAL LINES** |
| `docker compose ps` with notifier scaled to 3 | **PASTE OUTPUT** |

## Can Room Booking be scaled to three copies today?

After saving the normal 30-exam results, test the existing in-memory design:

```bash
docker compose up -d --scale booking=3
docker compose ps
docker compose exec scheduler python probe_booking_replicas.py
```

`probe_booking_replicas.py` calls `booking` by Compose DNS, reports the IPs/replica hostnames and their room/booking counts, and queries a booking created in the normal run. Record the actual output. It is unsafe to use three copies today: each process has separate Python dictionaries, while Compose can send successive requests to different replicas. A request may see a room or booking on one instance and get 404 on another; separate instances may also accept conflicting bookings. Adding replicas does not create shared state.

To make horizontal scaling safe, move rooms and bookings to a shared durable database (for example PostgreSQL), enforce a unique constraint on booking IDs, and use database transactions/locking or another atomic reservation operation for room/time conflicts. Store idempotency results durably as well. Readiness should check the shared database. A sticky load balancer alone is not a correct fix for restarts or concurrent writes.

| Room Booking scale test | Actual output / explanation |
|---|---|
| Number of `booking` containers / DNS addresses | **PASTE OUTPUT** |
| Per-container room and booking counts | **PASTE OUTPUT** |
| Responses for the same booking across replicas | **PASTE OUTPUT** |
| Why the current implementation is unsafe to scale | Separate in-memory state; shared transactional persistence is required. |

## Submission evidence checklist

Before submitting, replace every `TO RECORD`, `PASTE OUTPUT`, and `PASTE ACTUAL LINES` marker with output from your own run. Include terminal screenshots or copied command output where the assignment asks for evidence. The explanatory text describes the design and expected interpretation; it is not a substitute for measured results.

- [ ] Task 1: first build duration, image size, rebuild duration, and cached dependency-layer evidence.
- [ ] Deployment: Compose service list, container health, published ports, and Scheduler liveness/readiness responses.
- [ ] Task 3: Booking outage, Scheduler health responses, failed request, recovery, reseeding, and successful request.
- [ ] Task 4: 30-exam batch summary, three Notifier replicas, per-worker counts, unique message IDs, timetable count, and both DLQ checks.
- [ ] Booking scaling experiment: per-replica state and explanation of why independent in-memory stores are unsafe.
- [ ] Remove any temporary test comments or debug changes before the final submission.

## Stop the stack

```bash
docker compose down
```

This removes containers but keeps the named volumes. Add `-v` only when you intentionally want to delete the lab's RabbitMQ and output data.

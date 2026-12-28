# BSWE 4123 — Lab Assignment 7: The Exam System in One Command

This folder packages the Lab 6 Exam Scheduler, Room Booking service, RabbitMQ publisher, notifier, and timetable consumer. The Docker image contains the Lab 5 client as well, so the 30-exam run can be performed without installing Python on the host.

> **Verification status:** GitHub Actions successfully completed the Docker Compose smoke tests, the Task 3 outage/recovery experiment, the Task 4 30-exam/three-Notifier experiment, and the Booking three-replica scaling experiment. The Booking scaling test exposed the expected limitation of the current in-memory design: the three replicas did not share room or booking state. Task 1 Docker build-time, image-size, and dependency-cache measurements were recorded in GitHub Actions on an Ubuntu runner. The deployment and health behavior were verified in the automated Compose and integration workflows; no local-machine run is claimed.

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

The workflow and full job logs are available at [GitHub Actions — Lab 7 Docker Compose verification](https://github.com/anasomar20/bswe4123-labs/actions/runs/52279204300). This run covers the initial Docker/Compose smoke tests; the additional Task 3 and Task 4 experiments are documented separately below.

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

Measured in GitHub Actions on an Ubuntu 26.04 runner (run 52281453481):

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
| First clean image build elapsed time | **9 seconds** (GitHub Actions Ubuntu 26.04 runner) |
| Image size after clean build | **50,037,888 bytes (47.72 MiB)** |
| Source-only rebuild after changing one `.py` file | **0 seconds at whole-second measurement resolution** |
| Dependency-install layer reused? | **Yes — `RUN pip install --no-cache-dir -r requirements.txt ...` reported `CACHED`** |

These measurements are specific to the GitHub-hosted Ubuntu 26.04 runner and may differ on another machine. The image was also verified to run as `app:app`.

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
| Services listed by `docker compose config --services` | `rabbitmq`, `booking`, `scheduler`, `notifier`, `timetable` |
| Container status from `docker compose ps` | All five services started and were healthy in the successful Compose smoke test |
| Published Scheduler port | `0.0.0.0:8000->8000/tcp` (IPv4; IPv6 also published) |
| Published RabbitMQ Management port | `0.0.0.0:15672->15672/tcp` (IPv4; IPv6 also published) |
| Scheduler liveness status/body | HTTP 200 during the Booking outage (Task 3 integration test) |
| Scheduler readiness status/body | HTTP 200 when Booking was healthy; HTTP 503 while Booking was stopped; HTTP 200 after recovery |
| Evidence that Booking and AMQP ports are not published to the host | Booking `8001` and RabbitMQ AMQP `5672` were not published; only Scheduler `8000` and Management `15672` were published |

## Automated Task 3 and Task 4 results (GitHub Actions)

The full integration workflow was executed on a GitHub-hosted Ubuntu runner using Docker Compose. Run: [Lab 7 full integration experiments](https://github.com/anasomar20/bswe4123-labs/actions/runs/52280243388). The run completed successfully on 2026-12-28.

### Task 3 — Booking outage and recovery

| Experiment | Observed result |
|---|---|
| Scheduler before outage | Readiness HTTP 200 |
| Booking stopped | Scheduler readiness HTTP 503 |
| Liveness during outage | HTTP 200 — scheduler process remained alive |
| New exam request during outage | HTTP 502 after downstream retries |
| Booking restarted and healthy | Scheduler readiness returned to HTTP 200 |
| New exam after recovery and room reseeding | HTTP 201 |

The experiment confirms that liveness is independent of Booking availability, while readiness reflects the Booking dependency. The first outage request failed as expected. After Booking restarted, its in-memory room state was empty, so the workflow reseeded rooms before successfully scheduling a fresh exam.

### Task 4 — 30-exam batch with three Notifier replicas

The workflow scaled Notifier to three containers and submitted 30 distinct exam requests. All 30 batch requests returned HTTP 201. The recovery exam from Task 3 was also published, so the total persisted event count was 31.

| Result | Observed value |
|---|---:|
| Notifier replicas | 3 |
| Distinct batch exam requests | 30 |
| Batch requests accepted | 30 / 30 (HTTP 201) |
| Durable notifier outbox rows | 31 (30 batch + 1 recovery exam) |
| Timetable records | 31 (30 batch + 1 recovery exam) |
| Notifier 1 processed | 12 |
| Notifier 2 processed | 10 |
| Notifier 3 processed | 9 |
| Notification dead-letter queue | No failures reported in this zero-failure run |
| Timetable dead-letter queue | No failures reported in this zero-failure run |

The three workers shared the notification queue as competing consumers. The distribution was not perfectly equal, which is normal; RabbitMQ distributes messages among available consumers rather than guaranteeing round-robin equality. The 31 persisted outbox rows and 31 timetable records include the separate recovery exam and demonstrate that all published events were handled in this run.

## Can Room Booking be scaled to three copies today?

After saving the normal 30-exam results, the Booking scaling experiment was executed on GitHub Actions using [the Booking replica-scaling workflow](https://github.com/anasomar20/bswe4123-labs/actions/runs/52280977667). The workflow completed successfully. It created a baseline booking before scaling, then started three Booking containers and sent 36 probes through the Compose service name. The actual observations were:

```bash
docker compose up -d --scale booking=3
docker compose ps
docker compose exec scheduler python probe_booking_replicas.py
```

`probe_booking_replicas.py` called `booking` by Compose DNS and discovered three addresses (`172.18.0.2`, `172.18.0.4`, and `172.18.0.5`). All three containers passed readiness checks. However, each reported zero rooms and zero bookings. The baseline booking had returned HTTP 201 before scaling, but all 36 subsequent lookup requests returned HTTP 404: 11, 14, and 11 requests respectively across the three replicas. This confirms that the existing implementation is unsafe to scale: each process has separate in-memory state, while Compose can send successive requests to different replicas. Separate instances may also accept conflicting bookings. Adding replicas does not create shared state.

To make horizontal scaling safe, move rooms and bookings to a shared durable database (for example PostgreSQL), enforce a unique constraint on booking IDs, and use database transactions/locking or another atomic reservation operation for room/time conflicts. Store idempotency results durably as well. Readiness should check the shared database. A sticky load balancer alone is not a correct fix for restarts or concurrent writes.

| Room Booking scale test | Observed result |
|---|---|
| Number of `booking` containers / DNS addresses | 3 containers / 3 DNS addresses |
| DNS addresses | `172.18.0.2`, `172.18.0.4`, `172.18.0.5` |
| Per-container room and booking counts | All three reported `(0 rooms, 0 bookings)` |
| Baseline booking before scaling | HTTP 201 |
| Lookup requests after scaling | 36 total; all returned HTTP 404 (11, 14, and 11 per replica) |
| Workflow result | **SUCCESS** — three replicas started and the probe completed |
| Why the current implementation is unsafe to scale | Separate in-memory state; shared transactional persistence is required. |

## Submission evidence checklist

CI evidence is recorded below from the linked GitHub Actions runs. These logs document cloud-runner execution, not a local Docker Desktop run. If the instructor explicitly requires screenshots from your own machine, capture those separately; do not represent CI logs as local terminal output.

- [x] Task 1: clean build duration, image size, source-only rebuild duration, cached dependency-layer evidence, and non-root image user recorded from GitHub Actions.
- [x] Deployment: Compose service list, five healthy services, published ports, and Scheduler liveness/readiness behavior verified in GitHub Actions.
- [x] Task 3: Booking outage, Scheduler health responses, failed request, recovery, room reseeding, and successful request recorded.
- [x] Task 4: 30-exam batch, three Notifier replicas, per-worker counts, and persisted timetable/outbox totals recorded. (The run reported no failures; a separate DLQ inspection is not claimed.)
- [x] Booking scaling experiment: three replicas started; per-replica state and HTTP results recorded; unsafe in-memory design explained.
- [x] Temporary source comment used for the Task 1 rebuild measurement was added and reverted inside the ephemeral GitHub Actions runner; it was not committed.

## Stop the stack

```bash
docker compose down
```

This removes containers but keeps the named volumes. Add `-v` only when you intentionally want to delete the lab's RabbitMQ and output data.

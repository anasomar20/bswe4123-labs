"""End-to-end Lab 6 reliability test using real FastAPI processes and RabbitMQ.

Exercises 40 scheduled exams, two competing notifier workers, 30% transient
notification failures, a worker crash after a durable write but before ack,
redelivery/deduplication, and both consumer outputs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import httpx
import pika

ROOT = Path(__file__).resolve().parent
RABBIT_URL = os.getenv("RABBIT_URL", "amqp://guest:guest@localhost:5672/%2F")
TOTAL = 40
TIMEOUT = 120


def wait_http(url: str, processes: list[subprocess.Popen], timeout: int = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if any(p.poll() is not None for p in processes):
            raise RuntimeError("A service exited during startup")
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise TimeoutError(f"Service did not become ready: {url}")


def queue_counts() -> tuple[int, int]:
    params = pika.URLParameters(RABBIT_URL)
    with pika.BlockingConnection(params) as conn:
        ch = conn.channel()
        notifications = ch.queue_declare("exam.notifications", passive=True).method.message_count
        timetable = ch.queue_declare("exam.timetable", passive=True).method.message_count
        return notifications, timetable


def dead_count(queue: str) -> int:
    params = pika.URLParameters(RABBIT_URL)
    with pika.BlockingConnection(params) as conn:
        return conn.channel().queue_declare(queue, passive=True).method.message_count


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    except (OSError, json.JSONDecodeError):
        return []


def timetable_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [row for day_rows in data["days"].values() for row in day_rows]


def main() -> None:
    temp = tempfile.TemporaryDirectory(prefix="lab6-e2e-")
    work = Path(temp.name)
    logs = work / "logs"
    logs.mkdir()
    outbox = work / "outbox.jsonl"
    database = work / "notifier.sqlite3"
    timetable_file = work / "timetable.json"
    processes: list[subprocess.Popen] = []

    base_env = os.environ.copy()
    base_env.update({
        "RABBIT_URL": RABBIT_URL,
        "PYTHONUNBUFFERED": "1",
    })

    def start(name: str, args: list[str], extra: dict[str, str] | None = None):
        log_path = logs / f"{name}.log"
        stream = log_path.open("w", encoding="utf-8")
        env = base_env.copy()
        if extra:
            env.update(extra)
        proc = subprocess.Popen(args, cwd=ROOT, env=env, stdout=stream,
                                stderr=subprocess.STDOUT)
        processes.append(proc)
        return proc, stream

    try:
        booking, booking_log = start("booking", [sys.executable, "-m", "uvicorn",
            "booking_service:app", "--host", "127.0.0.1", "--port", "8001"])
        scheduler, scheduler_log = start("scheduler", [sys.executable, "-m", "uvicorn",
            "exam_scheduler:app", "--host", "127.0.0.1", "--port", "8000"],
            {"ROOM_BOOKING_URL": "http://127.0.0.1:8001"})
        wait_http("http://127.0.0.1:8001/health", [booking])
        wait_http("http://127.0.0.1:8000/health", [booking, scheduler])

        with httpx.Client(timeout=5) as client:
            room = client.post("http://127.0.0.1:8001/rooms", json={
                "id": "R001", "building": "Engineering", "capacity": 300
            })
            assert room.status_code == 201, room.text

        timetable, timetable_log = start("timetable", [sys.executable, "timetable_service.py"],
            {"TIMETABLE_FILE": str(timetable_file), "TIMETABLE_DELAY": "0.02"})
        worker_a, worker_a_log = start("notifier-a", [sys.executable, "notifier.py"], {
            "WORKER": "A", "NOTIFY_FAIL_RATE": "0.3", "NOTIFY_DELAY": "0.12",
            "CRASH_AFTER_WRITE": "8", "NOTIFIER_DB": str(database),
            "OUTBOX_FILE": str(outbox),
        })
        worker_b, worker_b_log = start("notifier-b", [sys.executable, "notifier.py"], {
            "WORKER": "B", "NOTIFY_FAIL_RATE": "0.3", "NOTIFY_DELAY": "0.12",
            "NOTIFIER_DB": str(database), "OUTBOX_FILE": str(outbox),
        })
        time.sleep(1)
        assert worker_a.poll() is None and worker_b.poll() is None and timetable.poll() is None, \
            "A consumer exited before the test began"

        start_day = date.today() + timedelta(days=30)
        with httpx.Client(timeout=10) as client:
            for i in range(1, TOTAL + 1):
                day = start_day + timedelta(days=(i - 1) // 10)
                hour = 8 + ((i - 1) % 10)
                payload = {
                    "exam_id": f"EXAM-{i:03d}", "course_code": "BSWE4123",
                    "day": day.isoformat(), "start_hour": hour,
                    "end_hour": hour + 1, "students_count": 100,
                }
                response = client.post("http://127.0.0.1:8000/exams", json=payload,
                    headers={"Idempotency-Key": f"lab6-e2e-exam-{i:03d}"})
                assert response.status_code in (200, 201), (
                    f"Exam {i} was rejected: {response.status_code} {response.text}"
                )

        # Worker A is configured to terminate itself after the eighth durable email
        # write, before acknowledging that delivery. RabbitMQ must redeliver it.
        deadline = time.time() + 30
        while time.time() < deadline and worker_a.poll() is None:
            time.sleep(0.1)
        assert worker_a.poll() == 1, (
            "Notifier A did not execute the planned crash-after-write interruption"
        )

        # Restart notifier A immediately after its crash, while work may still be queued.
        # This makes the restart part of the recovery window rather than a post-test check.
        worker_a, worker_a_log = start("notifier-a-restarted", [sys.executable, "notifier.py"], {
            "WORKER": "A-restarted", "NOTIFY_FAIL_RATE": "0.3", "NOTIFY_DELAY": "0.05",
            "NOTIFIER_DB": str(database), "OUTBOX_FILE": str(outbox),
        })
        time.sleep(1)
        assert worker_a.poll() is None, "Restarted notifier A did not stay healthy"

        # Both notifier workers now compete to drain the remaining and redelivered work.
        deadline = time.time() + 60
        while time.time() < deadline:
            emails = read_jsonl(outbox)
            notification_dlq = dead_count("exam.notifications.dead")
            timetable_entries = timetable_rows(timetable_file)
            n_pending, t_pending = queue_counts()
            if (len(emails) + notification_dlq == TOTAL and
                    len(timetable_entries) == TOTAL and n_pending == 0 and t_pending == 0):
                break
            time.sleep(0.25)
        else:
            raise TimeoutError("Consumers did not drain all scheduled exam events")

        emails = read_jsonl(outbox)
        email_ids = [row["message_id"] for row in emails]
        workers = Counter(row["worker"] for row in emails)
        timetable_entries = timetable_rows(timetable_file)
        timetable_ids = [row["message_id"] for row in timetable_entries]
        notification_dlq = dead_count("exam.notifications.dead")
        timetable_dlq = dead_count("exam.timetable.dead")
        n_pending, t_pending = queue_counts()

        assert len(emails) + notification_dlq == TOTAL, (
            f"Notification accounting mismatch: emails={len(emails)}, DLQ={notification_dlq}"
        )
        assert len(set(email_ids)) == len(email_ids), "Duplicate email message IDs detected"
        assert len(timetable_entries) == TOTAL and len(set(timetable_ids)) == TOTAL, (
            "Timetable lost or duplicated scheduled events"
        )
        assert timetable_dlq == 0, f"Unexpected timetable DLQ messages: {timetable_dlq}"
        assert n_pending == 0 and t_pending == 0, "Queues are not empty after recovery"
        assert workers.get("A", 0) >= 1 and workers.get("B", 0) >= 1, (
            f"Both competing workers were not observed: {dict(workers)}"
        )

        print("PASS: full Lab 6 end-to-end reliability scenario")
        print(f"Scheduled exams: {TOTAL}")
        print(f"Unique simulated emails: {len(emails)}")
        print(f"Notification DLQ: {notification_dlq}")
        print(f"Timetable rows / unique IDs: {len(timetable_entries)} / {len(set(timetable_ids))}")
        print(f"Notifier worker counts: {dict(workers)}")
        print(f"Timetable DLQ: {timetable_dlq}")
        print("Worker A crash-after-write and immediate restart: PASS")
        print("Both work queues drained: PASS")
        print("Observed notifier retry log lines:")
        retry_lines = []
        for log_path in sorted(logs.glob("notifier-*.log")):
            for line in log_path.read_text(encoding="utf-8").splitlines():
                if "attempt " in line and " failed (" in line and "retry in " in line:
                    retry_lines.append(line)
        if retry_lines:
            for line in retry_lines:
                print(line)
        else:
            print("No temporary retry lines observed in this randomized run.")
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        temp.cleanup()


if __name__ == "__main__":
    main()

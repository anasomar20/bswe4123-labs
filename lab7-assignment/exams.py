"""Safe command-line client for the Lab 5 Exam Scheduler."""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import uuid
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

SCHEDULER_URL = os.getenv("EXAM_SCHEDULER_URL", "http://127.0.0.1:8000").rstrip("/")
ROOM_BOOKING_URL = os.getenv("ROOM_BOOKING_URL", "http://127.0.0.1:8001").rstrip("/")
TIMEOUT = float(os.getenv("EXAM_CLIENT_TIMEOUT", "2.0"))
RETRIES = int(os.getenv("EXAM_CLIENT_RETRIES", "3"))
LOG_FILE = os.getenv("CLIENT_LOG_FILE", "client.jsonl")
REQUIRED_COLUMNS = ("exam_id", "course_code", "day", "start_hour", "end_hour", "students_count")


def log(level: str, event: str, request_id: str, **fields):
    entry = {"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
             "level": level, "service": "client", "event": event,
             "request_id": request_id, **fields}
    with open(LOG_FILE, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def new_request_id() -> str:
    return str(uuid.uuid4())


def exam_key(exam_id: str) -> str:
    """A repeat of this exam ID gets the same key, including after a client restart."""
    return hashlib.sha256(f"lab5-exam:{exam_id}".encode("utf-8")).hexdigest()


def validate_exam(data: dict) -> list[str]:
    problems = []
    exam_id = str(data.get("exam_id", ""))
    course = str(data.get("course_code", ""))
    if not re.fullmatch(r"EXAM-[0-9]{3}", exam_id):
        problems.append("exam_id must match EXAM-001 format (three digits)")
    if not re.fullmatch(r"[A-Z]{4}[0-9]{4}", course):
        problems.append("course_code must be four uppercase letters followed by four digits")
    try:
        exam_day = date.fromisoformat(str(data.get("day", "")))
        if exam_day < date.today():
            problems.append("day cannot be in the past")
    except (TypeError, ValueError):
        problems.append("day must be a valid ISO date (YYYY-MM-DD)")
    values = {}
    for field in ("start_hour", "end_hour", "students_count"):
        try:
            values[field] = int(data.get(field))
        except (TypeError, ValueError):
            problems.append(f"{field} must be an integer")
    for field in ("start_hour", "end_hour"):
        if field in values and not 8 <= values[field] <= 20:
            problems.append(f"{field} must be between 8 and 20")
    if "start_hour" in values and "end_hour" in values and values["end_hour"] <= values["start_hour"]:
        problems.append("end_hour must be greater than start_hour")
    if "students_count" in values and not 1 <= values["students_count"] <= 500:
        problems.append("students_count must be between 1 and 500")
    return problems


def normalize_exam(data: dict) -> dict:
    return {"exam_id": str(data["exam_id"]).strip(),
            "course_code": str(data["course_code"]).strip(),
            "day": str(data["day"]).strip(),
            "start_hour": int(data["start_hour"]),
            "end_hour": int(data["end_hour"]),
            "students_count": int(data["students_count"])}


def call(method: str, url: str, *, body: dict | None = None,
         idempotency_key: str | None = None, request_id: str | None = None):
    """Retry GETs and keyed POSTs only; keep operation ID and key stable on each attempt."""
    rid = request_id or new_request_id()
    headers = {"X-Request-ID": rid}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    safe_to_retry = method.upper() in {"GET", "HEAD", "OPTIONS"} or (
        method.upper() == "POST" and idempotency_key is not None
    )
    attempts = max(1, RETRIES) if safe_to_retry else 1
    started = time.perf_counter()
    last_reason = "no response"

    for attempt in range(1, attempts + 1):
        try:
            response = httpx.request(method, url, json=body, headers=headers, timeout=TIMEOUT)
            if response.status_code < 500:
                log("INFO", "request", rid, method=method.upper(), path=urlsplit(url).path,
                    status_code=response.status_code, attempts=attempt,
                    replayed=response.headers.get("Idempotent-Replayed", "false").lower() == "true",
                    duration_ms=round((time.perf_counter() - started) * 1000, 2))
                return response, rid
            last_reason = f"HTTP {response.status_code}"
        except httpx.TimeoutException:
            last_reason = "timeout"
        except httpx.ConnectError:
            last_reason = "cannot connect"
        except httpx.RequestError as exc:
            last_reason = type(exc).__name__

        log("WARNING", "retry_attempt_failed", rid, method=method.upper(),
            path=urlsplit(url).path, attempt=attempt, reason=last_reason)
        if attempt < attempts:
            time.sleep(min(1.0, 0.15 * (2 ** (attempt - 1))))

    log("ERROR", "operation_unknown", rid, method=method.upper(), path=urlsplit(url).path,
        attempts=attempts, last_reason=last_reason,
        duration_ms=round((time.perf_counter() - started) * 1000, 2))
    return None, rid


def error_messages(response: httpx.Response) -> list[str]:
    try:
        payload = response.json()
    except ValueError:
        return [response.text or "No error details returned"]
    messages = []
    details = payload.get("details", []) if isinstance(payload, dict) else []
    for detail in details:
        field = detail.get("field", "request")
        message = detail.get("message", "invalid value")
        pieces = [part.strip() for part in str(message).split("; ") if part.strip()]
        messages.extend(f"{field}: {piece}" for piece in pieces)
    if not messages and isinstance(payload, dict):
        messages.append(str(payload.get("message", payload.get("error", response.text))))
    return messages


def print_result(response: httpx.Response | None, request_id: str, success_message: str) -> str:
    if response is None:
        print(f"UNKNOWN: no final answer; the operation may have completed. Check before manual action. [{request_id}]")
        return "unknown"
    if response.status_code < 300:
        replayed = response.headers.get("Idempotent-Replayed", "false").lower() == "true"
        label = "REPLAYED" if replayed else "OK"
        suffix = " (saved answer; no second booking)" if replayed else ""
        print(f"{label} {response.status_code}: {success_message}{suffix} [{request_id}]")
        return "replayed" if replayed else "new"
    print(f"REJECTED {response.status_code}: [{request_id}]")
    for problem in error_messages(response):
        print(f"  - {problem}")
    return "rejected"


def report_local_validation(problems: list[str], rid: str) -> None:
    log("WARNING", "local_validation_rejected", rid, problems=problems)
    print(f"REJECTED locally: [{rid}]")
    for problem in problems:
        print(f"  - {problem}")


def cmd_rooms(_args) -> int:
    response, rid = call("GET", f"{ROOM_BOOKING_URL}/rooms")
    if response is None:
        print_result(None, rid, "rooms")
        return 1
    if response.status_code >= 300:
        print_result(response, rid, "rooms")
        return 1
    rooms = response.json()
    print(f"OK {response.status_code}: {len(rooms)} room(s) [{rid}]")
    for room in rooms:
        print(f"  {room['id']}  {room['building']}  capacity {room['capacity']}")
    return 0


def cmd_seed_rooms(args) -> int:
    """Convenience helper for a fresh in-memory Room Booking Service."""
    failures = 0
    for number in range(1, args.count + 1):
        rid = new_request_id()
        room_id = f"R{number:03d}"
        body = {"id": room_id, "building": "Engineering", "capacity": args.capacity}
        response, rid = call("POST", f"{ROOM_BOOKING_URL}/rooms", body=body, request_id=rid)
        if response is not None and response.status_code in (201, 409):
            print(f"ROOM {room_id}: ready [{rid}]")
        else:
            failures += 1
            print_result(response, rid, f"room {room_id} ready")
    print(f"Seeded/confirmed {args.count - failures}/{args.count} rooms")
    return 1 if failures else 0


def cmd_schedule(args) -> int:
    data = {"exam_id": args.exam_id, "course_code": args.course_code, "day": args.day,
            "start_hour": args.start_hour, "end_hour": args.end_hour,
            "students_count": args.students_count}
    problems = validate_exam(data)
    rid = new_request_id()
    if problems:
        report_local_validation(problems, rid)
        return 1
    body = normalize_exam(data)
    response, rid = call("POST", f"{SCHEDULER_URL}/exams", body=body,
                         idempotency_key=exam_key(body["exam_id"]), request_id=rid)
    result = print_result(response, rid, f"{body['exam_id']} scheduled")
    if response is not None and response.status_code < 300:
        print(json.dumps(response.json(), ensure_ascii=False, indent=2))
    return 0 if result in ("new", "replayed") else 1


def cmd_show(args) -> int:
    response, rid = call("GET", f"{SCHEDULER_URL}/exams/{args.exam_id}")
    result = print_result(response, rid, f"booking for {args.exam_id}")
    if response is not None and response.status_code < 300:
        print(json.dumps(response.json(), ensure_ascii=False, indent=2))
    return 0 if result in ("new", "replayed") else 1


def read_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            raise ValueError("CSV is empty or has no header")
        missing = [column for column in REQUIRED_COLUMNS if column not in reader.fieldnames]
        if missing:
            raise ValueError("CSV is missing columns: " + ", ".join(missing))
        return [dict(row) for row in reader]


def cmd_schedule_batch(args) -> int:
    try:
        records = read_csv(args.csv_file)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"CSV error: {exc}")
        return 2
    if args.limit is not None:
        if args.limit < 1:
            print("--limit must be at least 1")
            return 2
        records = records[:args.limit]
    counts = Counter({"new": 0, "replayed": 0, "rejected": 0, "unknown": 0})
    interrupted = False
    for index, row in enumerate(records, start=1):
        rid = new_request_id()
        try:
            problems = validate_exam(row)
        except Exception as exc:
            problems = [f"CSV row could not be read: {exc}"]
        if problems:
            report_local_validation(problems, rid)
            counts["rejected"] += 1
            continue
        body = normalize_exam(row)
        try:
            response, rid = call("POST", f"{SCHEDULER_URL}/exams", body=body,
                                 idempotency_key=exam_key(body["exam_id"]), request_id=rid)
        except KeyboardInterrupt:
            log("ERROR", "batch_interrupted_during_request", rid, exam_id=body["exam_id"])
            print(f"UNKNOWN: interrupted while waiting; safe to rerun this row. [{rid}]")
            counts["unknown"] += 1
            interrupted = True
            break
        result = print_result(response, rid, f"{body['exam_id']} scheduled")
        if result == "new":
            counts["new"] += 1
        elif result == "replayed":
            counts["replayed"] += 1
        elif result == "rejected":
            counts["rejected"] += 1
        else:
            counts["unknown"] += 1
        print(f"[{index}/{len(records)}]", flush=True)
    summary = {key: counts[key] for key in ("new", "replayed", "rejected", "unknown")}
    log("INFO", "batch_summary", new_request_id(), new=summary["new"], replayed=summary["replayed"],
        rejected=summary["rejected"], unknown=summary["unknown"], processed=sum(summary.values()),
        interrupted=interrupted)
    print("BATCH SUMMARY " + json.dumps(summary))
    if interrupted:
        return 130
    return 0 if summary["rejected"] == 0 and summary["unknown"] == 0 else 1


def cmd_verify(args) -> int:
    try:
        rows = read_csv(args.csv_file)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"CSV error: {exc}")
        return 2
    expected = {f"exam-{row['exam_id'].strip()}" for row in rows if row.get("exam_id")}
    response, rid = call("GET", f"{ROOM_BOOKING_URL}/bookings")
    if response is None or response.status_code >= 300:
        print_result(response, rid, "booking audit")
        return 1
    booking_ids = [item["id"] for item in response.json() if item.get("id", "").startswith("exam-")]
    duplicates = [booking_id for booking_id, count in Counter(booking_ids).items() if count > 1]
    found = set(booking_ids)
    missing = sorted(expected - found)
    print(f"AUDIT [{rid}]: {len(booking_ids)} exam booking row(s); "
          f"{len(set(booking_ids))} unique exam IDs; {len(duplicates)} duplicate ID(s); "
          f"{len(missing)} missing from CSV")
    if duplicates:
        print("Duplicate IDs: " + ", ".join(duplicates))
    if missing:
        print("Missing IDs: " + ", ".join(missing))
    log("INFO", "booking_audit", rid, booking_count=len(booking_ids),
        unique_exam_ids=len(set(booking_ids)), duplicates=duplicates, missing=missing)
    return 1 if duplicates or missing else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="exams.py", description="Safe client for the Exam Scheduler")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("rooms", help="list rooms")
    p.set_defaults(func=cmd_rooms)

    p = sub.add_parser("seed-rooms", help="create rooms in a fresh Room Booking Service")
    p.add_argument("--count", type=int, default=50)
    p.add_argument("--capacity", type=int, default=300)
    p.set_defaults(func=cmd_seed_rooms)

    p = sub.add_parser("schedule", help="schedule one exam")
    p.add_argument("exam_id")
    p.add_argument("course_code")
    p.add_argument("day", help="YYYY-MM-DD")
    p.add_argument("start_hour", type=int)
    p.add_argument("end_hour", type=int)
    p.add_argument("students_count", type=int)
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("show", help="show the booking for one exam")
    p.add_argument("exam_id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("schedule-batch", help="schedule exams from a CSV file")
    p.add_argument("csv_file")
    p.add_argument("--limit", type=int, help="process only the first N rows (useful for interruption tests)")
    p.set_defaults(func=cmd_schedule_batch)

    p = sub.add_parser("verify", help="audit that each CSV exam has exactly one booking")
    p.add_argument("csv_file")
    p.set_defaults(func=cmd_verify)
    return parser


if __name__ == "__main__":
    args = build_parser().parse_args()
    try:
        raise SystemExit(args.func(args))
    except KeyboardInterrupt:
        print("\nInterrupted. Any in-flight outcome may be UNKNOWN; rerunning is safe because keys are stable.")
        raise SystemExit(130)

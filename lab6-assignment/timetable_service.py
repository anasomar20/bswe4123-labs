"""Durable timetable consumer for exam.scheduled events."""
from __future__ import annotations

import json
import os
import random
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

import pika

from messaging import connect, declare_queue

QUEUE = "exam.timetable"
TIMETABLE = Path(os.getenv("TIMETABLE_FILE", "timetable.json"))
FAIL_RATE = float(os.getenv("TIMETABLE_FAIL_RATE", "0"))
DELAY = float(os.getenv("TIMETABLE_DELAY", "0.02"))
MAX_ATTEMPTS = int(os.getenv("MAX_ATTEMPTS", "3"))


def say(message: str) -> None:
    print(f"{datetime.now().astimezone().isoformat(timespec='seconds')} [timetable] {message}", flush=True)


def parse_event(body: bytes, props) -> dict:
    event = json.loads(body.decode("utf-8"))
    required = ("message_id", "exam_id", "course_code", "day", "start_hour", "end_hour", "students_count")
    if not isinstance(event, dict) or any(key not in event for key in required):
        raise ValueError("missing required event fields")
    if event.get("type") != "exam.scheduled":
        raise ValueError("unexpected event type")
    if not all(isinstance(event[key], str) and event[key] for key in ("message_id", "exam_id", "course_code", "day")):
        raise ValueError("message_id, exam_id, course_code and day must be non-empty strings")
    if props.message_id and props.message_id != event["message_id"]:
        raise ValueError("AMQP message_id does not match event message_id")
    date.fromisoformat(event["day"])
    if not isinstance(event["start_hour"], int) or not isinstance(event["end_hour"], int) or event["end_hour"] <= event["start_hour"]:
        raise ValueError("invalid exam hours")
    if not isinstance(event["students_count"], int) or event["students_count"] < 1:
        raise ValueError("invalid students_count")
    return event


def read_timetable() -> dict:
    if not TIMETABLE.exists():
        return {"days": {}}
    with TIMETABLE.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict) or not isinstance(value.get("days"), dict):
        raise ValueError("timetable JSON must contain an object named days")
    return value


def persist_exam(event: dict) -> bool:
    TIMETABLE.parent.mkdir(parents=True, exist_ok=True)
    timetable = read_timetable()
    days = timetable["days"]
    for exams in days.values():
        if any(item.get("message_id") == event["message_id"] for item in exams):
            return False
    row = {
        "message_id": event["message_id"],
        "exam_id": event["exam_id"],
        "course_code": event["course_code"],
        "day": event["day"],
        "start_hour": event["start_hour"],
        "end_hour": event["end_hour"],
        "students_count": event["students_count"],
        "room_id": event.get("room_id"),
    }
    days.setdefault(event["day"], []).append(row)
    days[event["day"]].sort(key=lambda item: (item["start_hour"], item["exam_id"]))
    fd, tmp_name = tempfile.mkstemp(prefix=f".{TIMETABLE.name}.", dir=TIMETABLE.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(timetable, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, TIMETABLE)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return True


def retry_or_dead_letter(channel, method, props, body, error: Exception, attempt: int) -> None:
    if attempt >= MAX_ATTEMPTS:
        say(f"{(props.message_id or 'unknown')[:8]} failed {attempt} attempts; dead-letter ({type(error).__name__})")
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        return
    delay = 0.5 * (2 ** (attempt - 1))
    say(f"{(props.message_id or 'unknown')[:8]} attempt {attempt} failed ({error}); retry in {delay:g}s")
    time.sleep(delay)
    headers = dict(props.headers or {})
    headers["x-attempt"] = attempt + 1
    channel.basic_publish(
        exchange="", routing_key=QUEUE, body=body, mandatory=True,
        properties=pika.BasicProperties(
            delivery_mode=pika.DeliveryMode.Persistent, message_id=props.message_id,
            content_type=props.content_type or "application/json", type=props.type, headers=headers,
        ),
    )
    channel.basic_ack(delivery_tag=method.delivery_tag)


def handle(channel, method, props, body) -> None:
    attempt = int((props.headers or {}).get("x-attempt", 1))
    try:
        event = parse_event(body, props)
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as error:
        say(f"POISON message; dead-letter immediately ({error})")
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        return
    try:
        time.sleep(DELAY)
        if random.random() < FAIL_RATE:
            raise RuntimeError("simulated temporary timetable failure")
        if persist_exam(event):
            say(f"added {event['message_id'][:8]} {event['exam_id']} to {event['day']}")
        else:
            say(f"duplicate {event['message_id'][:8]} already in timetable; ack without adding")
        channel.basic_ack(delivery_tag=method.delivery_tag)
    except Exception as error:
        retry_or_dead_letter(channel, method, props, body, error, attempt)


def main() -> None:
    with connect() as connection:
        channel = connection.channel()
        declare_queue(channel, QUEUE)
        # A retry must be confirmed by RabbitMQ before the original delivery is acked.
        # Nack/Unroutable errors propagate, leaving the original message unacked so
        # RabbitMQ can redeliver it instead of silently losing the event.
        channel.confirm_delivery()
        channel.basic_qos(prefetch_count=1)
        channel.basic_consume(queue=QUEUE, on_message_callback=handle, auto_ack=False)
        say(f"waiting on {QUEUE}; fail_rate={FAIL_RATE:g}")
        try:
            channel.start_consuming()
        except KeyboardInterrupt:
            say("stopped")


if __name__ == "__main__":
    main()

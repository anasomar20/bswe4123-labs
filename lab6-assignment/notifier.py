"""Durable notifier worker. Run multiple copies with different WORKER names."""
from __future__ import annotations

import json
import os
import random
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import date
from datetime import datetime
from pathlib import Path

import pika

from messaging import connect, declare_queue

QUEUE = "exam.notifications"
WORKER = os.getenv("WORKER", f"notifier-{os.getpid()}")
FAIL_RATE = float(os.getenv("NOTIFY_FAIL_RATE", "0"))
DELAY = float(os.getenv("NOTIFY_DELAY", "0.05"))
MAX_ATTEMPTS = int(os.getenv("MAX_ATTEMPTS", "3"))
DB_PATH = Path(os.getenv("NOTIFIER_DB", "notifier.sqlite3"))
OUTBOX = Path(os.getenv("OUTBOX_FILE", "outbox.jsonl"))
CRASH_AFTER = int(os.getenv("CRASH_AFTER_WRITE", "0"))
written = 0


def say(message: str) -> None:
    print(f"{datetime.now().astimezone().isoformat(timespec='seconds')} [{WORKER}] {message}", flush=True)


def db_connect():
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.execute("PRAGMA busy_timeout=15000")
    db.execute("CREATE TABLE IF NOT EXISTS outbox (message_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    db.commit()
    return db


def has_handled(message_id: str) -> bool:
    with closing(db_connect()) as db:
        return db.execute("SELECT 1 FROM outbox WHERE message_id=?", (message_id,)).fetchone() is not None


def persist_email(event: dict) -> bool:
    """Persist one simulated mailing-list email and regenerate an atomic JSONL outbox."""
    payload = json.dumps({
        "message_id": event["message_id"],
        "worker": WORKER,
        "to": f"course:{event['course_code']}-students",
        "subject": f"Exam scheduled: {event['course_code']} / {event['exam_id']}",
        "day": event["day"],
        "start_hour": event["start_hour"],
        "end_hour": event["end_hour"],
        "students_count": event["students_count"],
    }, ensure_ascii=False, separators=(",", ":"))
    db = db_connect()
    try:
        with db:
            cursor = db.execute("INSERT OR IGNORE INTO outbox(message_id,payload) VALUES (?,?)",
                                (event["message_id"], payload))
            inserted = cursor.rowcount == 1
            rows = [row[0] for row in db.execute("SELECT payload FROM outbox ORDER BY rowid")]
            OUTBOX.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{OUTBOX.name}.", dir=OUTBOX.parent, text=True)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    for row in rows:
                        stream.write(row + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp_name, OUTBOX)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        return inserted
    finally:
        db.close()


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
    if not isinstance(event["start_hour"], int) or not isinstance(event["end_hour"], int) or event["end_hour"] <= event["start_hour"]:
        raise ValueError("invalid exam hours")
    date.fromisoformat(event["day"])
    if not isinstance(event["students_count"], int) or event["students_count"] < 1:
        raise ValueError("invalid students_count")
    return event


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
            content_type=props.content_type or "application/json", type=props.type,
            headers=headers,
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
        if has_handled(event["message_id"]):
            say(f"duplicate {event['message_id'][:8]} already handled; ack without email")
            channel.basic_ack(delivery_tag=method.delivery_tag)
            return
        time.sleep(DELAY)
        if random.random() < FAIL_RATE:
            raise RuntimeError("simulated temporary mail failure")
        inserted = persist_email(event)
        if inserted:
            global written
            written += 1
            say(f"sent {event['message_id'][:8]} for {event['exam_id']} ({event['course_code']})")
            if CRASH_AFTER and written == CRASH_AFTER:
                say("CRASH after durable outbox write, before ack (duplicate test)")
                os._exit(1)
        else:
            say(f"duplicate {event['message_id'][:8]} already handled; ack without email")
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

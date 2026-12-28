"""RabbitMQ topology, service discovery and reconnecting consumers for Lab 7."""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone

import pika

RABBIT_URL = os.getenv("RABBIT_URL", "amqp://lab7user:lab7localpassword@rabbitmq:5672/%2F")
EXCHANGE = "university"
EVENT_KEY = "exam.scheduled"
DEAD_EXCHANGE = "university.dead"


def connect() -> pika.BlockingConnection:
    """Make one bounded connection attempt; callers decide when to retry."""
    params = pika.URLParameters(RABBIT_URL)
    params.connection_attempts = 1
    params.socket_timeout = float(os.getenv("RABBIT_CONNECT_TIMEOUT", "2"))
    params.blocked_connection_timeout = 5
    return pika.BlockingConnection(params)


def declare_queue(channel, queue: str) -> None:
    """Declare a durable work queue and its durable dead-letter queue."""
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.exchange_declare(exchange=DEAD_EXCHANGE, exchange_type="direct", durable=True)
    dead_queue = f"{queue}.dead"
    channel.queue_declare(queue=dead_queue, durable=True)
    channel.queue_bind(queue=dead_queue, exchange=DEAD_EXCHANGE, routing_key=queue)
    channel.queue_declare(
        queue=queue,
        durable=True,
        arguments={
            "x-dead-letter-exchange": DEAD_EXCHANGE,
            "x-dead-letter-routing-key": queue,
        },
    )
    channel.queue_bind(queue=queue, exchange=EXCHANGE, routing_key=EVENT_KEY)


def exam_message_id(exam_id: str) -> str:
    """Stable UUID per scheduled exam, so retries/replays keep the same event identity."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"bswe4123:exam:{exam_id}"))


def publish_exam_scheduled(event: dict) -> str:
    message_id = exam_message_id(event["exam_id"])
    envelope = {
        **event,
        "message_id": message_id,
        "type": EVENT_KEY,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with connect() as connection:
        channel = connection.channel()
        channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
        channel.confirm_delivery()
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=EVENT_KEY,
            body=body,
            mandatory=True,
            properties=pika.BasicProperties(
                delivery_mode=pika.DeliveryMode.Persistent,
                message_id=message_id,
                content_type="application/json",
                type=EVENT_KEY,
            ),
        )
    return message_id


def consume_forever(queue: str, consumer_name: str, callback) -> None:
    """Keep a consumer alive across RabbitMQ startup delays and later broker outages."""
    delay = 1
    while True:
        connection = None
        try:
            connection = connect()
            channel = connection.channel()
            declare_queue(channel, queue)
            channel.basic_qos(prefetch_count=1)
            channel.basic_consume(queue=queue, on_message_callback=callback, auto_ack=False)
            print(f"{datetime.now().astimezone().isoformat(timespec='seconds')} [{consumer_name}] connected; consuming {queue}", flush=True)
            delay = 1
            channel.start_consuming()
            print(f"[{consumer_name}] consumer loop ended; reconnecting", flush=True)
        except KeyboardInterrupt:
            print(f"[{consumer_name}] stopped", flush=True)
            return
        except Exception as error:
            print(
                f"{datetime.now().astimezone().isoformat(timespec='seconds')} [{consumer_name}] "
                f"RabbitMQ unavailable ({type(error).__name__}: {error}); retry in {delay}s",
                flush=True,
            )
        finally:
            if connection is not None and connection.is_open:
                try:
                    connection.close()
                except Exception:
                    pass
        time.sleep(delay)
        delay = min(delay * 2, 30)

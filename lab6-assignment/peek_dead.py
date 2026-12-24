"""Inspect, but do not remove, messages from a durable dead-letter queue."""
from __future__ import annotations

import json
import sys

from messaging import connect


def main() -> None:
    queue = sys.argv[1] if len(sys.argv) > 1 else "exam.notifications.dead"
    with connect() as connection:
        channel = connection.channel()
        held = []
        count = 0
        try:
            while True:
                method, properties, body = channel.basic_get(queue=queue, auto_ack=False)
                if method is None:
                    break
                count += 1
                headers = properties.headers or {}
                xdeath = headers.get("x-death", [{}])
                reason = xdeath[0].get("reason", "unknown") if xdeath else "unknown"
                try:
                    message = json.loads(body.decode("utf-8"))
                    summary = f"message_id={message.get('message_id', properties.message_id)}"
                except (UnicodeDecodeError, json.JSONDecodeError):
                    summary = f"malformed={body[:80]!r}"
                print(f"{count:>3}. reason={reason} attempts={headers.get('x-attempt', 1)} {summary}")
                held.append(method.delivery_tag)
        finally:
            for tag in held:
                channel.basic_nack(delivery_tag=tag, requeue=True)
    print(f"{count} message(s) in {queue} (left in queue)")


if __name__ == "__main__":
    main()

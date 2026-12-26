""""Broker integration test for durable queues, publisher confirms, retry and DLX."""
import json
import time

import pika

from messaging import connect, declare_queue


def get_with_timeout(channel, queue: str, timeout: float = 5.0):
    """Poll briefly because dead-letter routing may complete after the nack frame."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = channel.basic_get(queue=queue, auto_ack=False)
        if result[0] is not None:
            return result
        time.sleep(0.1)
    return channel.basic_get(queue=queue, auto_ack=False)


def main():
    queues = ("exam.notifications", "exam.timetable")
    with connect() as connection:
        channel = connection.channel()
        channel.confirm_delivery()
        for queue in queues:
            declare_queue(channel, queue)
            channel.queue_purge(queue)
            channel.queue_purge(queue + ".dead")

        # Exercise the same safety ordering as the workers: confirmed retry first,
        # ack original only after the broker confirms the replacement.
        for queue in queues:
            event_id = "ci-retry-" + queue.replace(".", "-")
            body = json.dumps({"message_id": event_id}).encode()
            channel.basic_publish(
                exchange="", routing_key=queue, body=body,
                mandatory=True,
                properties=pika.BasicProperties(
                    delivery_mode=pika.DeliveryMode.Persistent,
                    message_id=event_id, headers={"x-attempt": 1},
                ),
            )
            method, props, original = channel.basic_get(queue=queue, auto_ack=False)
            assert method is not None, f"no original message in {queue}"
            assert props.message_id == event_id

            headers = dict(props.headers or {})
            headers["x-attempt"] = 2
            # Publisher confirms are active on this channel; a failure raises before ack.
            channel.basic_publish(
                exchange="", routing_key=queue, body=original, mandatory=True,
                properties=pika.BasicProperties(
                    delivery_mode=pika.DeliveryMode.Persistent,
                    message_id=props.message_id, headers=headers,
                ),
            )
            channel.basic_ack(method.delivery_tag)

            retry_method, retry_props, retry_body = channel.basic_get(queue=queue, auto_ack=False)
            assert retry_method is not None, f"confirmed retry missing from {queue}"
            assert retry_props.message_id == event_id
            assert (retry_props.headers or {}).get("x-attempt") == 2
            assert retry_body == body
            channel.basic_ack(retry_method.delivery_tag)

            # Verify rejected deliveries route to the corresponding durable DLQ.
            poison_id = "ci-poison-" + queue.replace(".", "-")
            channel.basic_publish(
                exchange="", routing_key=queue, body=b"{bad json",
                mandatory=True,
                properties=pika.BasicProperties(
                    delivery_mode=pika.DeliveryMode.Persistent, message_id=poison_id,
                ),
            )
            poison_method, poison_props, _ = channel.basic_get(queue=queue, auto_ack=False)
            assert poison_method is not None, f"poison message missing from {queue}"
            channel.basic_nack(poison_method.delivery_tag, requeue=False)
            dead_method, dead_props, _ = get_with_timeout(channel, queue + ".dead")
            assert dead_method is not None, f"poison message did not reach {queue}.dead within 5 seconds"
            assert dead_props.message_id == poison_id
            channel.basic_ack(dead_method.delivery_tag)

        print("PASS: publisher confirms, retry-before-ack ordering, and both DLQs")
    time.sleep(0.1)


if __name__ == "__main__":
    main()

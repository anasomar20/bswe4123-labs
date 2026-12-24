"""Publish one malformed persistent message to exercise immediate dead-lettering."""
import pika

from messaging import EVENT_KEY, EXCHANGE, connect

with connect() as connection:
    channel = connection.channel()
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.basic_publish(
        exchange=EXCHANGE,
        routing_key=EVENT_KEY,
        body=b"{not valid JSON",
        properties=pika.BasicProperties(
            delivery_mode=pika.DeliveryMode.Persistent,
            message_id="poison-lab6-manual-test",
            content_type="application/json",
        ),
    )
print("published malformed event")

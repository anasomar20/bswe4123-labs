"""Seed the in-memory Room Booking service from inside the Compose network."""
from __future__ import annotations

import os

import httpx

BASE_URL = os.getenv("ROOM_BOOKING_URL", "http://booking:8001").rstrip("/")
COUNT = int(os.getenv("SEED_ROOM_COUNT", "50"))
CAPACITY = int(os.getenv("SEED_ROOM_CAPACITY", "300"))

with httpx.Client(timeout=5.0) as client:
    existing = {room["id"] for room in client.get(f"{BASE_URL}/rooms").raise_for_status().json()}
    created = 0
    for number in range(1, COUNT + 1):
        room_id = f"R{number:03d}"
        if room_id in existing:
            continue
        response = client.post(
            f"{BASE_URL}/rooms",
            json={"id": room_id, "building": "Lab 7 Test Building", "capacity": CAPACITY},
        )
        response.raise_for_status()
        created += 1
    total = len(client.get(f"{BASE_URL}/rooms").raise_for_status().json())

print(f"Seeded {created} room(s); {total} room(s) available at {BASE_URL}")

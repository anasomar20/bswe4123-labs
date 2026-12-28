"""Show per-replica in-memory state when booking is scaled beyond one copy."""
from __future__ import annotations

import os
import socket
from collections import Counter, defaultdict

import httpx

BASE_URL = os.getenv("ROOM_BOOKING_URL", "http://booking:8001").rstrip("/")
EXAM_ID = os.getenv("PROBE_EXAM_ID", "EXAM-001")
ROUNDS = int(os.getenv("PROBE_ROUNDS", "36"))

ips = sorted({item[4][0] for item in socket.getaddrinfo("booking", 8001, socket.AF_INET)})
print(f"booking DNS addresses: {', '.join(ips)}")
state_by_container: dict[str, set[tuple[int, int]]] = defaultdict(set)
booking_status: Counter[tuple[str, int]] = Counter()
for _ in range(ROUNDS):
    health = httpx.get(f"{BASE_URL}/health/ready", timeout=3)
    health.raise_for_status()
    snapshot = health.json()
    state_by_container[snapshot["container"]].add((snapshot["rooms"], snapshot["bookings"]))

    response = httpx.get(f"{BASE_URL}/bookings/exam-{EXAM_ID}", timeout=3)
    instance = response.headers.get("X-Service-Instance", "unknown")
    booking_status[(instance, response.status_code)] += 1

print("Room counts observed by container:")
for container, snapshots in sorted(state_by_container.items()):
    print(f"  {container}: {sorted(snapshots)}")
print(f"GET /bookings/exam-{EXAM_ID} by replica and HTTP status:")
for (container, status), count in sorted(booking_status.items()):
    print(f"  {container}: HTTP {status} x {count}")
print("If containers have different room/booking counts or the same booking returns 200 on one replica and 404 on another, in-memory state is not safe to scale.")

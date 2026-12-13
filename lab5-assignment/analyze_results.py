"""Summarize Lab5 JSONL timings and print one end-to-end trace."""
import argparse
import json
from collections import defaultdict
from pathlib import Path


def load(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def percentile(values, p):
    ordered = sorted(values)
    if not ordered:
        return None
    index = max(0, min(len(ordered) - 1, round((p / 100) * (len(ordered) - 1))))
    return ordered[index]


def show_metric(label, samples):
    p50, p95 = percentile(samples, 50), percentile(samples, 95)
    if p50 is None:
        print(f"{label:22} no samples")
    else:
        print(f"{label:22} n={len(samples):>2}  p50={p50:.2f} ms  p95={p95:.2f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", default="client.jsonl")
    parser.add_argument("--scheduler", default="scheduler.jsonl")
    parser.add_argument("--booking", default="booking.jsonl")
    parser.add_argument("--trail", help="print all log rows for this X-Request-ID after the summary")
    args = parser.parse_args()

    client_rows, scheduler_rows, booking_rows = map(load, (args.client, args.scheduler, args.booking))
    client_rows = [row for row in client_rows if row.get("event") == "request"
                   and row.get("method") == "POST" and row.get("path") == "/exams"
                   and row.get("status_code", 500) < 300]
    request_ids = {row.get("request_id") for row in client_rows}
    client_times = [float(row["duration_ms"]) for row in client_rows if "duration_ms" in row]

    scheduler_by_id = defaultdict(float)
    for row in scheduler_rows:
        if (row.get("event") == "request" and row.get("method") == "POST"
                and row.get("path") == "/exams" and row.get("request_id") in request_ids
                and "duration_ms" in row):
            scheduler_by_id[row["request_id"]] += float(row["duration_ms"])

    booking_by_id = defaultdict(float)
    for row in booking_rows:
        if (row.get("event") == "request" and row.get("request_id") in request_ids
                and "duration_ms" in row):
            booking_by_id[row["request_id"]] += float(row["duration_ms"])

    print("Grouped by exam operation/request ID; service attempt durations are summed per ID.")
    show_metric("Client POST /exams", client_times)
    show_metric("Scheduler POST /exams", list(scheduler_by_id.values()))
    show_metric("Room Booking total", list(booking_by_id.values()))
    print(f"Successful client operations included: {len(client_rows)}")

    if args.trail:
        all_rows = client_rows + scheduler_rows + booking_rows
        selected = [row for row in all_rows if row.get("request_id") == args.trail]
        selected.sort(key=lambda row: row.get("time", ""))
        print(f"\nTRACE {args.trail} ({len(selected)} rows)")
        for row in selected:
            print(json.dumps(row, ensure_ascii=False, sort_keys=True))
        if not selected:
            print("No matching rows found; check the log paths and request ID.")


if __name__ == "__main__":
    main()

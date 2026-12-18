# tools/burst.py
"""Sends a burst of bookings as fast as it can, then reads GET /stats.

P12c: there is no queue to measure any more. The confirmation is a row written in the booking's own
transaction (the outbox), and the relay carries it to the broker outside the request, so nothing can
be dropped for being too busy and no booking waits for an email. What the burst measures now is the
cost of the saga itself: three commits a booking - hold, charge the card, confirm - with a round trip
to the card company in the middle.

python tools/burst.py

Every booking is for a different room and night - R7 and R8, one night each, 1 to 15 December -
so all 30 are legal under P09's exclusion constraint and nothing is refused for overlapping. Each
guest has an account with enough money in db/payments.sql, so the deposits are all accepted too:
anything refused here is worth reading the app's output for.

A slow mail server no longer slows a booking down at all: HOTEL_EMAIL_SECONDS=1 only slows the email
service's own loop, away from the request.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

BASE = "http://localhost:5080"
BURST = 30


def book(night: int, room: str) -> tuple[int, float]:
    body = {
        "guestName": f"Guest{night}{room}", "guestEmail": f"guest{night}{room}@example.com",
        "room": room, "checkIn": f"2026-12-{night:02d}", "checkOut": f"2026-12-{night + 1:02d}",
    }
    request = urllib.request.Request(f"{BASE}/reservations", method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request) as response:
            response.read()
            return response.status, time.monotonic() - started
    except urllib.error.HTTPError as error:
        error.read()
        return error.code, time.monotonic() - started


def main() -> None:
    print(f"Sending {BURST} bookings, one after another...")
    print()
    accepted = rejected = 0
    slowest = 0.0
    started = time.monotonic()
    for index in range(BURST):
        night, room = 1 + index // 2, "R7" if index % 2 == 0 else "R8"
        status, seconds = book(night, room)
        slowest = max(slowest, seconds)
        if status == 201:
            accepted += 1
        else:
            rejected += 1
    total = time.monotonic() - started

    print(f"Accepted: {accepted}")
    print(f"Rejected: {rejected}")
    print(f"Slowest booking: {slowest * 1000:.0f} ms" if slowest < 1 else f"Slowest booking: {slowest:.2f} s")
    print(f"Total: {total:.1f} s")
    print()
    with urllib.request.urlopen(f"{BASE}/stats") as response:
        print("GET /stats")
        print(response.read().decode())


if __name__ == "__main__":
    main()

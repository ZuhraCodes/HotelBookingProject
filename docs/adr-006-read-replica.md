# ADR-006: reads that may be a moment old go to a replica

## Status
Accepted (P12), 6 December 2026. Extends ADR-002 (the cache) and ADR-003 (the booking rule).

## Context
The hotel app sends every read and every write to one PostgreSQL. Reads far outnumber writes:
every booking is preceded by searches, and every booking page is refreshed. A second PostgreSQL
that copies the first (a replica) can take the reads - but it copies a moment later.

Measured on my laptop (`docs/replica-lag.md`): the replica was caught up when nothing was
happening, and about **113-190 ms** behind until it had applied a burst of 200 000 rows. Straight
after such a burst it was 32 MB behind while `replay_lag` still reported the old 1.9 ms, so
`bytes_behind` is the number to trust at that moment.

A guest who books and refreshes inside that moment is told her booking does not exist. We
reproduced exactly that by pausing the replica's replay: the booking answered `201 R101`, and the
refresh answered `404 NotFound` with `Hotel-Read-From: replica`.

## Decision
**Writes, and every read inside a write, go to the primary**: the overlap pre-check, the
idempotency key claim and the INSERT all run in the booking's one transaction there (ADR-003,
ADR-005).

**Reads that may be a moment old go to the replica:**

- `GET /rooms/availability`, on a cache miss
- `GET /reservations/{id}`, the guest's booking page

**Except for a guest who has just written.** A booking (201) or a cancel (204) sets the cookie
`hotel-wrote-at` with the time of the write; for **5 seconds** after it, that client's reads go to
the primary. Five seconds is about thirty times the worst lag measured, and a few thousand times
the lag after a single booking.

If the replica is stopped, restarting or refusing connections, the read is asked again on the
primary. Every read answers with `Hotel-Read-From: primary` or `replica`, which is diagnostic only.

The primary **does not wait** for the replica before it confirms a booking (asynchronous
replication).

Where each read goes, in one table:

| Read | Cookie younger than 5 s | No cookie, or older |
| --- | --- | --- |
| `GET /reservations/{id}` | primary | replica |
| A search that misses the cache | primary, and its answer goes into Redis | replica |
| A search that hits the cache | Redis, as since ADR-002 | Redis, as since ADR-002 |
| Anything inside a booking or a cancel | primary, in its transaction | primary, in its transaction |

## Consequences
The replica takes every read except those of guests who wrote in the last five seconds. **A guest
always sees her own booking and her own cancel on the device she made them from** - verified with
the replica's replay paused: her refresh answered 200 from the primary while everybody else's
answered 404 from the replica.

Someone else may see the hotel up to the replica's lag behind. **A search that misses the cache
straight after a booking can read the replica before it has that booking and put that answer into
Redis, where it stays for the cache's 30 seconds.** A guest who acts on it is refused with 409 by
the primary's exclusion constraint, so the room is never sold twice - she is told late. That cached
answer reaches the guest who booked too: her search with the cookie still asks Redis first. Her
booking page is never cached, so it is always right.

**The promise belongs to the device.** Maya on her laptop has no cookie and reads the replica like
anybody else. The cookie is `httponly` and `samesite=lax`, and a cookie this server cannot read is
treated as no cookie - the worst a forged one can do is send its own reads to the primary.

**Five seconds is a guess about the future.** A replica that falls further behind than that - a
long burst, a replica restarting after a crash - breaks the promise again, and nothing in the app
notices.

A replica that takes the connection and then never answers - frozen, or behind a network that drops
packets silently - is **not detected**. Reads sent to it wait, and in Python, where waiting reads
hold threads the bookings also need, that can stall the bookings too. Limiting that wait is a
timeout; P12 does not add one.

**If the primary is lost, bookings the replica had not received yet are lost with it**, and the
guest was told they were made. A replica for reads does not protect bookings.

One more database to run, one more connection string, and a header on every read that is useful in
the lab and must not become something clients build on.

## Rejected
**Every read on the primary.** Correct, and the replica does nothing. This is what P11 did, and it
is the thing being changed.

**Waiting for the replica before confirming (`synchronous_commit = remote_apply`).** No read is
ever stale - we checked: a booking read back straight away with no cookie answered from the replica.
But every booking waits for a second machine (0.57-1.52 ms per commit here, a network round trip
between two cities), and **while the replica is down no booking is confirmed at all**: Step 5's
booking waited at `SyncRep` until curl gave up after 10 seconds with no answer, while
`count(*) = 0`. When the replica came back the count was 1 - the booking had been saved, and the
guest was never told.

**Remembering the guest's last write position (the LSN) and using the replica only once it has
replayed that far.** Precise, and no window to guess. It needs a query to the replica on every read
and the position carried in the cookie; worth it when five seconds turns out to be too long or too
short to be safe.

**Routing by endpoint alone, with no cookie.** Simpler, and it is exactly the bug: the booking page
is the read most likely to follow a write.

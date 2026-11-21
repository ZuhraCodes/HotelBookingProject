# ADR-002: Cache the free-room search in Redis

Status: Accepted, 21 November 2026

## Context
Every search asks PostgreSQL once per room. Measured with the measurement tool:
1,000 searches for 12–14 Nov cost 2,000 database queries with the hotel's two rooms
(docs/cache-experiment.md). The capacity estimate expects 3.33 searches a second at the
peak, which is 133 queries a second with 40 rooms (docs/capacity.md). A search answer
changes only when someone books or cancels, so almost all of that work computes an
answer we already had. S6 asks for at least 20% less energy per 1,000 searches, and
S1 asks for p95 ≤ 1 second with 200 guests searching in a minute. The booking rule (S2)
must never depend on an old copy: a room may not be sold twice.

## Decision
Cache-aside in Redis for `GET /rooms/availability` only. The key is
`availability:v{version}:{checkIn}:{checkOut}`, the value is the free room numbers in
text order (such as `R7,R8`), and the TTL is 30 seconds. The search reads Redis first;
only on a miss does it ask PostgreSQL, and then it keeps a copy. A successful booking
or cancel raises `availability:version`, which makes every older copy unreachable at
once. `POST /reservations` and `DELETE /reservations/{id}` never read the cache:
PostgreSQL is the source of truth.

## Alternatives considered
- **No cache:** always fresh and simplest, but every search costs one query per room —
  2,000 queries for 1,000 searches, and 133 a second at the estimated peak.
- **TTL only (no invalidation):** simple, and a wrong copy heals by itself, but a search
  can show a booked room for up to 30 seconds. We saw this (docs/cache-experiment.md,
  "Stale result").
- **Invalidation only (no TTL):** fresh after every change, but one missed invalidation —
  a crash between the save and the INCR, for example — keeps a wrong copy for as long as
  the key lives. Both together is why we chose both.
- **Caching the booking check too:** rejected. It would put the booking rule on a copy,
  and that is exactly what S2 forbids.

## Consequences
+ 1,000 searches for the same stay cost 2 database queries instead of 2,000, and the
  average fell from 1.6 ms to 0.6 ms, p95 from 1.7 ms to 0.7 ms
  (docs/cache-experiment.md). Both runs meet S1 already; the saving is in the database
  work, which is what the peak would break.
+ If an invalidation is ever missed, the copy is wrong for at most 30 seconds, not
  forever.
+ Booking and cancelling are unchanged, so the booking rule is exactly as safe as in P07.
- Every booking empties every cached search, not only the stay that was booked: in a busy
  sale the hit rate falls, because the version is raised for all keys at once.
- A hot key: at New Year one key answers almost every search. If Redis loses it, all
  those searches reach PostgreSQL at the same moment.
- Redis is one more program to run. While it is down, searches get no answer, and a
  booking or cancel is saved but answers with an error, because the version cannot be
  raised. There is no fallback to PostgreSQL yet.
- Two misses at the same moment both ask PostgreSQL and both write the same copy.
- A search can still be up to 30 seconds old even when nothing is missed, because a copy
  that was made before a booking in another app instance is only invalidated through the
  shared version key.

## Revisit when
Bookings, not searches, limit the app (P09), or the hit rate measured under load (P23)
is much lower than in docs/cache-experiment.md — a busy sale with many bookings is the
case to watch, because every booking raises the version. Also revisit if the hotel ever
needs a search answer that is guaranteed fresh, in which case the TTL and the cache-aside
read would have to change, not the booking path.

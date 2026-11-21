# Cache experiment: the free-room search

PostgreSQL is the source of truth. Redis keeps copies of search answers for 30 seconds.

## Measurements

1,000 searches for 12–14 Nov, one after another, with the measurement tool
(`python tools/measure.py`). Times from one laptop; yours will differ.

| Run | Searches | Database queries | Cache hits | Average | p95 |
|---|---|---|---|---|---|
| No cache | 1,000 | 2,000 | 0 | 1.6 ms | 1.7 ms |
| Cache-aside, TTL 30 s | 1,000 | 2 | 999 | 0.6 ms | 0.7 ms |

S1 asks for p95 ≤ 1 second: both runs meet it here, with two rooms and one user.
The cache removes 1,998 of 2,000 database queries. With 40 rooms it would remove
39,960 of 40,000.

The whole run also got faster: 1.6 s total without the cache, 0.6 s with it. Only
the first of the 1,000 searches was a miss, so 999 of them stopped at Redis and
never reached PostgreSQL.

## Stale result (Step 5, before invalidation)

1. Empty cache. Search 12–14 Nov: R7 and R8 (a miss: the answer is cached for 30 s).
2. Maya books R7 for 12–14 Nov: 201 R101.
3. Search again within 30 s: R7 and R8. STALE: R7 is booked, but the copy in Redis
   is the answer from before the booking, and nothing told Redis about it.
4. Omar asks for R7 for 13–15 Nov: 409 Unavailable. Booking reads PostgreSQL,
   not the cache, so the booking rule still holds. The guest is misled by the
   search, but no room is sold twice.

Without invalidation the copy stays wrong until its 30 seconds are over.

## After invalidation (Step 6)

A successful `POST /reservations` and a 204 `DELETE /reservations/{id}` raise
`availability:version` after the unit of work has saved the change. Every later
search builds a key with the new version, misses, and asks PostgreSQL. The same
four requests now answer:

1. Search 12–14 Nov: R7 and R8 (a miss, cached as `availability:v0:2026-11-12:2026-11-14`).
2. Maya books R7: 201 R101, and the version goes from 0 to 1.
3. Search again: only R8. Fresh: the old copy under v0 can no longer be reached.
4. Omar asks for R7 for 13–15 Nov: 409 Unavailable, as before.

`redis-cli KEYS "availability:*"` shows both keys for a while — the unreachable
v0 copy next to the v1 copy — and the v0 one disappears when its TTL ends.
The two cache tests in `test_api.py` keep this: the second search is a hit
(`{"searches":2,"databaseQueries":2,"cacheHits":1,"cacheMisses":1}`), and a
booking followed by a cancel makes the next search fresh again.

## Hot key and the next bottleneck (Step 7)

- New Year: everyone searches 31 Dec–2 Jan, so one key answers almost every search:
  `availability:v{version}:2026-12-31:2027-01-02`. Measured: 1,000 searches for those
  dates cost 2 database queries, 999 hits, 1 miss, average 0.6 ms and p95 0.7 ms —
  the same as any other stay, because one key carries all of them. That key is hot:
  if Redis loses it, all 1,000 searches go to PostgreSQL at once.
- Every booking raises the version, so in a busy sale each booking throws that copy
  away and the next search asks PostgreSQL again. Measured: after booking R7 for
  31 Dec–2 Jan (201 R102) the version went from 0 to 1, and the next search was a
  miss that answered only R8.
- Searches now cost Redis, not PostgreSQL. What is left for PostgreSQL is
  `POST /reservations`: 3 questions per booking, and they must be exact.
  That is the next bottleneck: P09.
- The P03 race is still there. Two bookings for R7 that arrive at the same moment can
  both pass the check, because the check and the save are two separate steps in
  PostgreSQL. The cache changes nothing about this: booking never reads the cache.

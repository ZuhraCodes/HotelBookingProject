# Capacity estimate: hotel booking app

These are estimates from assumptions, not measurements. P08 measures the real app.

## Assumptions
| Assumption | Value | Reason |
|---|---|---|
| Visitors per day | 1,440 | the booking page today: about one visitor a minute |
| Searches per visitor | 20 | guests try several dates |
| Bookings per day | 20 | 40 rooms, most stays are two nights |
| Peak factor | 10 | Friday evenings and holiday sales |
| Queries per search | 40 | FindFreeRooms asks once per room |

## Results
| Number | Calculation | Result |
|---|---|---|
| Searches, average | 28,800 ÷ 86,400 s | 0.33 per second |
| Searches, peak | 0.33 × 10 | 3.33 per second = 200 a minute (S1) |
| Database queries, peak | 3.33 × 40 rooms | 133 per second |
| Storage | 20 × 365 × 600 bytes | 4.38 MB a year |
| Bandwidth, peak | 3.33 × 2 KB and 0.17 × 2 MB | search 6.67 KB/s, photos 333 KB/s |

## Measured in P08
Both open lines are answered now, with the measurement tool against the running app
(docs/cache-experiment.md). These are measurements, not estimates.

- p95 of 1,000 searches for 12–14 Nov, target ≤ 1 s (S1): **1.7 ms without the cache,
  0.7 ms with cache-aside and TTL 30 s.** Both meet S1 by a wide margin, but with two
  rooms and one user on one laptop, not 200 guests and 40 rooms.
- Database queries per search (GET /stats): **2 per search without the cache** (one per
  room, so 2,000 for 1,000 searches — the estimate above assumed 40 per search with 40
  rooms, and that shape is confirmed). **With the cache: 2 queries for all 1,000 searches**,
  999 hits and 1 miss, so about 0.002 per search while a copy is warm.

The estimate's assumption "queries per search = number of rooms" held exactly. What the
estimate could not say is that almost all of that work is repeated: the answer changes
only when someone books or cancels, which is why the cache removes 1,998 of 2,000 queries.

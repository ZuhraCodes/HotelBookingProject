# P03 design notes

## Why design before code
Low-level design decides which classes the app has, what data each class keeps and which methods it has, and which class calls which — before we type the code, so a rule like the overlap check is written once and reused everywhere.

## Where the methods live
- `Cancel()` lives in **Reservation**, because cancelling only changes the reservation's own status (Confirmed → Cancelled) and only the reservation knows its status.
- `HasOverlap(room, stay)` lives in **ReservationStore**, because only the store can see all the reservations and ask each one whether it blocks the room.

## Activity traces
- **Omar, R7, 13–15 November** (Maya has 12–14): First diamond: is check-out after check-in? Yes. Second diamond: does a Confirmed booking share a night? Yes, the 13th. The request ends at "Unavailable · save nothing".
- **Nora, R7, 14–16 November** (Maya has 12–14): First diamond: is check-out after check-in? Yes. Second diamond: does a Confirmed booking share a night? No (Maya checks out on the 14th). The reservation is saved as Confirmed, the email is sent and the request ends at "Accepted + reservation id" (R102).
- **Omar, R8, 15–15 November**: First diamond: is check-out after check-in? No (15 is not after 15). The request ends at "InvalidDates · save nothing"; the second diamond is never reached.

## Prediction
Nora R7 14–16 Nov → **Accepted R102**, because she does not share a night with Maya (12–14) and she is the second reservation saved in the store (Omar was refused).
Result: correct — the program printed "Nora books R7 14-16 Nov: Accepted R102".

## The race
Prediction: R7 will have **2** Confirmed reservations for 12–14 November, because both requests check before either one saves.

Result: the program printed "Maya: Accepted R101", "Omar: Accepted R102" and "Confirmed reservations for R7 on 12-14 Nov: 2" — a double booking.
What happened: both requests called `has_overlap` while the store was still empty, so both got "false" and both saved a Confirmed reservation for the same room and nights. The problem appears in `reserve` between the check `self.store.has_overlap(room, stay)` and the act `self.store.save(reservation)` — another request can change the answer in that gap (check-then-act race condition).

# P04 design notes

## Refactoring
Refactoring changes how the code is organised (names, files, which class depends on which) but must not change what the app does: every input gives exactly the same output as before.

Must stay the same:
- The tests from Step 2: all 6 still pass after every move.
- The demo output: the same nine lines as in P03.
- The race demo: still "Double booking!" — refactoring does not fix bugs.

## What our code breaks
- BookingService asks for exactly ReservationStore (D: dependency inversion).
  In P07 we would have to edit BookingService just to use a database.
- BookingService asks for exactly EmailSender (D and O: dependency inversion, open/closed).
  To add SMS confirmations we would have to open BookingService and change its constructor and `reserve()`, and in tests we cannot replace the sender with one that fails, so we cannot prove a failed email keeps the booking.
- All nine classes live in one file, `hotel_booking.py` (S: single responsibility).
  Every change — a date rule, storage, sending — touches the same file, and code is hard to find.

## Proof
- Tests: `python -m unittest -v` → 6 tests passed (OK) after the refactoring, and no test body changed (only `new_service()` and the import line).
- Demo: `python main.py` → the same nine lines as in P03 (compared line by line, no difference).
- Race: `python main.py --race` → still double-booked: "Maya: Accepted R101", "Omar: Accepted R102", "Confirmed reservations for R7 on 12-14 Nov: 2" — refactoring did not fix the bug (P09 fixes it).

# P06 design notes

## Before
- Tests: `python -m unittest -v` → 8 tests passed (OK) on the P04 code.
- Demo: `python main.py` → the same nine lines as in P04 (R7, R8 free; Accepted R101; Unavailable; Accepted R102; InvalidDates; R8 free; cancel True; R7, R8 free; 2 emails).
- Race: `python main.py --race` → "Confirmed reservations for R7 on 12-14 Nov: 2" — still "Double booking!".

## Modules

| Module | Public contract (others may use) | Internal code (only the module, the wiring and the tests) |
|---|---|---|
| Rooms | `Room`, the room catalog promise (`RoomCatalog`) | `InMemoryRoomCatalog` |
| Reservations | `BookingService`, `BookingResult`, `Reservation`, `DateRange`, `Guest`, `ReservationStatus`, the store promise (`ReservationStore`) | `InMemoryReservationStore` |
| Payments | `PaymentStatus`, the payment service promise (`PaymentService`) | `SimulatedPaymentService` |
| Notifications | `Confirmation`, the notification sender promise (`NotificationSender`) | `EmailNotificationSender`, `SmsNotificationSender` |

Python marks internal code with a package per module and an `internal.py` inside it:
`hotel_booking/rooms/__init__.py`, `catalog.py`, `internal.py`.

Notifications got its own `Confirmation` message (the five fields of the
`ReservationConfirmed` event from docs/contexts.md), so it no longer needs the
`Reservation` class and the two modules do not depend on each other in a circle.

## Architecture rules

| Rule | In plain words | Why |
|---|---|---|
| 1 · Reservations uses only the public contracts of other modules | `BookingService` may use the Notifications contract, never the email sender. | Notifications can change how it sends without touching booking. |
| 2 · Rooms does not depend on any other module | Rooms knows nothing about reservations, money or messages. | Rooms is the base everything else builds on. |
| 3 · Payments and Notifications do not depend on Reservations | The arrows point one way, from Reservations outwards. | No dependency circle, ever. |

Checked with import-linter: the three contracts in `pyproject.toml`, run with `lint-imports`.

## Broken on purpose
Added `from hotel_booking.notifications.internal import EmailNotificationSender` to
`hotel_booking/reservations/booking.py`.

Prediction: rule 1 fails and names `booking.py` and the internal sender. Correct.

The 8 behaviour tests stayed green (the app still works); only rule 1 failed:

```
Reservations uses only the public contracts of other modules BROKEN
hotel_booking.reservations is not allowed to import hotel_booking.notifications.internal:
-   hotel_booking.reservations.booking -> hotel_booking.notifications.internal (l.8)
Contracts: 2 kept, 1 broken.
```

The line was removed again and all checks are green. An architecture check sees a
problem in the structure that the behaviour tests cannot see.

## After
- Tests: `python -m unittest -v` → the same 8 tests passed (OK); only the imports and the fake sender (it now receives a `Confirmation` and records `confirmation.reservation_id`) changed.
- Demo: `python main.py` → the same nine lines as in "Before", compared line by line, no difference.
- Race: `python main.py --race` → still "Double booking!" with 2 Confirmed reservations — moving code into modules does not fix bugs (P09 fixes it).
- New: `lint-imports` → "Contracts: 3 kept, 0 broken." 11 green checks in total.

# P07 design notes

## API decisions

- **In which order do the free rooms come?** In text order of the room number, so R10 comes
  before R7. The `after` cursor compares text in the same way, which is why paging never skips
  or repeats a room: a page always asks for the rooms whose number sorts after the last one the
  client has already seen.
- **Which key does a client compare?** `title` — the five fixed names `Unavailable`,
  `InvalidDates`, `UnknownRoom`, `InvalidRequest` and `NotFound`. `detail` is a sentence written
  for people and we may reword it at any time, so no client is allowed to depend on it.
- **Is the room type a fixed list?** No. The type is catalog data that comes from the `rooms`
  table, such as Standard or Deluxe. If the hotel adds a Suite tomorrow it is one new row, and
  neither the contract nor the code has to change.

## API tests

| Test | Request | Expected answer |
|---|---|---|
| Search | `GET /rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14` | 200 with exactly `{"checkIn":"2026-11-12","checkOut":"2026-11-14","rooms":[{"number":"R7","type":"Standard"},{"number":"R8","type":"Deluxe"}],"next":null}` |
| Book, then book again | `POST /reservations` Maya R7 12–14 Nov, then Omar R7 13–15 Nov | 201 `{"id":"R101","status":"Confirmed","notificationFailed":false}`, then 409 with title `Unavailable` |
| Wrong dates | `POST /reservations` R8 with checkOut equal to checkIn | 400 as `application/problem+json`, title `InvalidDates` |
| Cancel twice | `POST /reservations` Maya, then `DELETE /reservations/R101` twice | 204, then 404 with title `NotFound` |

The four tests run through FastAPI's `TestClient` against the in-memory store: no server, no
database, about a second. The architecture checks still pass, because the new PostgreSQL classes
live in the modules' internal code and only the wiring names them.

## After

- **Checks:** `python -m unittest` → 12 tests OK (8 behaviour + 4 API), and `lint-imports` →
  "Contracts: 3 kept, 0 broken." 15 green checks. `--demo` and `--race` print the same lines as
  in P06, and the race still double-books: 2 Confirmed reservations for R7 (P09 fixes it).
- **The seven answers:** all seven requests of docs/api-check.md matched the expected status and
  body exactly — 200 with R7 and R8, 201 R101, 409 Unavailable, 400 InvalidDates, 200 with only
  R8, 204, and 404 NotFound. `&limit=1` answered one room and `"next":"R7"`.
- **The restart check:** Maya booked R7 again (201 R102), the app was stopped and started again,
  and the search still answered only R8. The `reservations` table holds R101 Cancelled and R102
  Confirmed, so the booking lives in PostgreSQL and not in the app's memory.

# P08 design notes

## Cache rule

- **Booking never reads the cache.** `POST /reservations` and `DELETE /reservations/{id}`
  always ask PostgreSQL, because PostgreSQL is the source of truth and the booking rule
  (S2) may not depend on a copy. Only `GET /rooms/availability` reads Redis.
- The search is cache-aside: Redis first, PostgreSQL only on a miss, then keep the free
  room numbers for 30 seconds under `availability:v{version}:{checkIn}:{checkOut}`.
- A successful booking or cancel raises `availability:version` after the unit of work has
  saved the change, so every older copy becomes unreachable at once. A 409, a 400 or a 404
  changes nothing, because nothing was saved.
- The TTL is the safety net: if an invalidation is ever missed, a copy is wrong for at most
  30 seconds.
- `GET /stats` counts searches, database queries, cache hits and cache misses for the
  running app only. Each instance has its own counters, and they start at 0 at every start.

## After

- **Checks:** `python -m unittest` -> 14 tests OK (8 behaviour + 6 API, two of them new
  cache tests), and `lint-imports` -> "Contracts: 3 kept, 0 broken." 17 green checks.
  `--demo` and `--race` print the same lines as in P06, and the race still double-books:
  2 Confirmed reservations for R7 (P09 fixes it).
- **The two measurements:** 1,000 searches for 12-14 Nov cost 2,000 database queries,
  average 1.6 ms and p95 1.7 ms without the cache; with cache-aside and TTL 30 s the same
  1,000 searches cost 2 queries, 999 hits and 1 miss, average 0.6 ms and p95 0.7 ms. The
  cache removes 1,998 of 2,000 queries; with 40 rooms it would remove 39,960 of 40,000
  (docs/cache-experiment.md). Both runs meet S1 (p95 <= 1 s) with two rooms and one user.
- **The stale result and its fix:** with the cache but without invalidation, a search right
  after Maya booked R7 still listed R7, and it stayed wrong for the rest of the 30 seconds;
  Omar's request for R7 was still refused with 409, because booking reads PostgreSQL. Raising
  `availability:version` on every saved change fixed it: the same third search now answers
  only R8, and the second cache test fails if the invalidate line is removed from POST.

# P09 design notes

## The bug the tests could not see

All 17 P08 checks passed while the app happily sold R7 twice, because every one of them
sends one request at a time. The booking rule was kept by `BookingService.reserve`, which
checks for an overlap and then saves - two statements, with a gap another transaction fits
into. `tools/race_http.py` sends two bookings 500 ms apart with `HOTEL_SLOW_STEP=1`, and
the gap is wide enough to land in every run. The full trace is in `docs/interleaving.md`.

## Where a rule has to live

Whatever must be true for everybody has to be enforced where everybody meets. An
in-process lock is a promise about one process's threads: Step 4 started a second copy of
the app on port 5081 against the same database, and the double booking came straight back
with no code change at all. The database is the only place both instances share, so the
rule lives there.

## Four repairs, and the one we kept

- **In-process lock** (list store): correct in one process, worthless in two.
- **`SELECT ... FOR UPDATE` on a guard row**: correct; the loser waited 0.91 s.
- **Optimistic version check**: correct; nobody waited, the loser did its work twice.
- **Exclusion constraint**: correct, and the only one no code path can forget. Kept.

The pre-check stays in front of the constraint so the ordinary case still answers a clean,
readable `409 Unavailable` instead of a database error. `PostgresReservationStore`
recognises SQLSTATE 23P01 on `reservations_no_overlap`, raises `OverlapRejected`, and
`BookingService` answers `Unavailable`. The `INSERT` runs inside a SAVEPOINT so a refused
insert rolls back only that statement. ADR-003 records the decision and its costs.

## Two smaller decisions

- **Ids come from a sequence.** `R` plus the row count is itself a race: two requests that
  count before either saves both get R101, and the second `INSERT` fails on the primary key
  instead of on the booking rule - which would hide the bug we were hunting. `nextval` never
  hands the same number to two callers.
- **`next_reservation_id` is counted in `GET /stats`.** It is one more question the store
  sends to PostgreSQL, and the contract in `docs/openapi.yaml` says `databaseQueries` counts
  every one of them. A booking therefore reports one query more than it did in P08.

## After

- **Checks:** `python -m unittest` -> 16 tests OK (8 behaviour + 8 API, two of them new
  concurrency tests), and `lint-imports` -> "Contracts: 3 kept, 0 broken." 19 green checks.
- **The race, before and after:** with two instances and no constraint, two 201s and two
  Confirmed rows for R7. With the constraint, one 201 and one 409, and one Confirmed row.
- **`python main.py --race`** now prints "Only one guest has R7." instead of "Double
  booking!", because the list store checks and appends under its lock.
- **The direct `INSERT` in psql** is refused by the constraint, which is the whole point:
  the rule no longer depends on anybody remembering it.
- **Still open for P10:** the confirmation email is still sent inside the request.

# P10 design notes

## What the email was costing

Sending the confirmation inside the request made a ~3 ms booking take 1.018 s, and thirty bookings
take 30.2 s. The room is the guest's the moment the reservation commits; everything after that is
the guest waiting to be told something they have already been told. Measurements in
`docs/queue-trace.md`.

## The five shapes rejected, and why

Each reason is a property of the work, not of a library.

- **Unbounded queue** - there is no limit, so the limit becomes the machine's memory, chosen by
  accident at the worst moment. Measured: 30 bookings left 29 jobs in memory; 30,000 would have
  killed the process and taken the bookings with it.
- **Actor per room** - it would serialise bookings per room and so move the booking rule out of the
  database, which ADR-003 has just decided against.
- **Reactive pipeline** - built for many stages with backpressure in the protocol; there is only
  one stage here.
- **Fork-join** - splits one piece of work into parts and waits for all of them; the email is not
  part of the booking and nobody waits for it.
- **Structured concurrency** - guarantees work cannot outlive its scope, and the whole point here is
  that the email outlives the request.
- **Software transactional memory** - composes shared in-memory state without locks; there is no
  shared state to compose, and the queue is already thread-safe.

## The shape kept, and its limit

**A bounded in-memory queue with one worker and counted rejections** - the simplest shape that has
a limit, which is the right size of design for one fire-and-forget stage.

What it still cannot do: survive the process dying. `kill -9` loses everything queued, and no
counter changes and nothing is logged. The durable answer is the transactional outbox (P17).

## Two smaller decisions

- **Refuse, do not wait.** When the queue is full the confirmation is counted as `rejected` and the
  request carries on. Waiting would reintroduce exactly the delay the queue exists to remove, and a
  silent drop would make a struggling queue look like a healthy one.
- **The Api reads the counters through the Notifications contract.** `NotificationCounts` is part of
  the module's public contract, so `api.py` never imports `notifications.internal` and the L03
  boundary holds. `GET /stats` only carries the four numbers when the app is wired with a queue.

## After

- **Checks:** `python -m unittest` -> 19 tests OK (8 behaviour + 11 API, three of them new queue
  tests), and `lint-imports` -> "Contracts: 3 kept, 0 broken." 22 green checks.
- **Before and after:** one booking 1.018 s -> 0.018 s; thirty bookings 30.2 s -> 0.1 s.
- **Bounded burst:** accepted 11, rejected 19, queued 10, and eleven seconds later completed 11,
  queued 0.
- **Shutdown:** with the drain, accepted 11 = completed 11, queued 0. Without it, completed 3 and
  queued 8 - still counted honestly, and lost the instant the process exits.
- **Also fixed today:** `db/init.sql` had never been updated for P09, so a freshly created database
  had neither the `reservation_ids` sequence nor the `reservations_no_overlap` constraint. Both are
  now in the file.

# P11 design notes

## The bug the tests could not see

The Step 1 test sends Maya's booking for R7, 12-14 November with `Idempotency-Key: k-7f3a`, ignores
the reply as her phone did in the tunnel, and sends the identical request again. It asserts both
answers are 201 with the same body and that exactly one reservation exists. **Against the P10 app
the second answer was 409 Unavailable** - P09's exclusion constraint refusing Maya the room Maya had
just booked. All 22 earlier checks passed throughout, because every one of them sends a request once.

## What the duplicate-key error means now

A unique violation on the key INSERT (SQLSTATE 23505) is **not a failure to handle away; it is the
signal**. It means this exact request has been seen before, so the server does not book: it rolls
back to the savepoint it set just before the INSERT, reads the row stored under the key, and answers
with the reservation that row names. Only 23505 is caught - anything broader would hide real faults
behind a cheerful 201.

## Why one transaction

The key claim and the booking are written by one transaction, or neither is written. Committing the
key first and booking afterwards has a window in which the server can die leaving a key that names
no reservation, and from then on every retry is told about a booking that was never made. Inside one
transaction a crash at any point leaves neither row, so the retry claims the key cleanly and books.

The same transaction is also what makes two **simultaneous** attempts safe: the second INSERT of the
key waits for the first transaction to finish, then finds the key taken and is answered like any
other retry.

## Why a hash, and why 422

The key says "this is the same intention"; a client can be wrong about that - a cached value, a
user editing a form, a bug in a retry loop. Returning the stored booking would tell a guest who
asked for R8 that she has R7. Booking the new request anyway would mean the key no longer means
anything. **422 IdempotencyKeyReused** says exactly what is wrong, in a form a developer can debug
from, and the title is a code like `Unavailable` and `InvalidDates` so clients can tell the problems
apart without reading a sentence.

## Backoff, jitter and the deadline

Backoff alone is not enough: without jitter every client doubles at the same moment, stays in step,
and arrives together at 100 ms, then together at 200. Full jitter - a random wait between zero and
the current ceiling - is what spreads them out. The **deadline** is the rule people leave out: the
helper measures on a monotonic clock started before the first attempt, so a slow attempt spends the
budget too, and it stops when the next wait would end after nobody is listening. The test proves
this twice: instant failures give 4 attempts and 700 ms of waiting, and 300 ms failures give 3
attempts and 300 ms of waiting.

## Smaller decisions

- **`created_at` is not mapped in the ORM.** `db/init.sql` fills it with `now()`; mapping it made
  SQLAlchemy insert an explicit NULL and the NOT NULL constraint refused every key. The app never
  reads it - it exists for the job that deletes keys older than 24 hours.
- **`save_changes` flushes instead of committing.** The unit of work now owns the transaction and
  decides from the answer whether to commit it.
- **A deadlocked INSERT is retried once.** Two requests claiming keys and inserting reservations in
  a different order can deadlock; PostgreSQL aborts one subtransaction, and rolling back to the
  savepoint leaves the transaction usable.

## After

- **Checks:** `python -m unittest` -> 23 tests OK, `lint-imports` -> "Contracts: 3 kept, 0 broken."
- **Against PostgreSQL:** the same key twice gives the same `R101` and one row; the same key with
  R8 gives 422 and books nothing; two different keys give R101 and R102; no header at all still
  books; a refused booking leaves no key behind.
- **Unchanged:** `--demo`, `--race`, `tools/measure.py` (2 database queries, 999 cache hits),
  `tools/race_http.py` (one 201 and one 409) and `tools/burst.py` (30 accepted, 19 confirmations
  refused and counted).
- **Still open:** the guarantee stops at the edge of this database. A call to a payment provider
  would need the attempt recorded before the call and marked complete after it.


# P12 design notes

## Why the refresh said 404 when the booking existed

The booking was committed on the **primary**; the refresh was answered by the **replica**, which had
not replayed it yet. Both servers were telling the truth about the data they held. With the
replica's replay paused the window lasts forever, which is how the bug becomes something you can
look at: `201 R101` from the booking, then `404 NotFound` with `Hotel-Read-From: replica` from the
refresh, and `200` again the moment replay resumed.

## Which number to trust, and the window

`bytes_behind` right after a write; `replay_lag` only when things are quiet. `replay_lag` is the lag
of the last change the replica **confirmed**, so during a burst it reports a past that has stopped
being true - it said 1.9 ms while the replica was 32 MB behind. Three bursts of 200 000 rows took
134, 190 and 113 ms to reach the replica, so the read-your-writes window is **5 seconds**: about
thirty times the worst of those, and a few thousand times the lag after one booking.

## Where the promise lives

In a **cookie on the guest's side**, not in this process. It therefore works whichever instance
answers her next request - P09 already runs two - and it ends with her session. That is also its
limit: the promise belongs to the device, so Maya on her laptop is a new reader like anybody else.
A cookie the server cannot parse is treated as no cookie, so the worst a forged one can do is send
its own reads to the primary.

## Two shapes the refactor forced

- **The search left the unit of work.** A search is a read, so it now goes through the `reads`
  function, which opens a session on whichever database was asked for and commits nothing. Only
  `POST` and `DELETE` still use the one transaction from P11.
- **The fallback is in the wiring, not the API.** `api.py` asks for a database; `main.py` decides
  what the two databases are and what to do when one of them does not answer. The API only reports
  which one answered, in `Hotel-Read-From`.

## What Step 5 showed

Stopping the replica with asynchronous replication cost nothing: reads fell back to the primary
(200, `Hotel-Read-From: primary`) and a booking answered 201 in 6 ms. Turning on
`synchronous_commit = remote_apply` removed stale reads entirely - and then stopping the replica
stopped the bookings: curl got no answer in 10 seconds, the primary sat in `SyncRep`, and
`count(*)` was 0. When the replica came back the count was 1. The booking had succeeded all along
and the guest was never told. The primary was put back to `async`.

## After

- **Checks:** `python -m unittest` -> 27 tests OK, `lint-imports` -> "Contracts: 3 kept, 0 broken."
  30 green.
- **The replica:** `pg_stat_replication` shows `streaming | async`; `pg_is_in_recovery()` is `t`;
  an INSERT on it is refused with "cannot execute INSERT in a read-only transaction".
- **Verified live:** paused replay -> her refresh 200 from the primary, everybody else 404 from the
  replica, and 404 from the replica again six seconds later when the cookie had expired.
- **Still open:** no timeout on a replica that takes the connection and never answers, and a cached
  search can hold a stale answer for the cache's 30 seconds. ADR-006 records both.

# P12b design notes

## Why one COMMIT stopped being enough

The deposit lives in a second PostgreSQL that commits on its own. Committing the booking and the
deposit one after the other leaves a window: in Step 2, by hand, the hotel database committed R901
and the payments session ended before its COMMIT, leaving a room booked, nobody paid, and Omar's
500.00 untouched. Nothing recorded that the two belonged together, so nothing would ever have
finished the second half.

## The protocol, in the order it must happen

1. `PREPARE TRANSACTION` on both - each database writes its work and a promise to disk and holds its
   locks. A promise outlives the session that made it, which is the whole point.
2. The **decision**, written to the `decisions` table in a transaction of its own, **before anybody
   is told**. That ordering is what makes recovery possible: no row can mean "we were told to
   commit", so no row is safely a rollback.
3. `COMMIT PREPARED` on both.

A no in phase one aborts everything. After the decision, nothing is ever undone - a COMMIT PREPARED
that does not go through is finished later, by hand.

## Two decisions about connections

- **The coordinator has its own small pools**, one per database. `COMMIT PREPARED` may not run
  inside a transaction block, and it must never wait for a connection a request is still holding -
  that is a deadlock between the coordinator and the request it is finishing.
- **The payments engine has a 2-second connect timeout and `pool_pre_ping`.** A stopped payments
  database then answers at once (503 in 0.005 s measured) instead of hanging the booking, and a
  database that was stopped and started again is simply connected to afresh.

## Which answers leave what

| Answer | Hotel database | Payments database |
|---|---|---|
| 201 | the reservation, and a `decisions` row: commit | the payment, and the deposit taken |
| 402 DepositDeclined | nothing | nothing - the account never matched |
| 409 Unavailable | nothing | nothing - rolled back with the booking |
| 503 NotBooked (payments silent) | nothing | nothing - it was not answering |
| 503 NotBooked (a PREPARE failed) | a `decisions` row: abort, promise undone | its work rolled back |
| 500 (the decision could not be written) | still prepared | still prepared - finish by hand |

## What a dead coordinator leaves

Step 5 killed the app between the decision and the commits. Both halves stayed prepared, and another
guest's booking for an overlapping night waited on `transactionid` with `pg_blocking_pids` = `{0}` -
**no session is blocking him**, because a prepared transaction holds its locks without one. Six locks
in the hotel database and four in payments had an empty `pid`. No timeout ends that wait. Reading
`decisions` (it said `commit`) and running `COMMIT PREPARED` on both finished the job; Omar's request
then answered 409 correctly, and both `pg_prepared_xacts` were empty again.

## After

- **Checks:** `python -m unittest` -> 31 tests OK, `lint-imports` -> "Contracts: 3 kept, 0 broken."
  34 green.
- **Measured:** two-phase commit took 1.5 ms against 0.7 ms one after the other, three runs of 200
  each way (`docs/two-phase-cost.md`). Five disk writes against two.
- **Live:** nora-r8 -> 201 with a payment and a `commit` decision; ali-r7 -> 402 and Ali still has
  100.00; the payments database stopped -> 503 in 0.005 s and neither database changed; started
  again -> 201.
- **Still open:** the confirmation email is queued before the commit, so an aborted booking can still
  have sent one, and there is no automatic recovery for a promise a dead coordinator left. P12c.


# P12c design notes

## The bug the tests could not see

All 45 tests were green and `GET /reservations/R101` answered `"specialRequest": null` for a
reservation whose row in PostgreSQL said `late checkout`. Two separate reasons, both of the same
kind: the tests run against the in-memory store, where nothing has to be mapped and nothing has to
be committed.

- **The read dropped the two new columns.** `ReservationRow` did not map `special_request` or
  `version`, so `find` built a `Reservation` with the defaults the constructor gives - `None` and
  `{}`. The in-memory store hands back the same object the edit changed, so it could never show this.
  Mapping them needs a Python-side default on each (`default=None`, `default=dict`): a mapped column
  with none is sent as an explicit NULL, which is exactly how P11's `created_at` broke.
- **The clash was rolled back with its own 409.** The unit of work commits a 2xx and rolls back
  everything else, and a clash is the one refusal that still has something to write down. So the
  answer said "both are kept" and the `clashes` table was empty. Now the answer carries
  `keeps_writes` and the transaction asks it, instead of reading the status code.

Both were found by one `psql` session after a 409 that claimed otherwise. The lesson is the same one
as P09 and P11: a store that keeps objects in a list cannot be wrong about mapping, defaults or
transactions, so it cannot catch a bug about any of them.

## Why the room is held before the card is charged

The saga's first step commits a `Pending` reservation, and `Pending` counts in the exclusion
constraint. That costs something real - a guest whose deposit is then declined held the nights for
the length of a card transaction - and it buys the thing that matters: the hotel never takes money
for a room it cannot give. Step 4 crashed the app after the charge and an overlapping `INSERT` by
hand was still refused by the constraint, which is the proof that the hold is not just a status
column (`docs/saga-trace.md`).

The other order fails the way P12b's Step 2 failed, only with the halves swapped.

## Why publish, then mark; and record, then send

Both pairs are written in the order that risks doing something twice rather than not at all.

| | first | then | what a crash in between costs |
|---|---|---|---|
| relay | publish to the broker | mark the row sent | the note is published again |
| email service | record the note id | send the email | that email is never sent |

The relay's order gives at-least-once delivery, and the email service's primary key turns that back
into exactly one email per note. The email service's own order is the opposite choice, deliberately:
recording first means a crash loses one email, while sending first would mean a crash sends a second
one, and there is nothing further down the line to swallow it.

## Three smaller decisions

- **Request ids are made once, in step 1.** `c-R101` and `r-R101` come from the reservation id the
  sequence handed out, never from anything a client sent, and they are reused unchanged on every
  attempt. That is P11's idempotency key pointed at somebody else's system.
- **A refund of a charge that was never made is voided, not paid.** It is what lets 503
  `DepositUnconfirmed` be answered honestly: the app assumes the money moved, and the card company
  sorts out the case where it did not.
- **`stuck` is not retried.** A closed card will not open. The row carries the amount, the request id
  and the reason, and `WHERE state = 'stuck'` is the in-tray.

## After

- **Checks:** `python -m unittest` -> 45 tests OK, `lint-imports` -> "Contracts: 3 kept, 0 broken."
- **Against PostgreSQL, Redis and the card company:** the broker stopped and a booking still
  answered 201 with its note unsent; starting the broker sent it and emailed once; a crash between
  publishing and marking put note 9002 in the stream twice and still sent one email (`XLEN notes` 3,
  `XPENDING` 0); a declined deposit answered 402 and left the room free, the attempt recorded and the
  balance untouched; a crash after the charge left `room_reserved` holding the room, and recovery
  ended `stuck` with a closed card and `compensated` with an open one; three edits answered 200,
  409 `VersionStale` and 409 `EditClash`, with both sides kept once however often the clash is
  reported.
- **Faster, not slower:** `tools/burst.py` -> 30 accepted, 0 rejected, slowest 32 ms, total 0.3 s
  (P10: 30.2 s with 19 confirmations refused). The relay was 9 notes behind straight after the burst
  and level six seconds later.
- **Unchanged:** `--demo`, `--race`, `tools/measure.py`, `tools/race_http.py`, the replica and
  read-your-writes (ADR-006), the search cache - which the saga now clears after every step that
  held or let go of a room.
- **Deleted:** `hotel_booking/api_commit.py`, `tools/commit_cost.py`, `test_commit.py` and the
  `decisions` table. ADR-007 is superseded by ADR-008, and so is ADR-004.
- **Still open:** nothing elects a single relay; the outbox, the emails log and the clashes table are
  never pruned; a clash is settled by a person at the counter, which is where this practice leaves it.

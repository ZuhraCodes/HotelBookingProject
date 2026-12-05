# The interleaving that double-books R7

## What I ran

`tools/race_http.py` sends two `POST /reservations` for room R7, 2026-11-12 to
2026-11-14, at the same moment: one for Maya, one for Omar. The app was started
with `HOTEL_SLOW_STEP=1`, which widens the gap between the check and the save so
the race happens on every run instead of now and then.

```
Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.

Maya -> 201 Created {"id":"R101","status":"Confirmed","notificationFailed":false}
Omar -> 201 Created {"id":"R102","status":"Confirmed","notificationFailed":false}

Confirmed reservations for R7 on 12-14 Nov: 2
DOUBLE BOOKED: the room has two confirmed reservations for the same nights.
```

And in the database:

```
  id  | room |  check_in  | check_out  |  status
------+------+------------+------------+-----------
 R101 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
 R102 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
(2 rows)
```

## The interleaving, statement by statement

| # | Maya's request | Omar's request | What the database holds |
|---|---|---|---|
| 1 | `BEGIN` | | no confirmed reservation for R7 |
| 2 | `SELECT count(*)` -> 0 | | unchanged |
| 3 | | `BEGIN` | unchanged |
| 4 | | `SELECT count(*)` -> 0 | unchanged: Maya has inserted nothing yet |
| 5 | `nextval` -> 101, `INSERT R101` | | R101 exists, uncommitted and invisible to Omar |
| 6 | | `nextval` -> 102, `INSERT R102` | both rows exist, each invisible to the other |
| 7 | `COMMIT` | | R101 is now visible to everyone |
| 8 | | `COMMIT` | R101 and R102 are both Confirmed for the same nights |

Both requests read "no clash", and both were telling the truth when they read it.
The gap between step 2 and step 5 is the whole bug: the check and the save are two
separate statements, and another transaction fits between them. No single statement
did anything wrong.

The ids come from the `reservation_ids` sequence (Step 1). Before that they were
"R" plus the number of rows, so both requests would have been called R101 and the
second `INSERT` would have failed on the primary key — a second race that hides the
one this file is about.

## Which anomaly this is

**Write skew.** Each transaction reads a set of rows (the confirmed reservations
that overlap the stay), finds it empty, and then **inserts a different row**. It is
not a lost update: neither transaction overwrote the other's row.

**Repeatable Read does not stop it.** Repeatable Read promises that a row you read
does not change under you, and no row that either request read changed — the rows
simply did not exist yet. Serializable does stop it, by spotting the dangerous
read-write pattern and aborting one transaction with a serialization failure.

## Why `SELECT ... FOR UPDATE` on the reservations does not help

`FOR UPDATE` locks the rows a query returns, and at check time the overlap query
returns **none**. You cannot lock a row that does not exist yet. That is exactly why
this is write skew and not a lost update, and it is why Step 5 locks a guard row
instead: a row that always exists, so the lock always has a target.

## Where a rule has to live

If several processes must obey a rule, the rule has to live where all of them meet:
in the shared database. Anything kept in one process's memory is a promise about
that process only.

## The four repairs, and what each one cost

| Repair | Did it stop the double booking? | What it cost, measured |
|---|---|---|
| In-process lock | With one instance, yes (`python main.py --race` prints "Only one guest has R7."). With two, no: the same race tool against ports 5080 and 5081 double-booked R7 again. | Nothing, and it is worth nothing here: the moment there are two processes there are two locks, and neither waits for the other. On the real path it was never involved at all, because the app uses the PostgreSQL store. |
| `SELECT ... FOR UPDATE` on a guard row | Yes | Omar waited **0.91 seconds** at his `FOR UPDATE` for a room he was never going to get. Every booking for a room queues behind the one in front, for as long as that transaction lasts. |
| Optimistic version checking | Yes | **Nobody waited** — the longest any statement blocked was 1 ms. Both sessions read `version = 0` without taking a lock; the loser's `UPDATE ... WHERE version = 0` matched 0 rows, so it rolled back and did its work a second time. Cheap when clashes are rare, wasteful when they are common. |
| Exclusion constraint | Yes, including across two instances: one 201, one 409, one confirmed row. | Only covers a rule that fits inside one table; the error arrives as a constraint violation the app must turn into a readable 409; writes now also maintain a GiST index; and it could not be switched on until the rows that already broke it were cleaned up. |

The two middle repairs are the pessimistic and the optimistic answer to the same
question, and the timings say exactly how they differ: one makes the loser **wait**
(0.91 s), the other makes the loser **redo**. Neither is wrong. Which is better
depends on how often two guests really do reach for the same room at the same
moment — in a hotel, almost never.

### The two measurements, in time order

`SELECT ... FOR UPDATE` (Step 5):

```
 0.00s  Maya  BEGIN
 0.00s  Maya  SELECT ... FOR UPDATE returned, so Maya holds the lock on R7
 0.00s  Maya  overlap check sees 0
 0.09s  Omar  BEGIN
 0.09s  Omar  SELECT ... FOR UPDATE ... waiting ...
 1.01s  Maya  INSERT R101
 1.01s  Maya  COMMIT, which releases the lock
 1.01s  Omar  ... the wait ends, Omar now holds the lock
 1.01s  Omar  overlap check sees 1
 1.01s  Omar  refuses: Unavailable
```

Version check (Step 6):

```
 0.00s  Maya  reads version = 0 (a plain SELECT: no lock, no wait)
 0.00s  Maya  overlap check sees 0
 0.09s  Omar  reads version = 0 (the same 0; Omar did not wait either)
 0.09s  Omar  overlap check sees 0
 0.10s  Omar  UPDATE ... WHERE version = 0 matched 1 row, so Omar owns the claim
 0.10s  Omar  INSERT R102, COMMIT
 1.01s  Maya  UPDATE ... WHERE version = 0 matched 0 rows, so somebody else booked first
 1.01s  Maya  ROLLBACK, then try again
 1.01s  Maya  reads version = 1, overlap check sees 1
 1.01s  Maya  refuses: Unavailable
```

The retry has to read **everything** again, including the overlap check: that
decision was made on information that has just been proven stale. And a retry loop
always needs a limit, or a busy moment becomes an outage.

## What it took to turn the constraint on

The constraint could not simply be added. The table still held the two confirmed
reservations the race had created, and PostgreSQL refuses to create a constraint
that the existing rows already break:

```
ERROR:  could not create exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)) conflicts with key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)).
```

So one of the two bookings had to be cancelled first (`UPDATE reservations SET
status = 'Cancelled' WHERE id = 'R102'`). That is not an artefact of the exercise —
it is what adding a constraint to a real database is always like. The rule you are
about to enforce has been broken for as long as it went unenforced, and the broken
rows are still there. In a real hotel somebody would have to telephone one of the
two guests.

One more thing to watch: `CREATE EXTENSION btree_gist` and the `ALTER TABLE` must
not be sent in the same transaction as a statement that fails, or the extension is
rolled back with it and the next attempt fails for a different reason
("data type text has no default operator class for access method gist").

## Proof that no code path can get round it

This `INSERT` does not go through the app at all — it is typed straight into psql,
which is what a migration script or a tired colleague at midnight looks like:

```
ERROR:  conflicting key value violates exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-13,2026-11-15)) conflicts with existing key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)).
```

And the same race tool, against two instances, with the constraint in place:

```
Maya -> 201 Created {"id":"R101","status":"Confirmed","notificationFailed":false}
Omar -> 409 Conflict {"title":"Unavailable","status":409,"detail":"The room is booked for at least one night of this stay."}

Confirmed reservations for R7 on 12-14 Nov: 1
CORRECT: one booking was accepted and one was refused.
```

## What I kept

The exclusion constraint, with the pre-check left in front of it. The constraint is
the only one of the four that no code path can forget: a new endpoint, a background
job, a migration script or somebody typing `INSERT` into psql all hit it. The
pre-check stays so that the ordinary case still answers a clean `409 Unavailable`
with a readable message, instead of the app having to explain a database error to a
guest.

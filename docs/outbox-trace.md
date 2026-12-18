# The confirmation email, as durable as the booking

P10 took the confirmation out of the request and put it in a queue in memory, which is why a busy
minute could refuse 19 of 30 confirmations and a restart lost whatever was still waiting
(`docs/queue-trace.md`). P12b made it worse in a quieter way: the email was queued *before* the
two-phase commit, so a booking that aborted at its last step could still have told the guest it was
confirmed.

P12c removes both. The confirmation is a row in the `outbox` table, written in the same transaction
as the booking. "An email is owed" is now exactly as durable as "the room is booked": one COMMIT
decides both, and no second system is asked anything while the guest waits.

```
POST /reservations ---> hotel database: reservations + outbox, one COMMIT ---> 201
                                            |
relay (every 200 ms)  <---------------------+
   publish to the broker, then mark the row sent
                                            |
email service  <----------------------------+
   record the note id, then send; commit; acknowledge
```

All output below is from one machine: PostgreSQL 16, Redis 8 as the broker, the app on
`localhost:5080`. Yours will differ in the timings and not in the counts.

## The broker is stopped and the guest is still booked

`docker compose stop broker`, then `docs/requests/maya-r7.json`:

```
HTTP/1.1 201 Created
{"id":"R101","status":"Confirmed","notificationFailed":false}
```

The app said what it could promise. The note is a row, and it is not sent:

```
  id  |      event       | reservation_id | sent
------+------------------+----------------+------
 9001 | BookingConfirmed | R101           | f

select * from emails;  ->  (0 rows)
```

The relay and the email service both said, once each:

```
Email service: Error 111 connecting to localhost:6380. Connection refused. - trying again every second.
Relay: Error 111 connecting to localhost:6380. Connection refused. - trying again every second.
```

Once, not every 200 milliseconds. A broker that is down for an hour is one line in the log, and the
line that follows it is the recovery:

`docker compose start broker`:

```
Relay: publishing again.
Email for R101 sent (note 9001).
Email service: reading again.

  id  | reservation_id | sent      note_id | reservation_id     XLEN notes      1
------+----------------+------    ---------+----------------    XPENDING notes  0
 9001 | R101           | t           9001  | R101
```

Nothing was lost and nothing had to be done by hand. Compare that with P10: a confirmation refused
by a full queue was gone, and the only trace of it was a counter.

## The crash that sends a note twice

The dangerous moment is between "the broker has it" and "the row says sent". The relay publishes
first and marks second, on purpose. `HOTEL_CRASH_BEFORE_MARK=1` stops the app in exactly that gap;
then `docs/requests/nora-r7.json`:

```
HTTP/1.1 201 Created
{"id":"R102","status":"Confirmed","notificationFailed":false}

HOTEL_CRASH_BEFORE_MARK: note 9002 is published and not marked sent - stopping now.
```

The broker has the note, the row does not know it:

```
 9001 | R101 | t        XLEN notes  2        select count(*) from emails;  ->  1
 9002 | R102 | f
```

Restart, and the relay finds 9002 still unsent and publishes it **again**:

```
Email for R102 sent (note 9002).

 9001 | R101 | t      note_id | reservation_id     XLEN notes      3
 9002 | R102 | t     ---------+----------------    XPENDING notes  0
                        9001  | R101
                        9002  | R102
```

Three entries in the stream for two notes. Two emails, not three. Note 9002 is in the broker twice:

```
1796559447883-0  note 9002  reservation R102
1796559460128-0  note 9002  reservation R102
```

and the `emails` table has one row for it, because the email service writes the note id down first
and sends second, and `note_id` is the primary key:

```sql
INSERT INTO emails (note_id, reservation_id) VALUES (:note, :reservation)
ON CONFLICT (note_id) DO NOTHING RETURNING note_id
```

No row returned means somebody has already handled this note: acknowledge it and send nothing. That
is the whole of the deduplication, and it is the database's primary key doing it, not a timer and
not a set in memory that a restart would empty.

The other order - send first, then write it down - would lose an email every time the app died
between the two. At-least-once with a note id is the cheaper half of the trade: a duplicate that the
database swallows, instead of a silence nobody notices.

## What a burst costs now

`python tools/burst.py`, 30 bookings one after another, broker running:

```
Accepted: 30          Slowest booking: 32 ms
Rejected: 0           Total: 0.3 s
```

In P10 the same 30 bookings took 30.2 s and refused 19 confirmations. Nothing is refused now,
because no booking waits for anything but its own COMMIT. Immediately after the burst:

```
select count(*) from outbox;                        ->  32
select count(*) filter (where not sent) from outbox; ->   9
select count(*) from emails;                        ->  23
```

Nine notes still owed, six seconds later all 32 sent and 32 emailed. The relay publishes one note a
tick, so it falls a few seconds behind a burst and then catches up - and being behind is visible as
a number anybody can query, which a queue in memory never was.

## What this does not fix

- **The guest can be told twice.** At-least-once is at-least-once: the `emails` table makes it once
  per note, so two notes for one booking would be two emails. `UNIQUE (reservation_id, event)` on
  the outbox is what stops a second note being written for the same event.
- **The relay is one process.** Two apps both running one would each take different rows -
  `FOR UPDATE SKIP LOCKED` sees to that - but nothing elects a single relay, and one relay stopped
  means notes pile up until it comes back. The pile is the queue, and it is on disk.
- **The email itself can fail.** The note is marked handled before the send is attempted, so a mail
  server that refuses a particular address loses that email. Retrying inside the email service, or
  a second outbox in front of the mail server, is the next step and is not in this practice.
- **The outbox grows for ever.** Sent rows are never deleted here. A real one needs the same
  24-hour job as the idempotency keys (ADR-005).

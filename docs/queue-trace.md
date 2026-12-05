# The confirmation email, taken out of the request

PostgreSQL holds the booking rule (ADR-003). The confirmation email is not part of that rule:
the room is the guest's the moment the reservation is committed. This file measures what sending
it inside the request was costing, what a queue changes, and what the queue still loses.

All numbers are from one laptop with `HOTEL_EMAIL_SECONDS=1`, which makes the simulated sender as
slow as a real mail server. Yours will differ.

## What the email was costing the guest

One booking, with the confirmation sent inside the request:

```
POST /reservations  R7, 12-14 November
201 Created, total 1.018 s
```

About three milliseconds of that was the booking: the overlap check, the INSERT and the COMMIT.
The remaining second was the mail server, waited for inside the request, after the room was
already the guest's.

Thirty bookings, one after another (`python tools/burst.py`):

```
Sending 30 bookings, one after another...

Accepted: 30
Rejected: 0
Slowest booking: 1.01 s
Total: 30.2 s
```

Thirty seconds to do about ninety milliseconds of booking work. Every guest waited a full second
to be told about a room that was already theirs. A mail server that was down rather than slow
would have turned a booking that genuinely succeeded into one that looked to the guest like a
failure.

## With a queue in front of the sender

The same one-second sender, with `QueuedNotificationSender` between `BookingService` and the
email sender. Nothing in Reservations changed: the queued sender keeps the `NotificationSender`
promise, so the booking hands over a `Confirmation` and carries on.

```
POST /reservations  R7, 12-14 November
201 Created, total 0.018 s

{"notificationsAccepted":1,"notificationsRejected":0,"notificationsCompleted":0,"notificationsQueued":0}
```

1.018 s -> 0.018 s, a factor of about 57, and almost all of what is left is HTTP and PostgreSQL
rather than anything to do with the email. The email has not been sent: it is with the worker,
which is why `completed` is still 0.

## Why an unbounded queue is not the answer

The same burst with `HOTEL_QUEUE_CAPACITY=10000`, which is "unbounded" for anything this test can
throw at it:

```
Accepted: 30
Rejected: 0
Slowest booking: 40 ms
Total: 0.2 s

GET /stats
{"notificationsAccepted":30,"notificationsRejected":0,"notificationsCompleted":0,"notificationsQueued":29}
```

Read the two halves together. Every guest was answered at once — 30.2 s became 0.2 s — and 29
emails are sitting in memory waiting for a worker that sends one a second. Nothing refused them.

A burst of thirty thousand would have left thirty thousand jobs in memory, and the process would
have run out of memory and died — taking the bookings down with the emails, which is exactly the
mail-server-outage-becomes-a-booking-outage that moving the email out of the request was supposed
to prevent. An unbounded queue does not remove a slow consumer; it hides one, until the operating
system picks the limit at the worst possible moment.

## With a bound, and counted rejections

The same burst, with the default capacity of 10 and one worker:

```
Accepted: 30
Rejected: 0
Slowest booking: 27 ms
Total: 0.1 s

GET /stats
{"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":0,"notificationsQueued":10}
```

Every booking was accepted — all 30 guests have their rooms — and 19 confirmation emails were
refused on purpose, because the queue was full. `accepted + rejected` is exactly 30, and `queued`
never went above the bound of 10. (It is 11 and 19 rather than 10 and 20 because over HTTP the
burst takes about 0.1 s, long enough for the worker to take one job and free a slot. The split is
not the point; the three invariants below are.)

Eleven seconds later, once the worker had caught up:

```
GET /stats
{"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":11,"notificationsQueued":0}
```

`accepted 11 = completed 11 + queued 0`. Everything the queue took, it finished.

Three things are always true, whatever the split:

1. `queued` never goes above the bound. That is what "bounded" means.
2. Every booking succeeds. A refused email is not a refused room.
3. `accepted = completed + queued + whatever is in flight`, and at most one job per worker can be
   in flight. Once nothing is in flight the two sides balance exactly — and if they still do not,
   work was lost.

**What `rejected` above zero in normal running tells you:** the bound, the worker count or the
sender is wrong, and `queued` says which. If `queued` sits at the bound, the worker cannot keep
up and needs help (more workers, or a faster sender). If `queued` is low and `rejected` still
climbs, the arrivals are burstier than the bound allows and the bound is too small. In steady
state `rejected` should be 0; it is a signal, not a normal reading.

A refused confirmation is a real cost: nineteen guests have a reservation nobody told them about.
What makes it acceptable is that it is counted and visible. A queue that silently dropped the same
nineteen jobs would look exactly like a queue that was coping.

## What stopping the app does

With the drain (`Ctrl+C`, the ordinary case and a normal deploy):

```
Draining the notification queue...
Notification worker stopped. NotificationCounts(accepted=11, rejected=19, completed=11, queued=0)
```

`accepted == completed`, `queued == 0`: a polite shutdown owes nobody an email. The drain waits for
the queue to empty before the worker stops, so the ten jobs still waiting were sent rather than
abandoned.

The same burst and the same `Ctrl+C`, with `close(drain=False)`:

```
(no drain)
Notification worker stopped. NotificationCounts(accepted=11, rejected=19, completed=3, queued=8)
```

Look at that second one carefully: `accepted == completed + queued` is **still true** — 11 = 3 + 8.
Nothing has been lost yet. Those eight confirmations are still on the queue, counted honestly as
`queued`. They are lost a second later, when the process exits and the queue goes with it, and at
that moment no counter changes, no log line is written, and nothing anywhere remembers that eight
guests were owed an email.

## What this design still loses

| Case | What happens |
|---|---|
| `Ctrl+C`, or a normal deploy | The queue is drained. Nobody is owed an email. |
| A full queue under a burst | Confirmations are refused, counted in `notificationsRejected`, and never sent. Visible, but still lost. |
| `kill -9`, a crashed container, a power cut | Everything queued is gone. No counter changes, nothing is logged, and nothing remembers. |

The drain makes a polite shutdown lose nothing. It does nothing at all for `kill -9`, because the
queue only ever existed in this process's memory. That is not a bug in the drain; it is the limit
of an in-memory queue, and it is the price being paid for a booking that answers in 18 ms instead
of 1.02 s.

The honest fix is to stop keeping the job only in memory: write it into the database in the same
transaction as the booking, so the reservation and the promise to email are saved or lost together,
and a worker reads the job back out afterwards. That is the **transactional outbox**, and P17
builds it. Until then, a killed process costs some guests an email that nobody will ever know was
owed — and this paragraph is the only record that we decided that was acceptable for now.

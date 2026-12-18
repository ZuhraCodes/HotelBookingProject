# ADR-004: Send confirmation emails from a bounded queue

- Status: **superseded by ADR-008** (P12c, 2026-12-06). The queue in memory is replaced by an outbox
  row written in the booking's own transaction, which cannot be refused for being full and survives a
  restart. What is below was true of P10 and is kept for the measurements and the five rejected shapes.
- Date: 2026-12-05
- Supersedes: nothing. Extends ADR-003 (the booking rule in the database).

## Context

Sending the confirmation email inside the booking request made a ~3 ms booking take a full second
(`docs/queue-trace.md`): one booking answered in 1.018 s, and thirty bookings took 30.2 s. The
guest waits for a mail server for no reason — the room is already theirs the moment the reservation
is committed, and the email tells them something the 201 response has already told them. Worse, a
mail server that is down rather than slow turns a booking that genuinely succeeded into one that
looks to the guest like a failure.

Taking the email out of the request needs somewhere to put it, and the obvious first answer — an
unbounded queue — trades a slow request for an unbounded memory leak. Measured: a burst of 30
bookings left 29 jobs in memory. A burst of 30,000 would leave 30,000, and the process would die
taking the bookings with it, which is the outage this change exists to prevent.

## Decision

Send confirmations from a **bounded in-memory queue** drained by a background worker.

- The queue holds 10 jobs (`HOTEL_QUEUE_CAPACITY`) and there is 1 worker (`HOTEL_WORKERS`).
- When the queue is full a job is **refused and counted**, not waited for. The booking still
  succeeds: a confirmation is not a booking. This is the R6 rule from P04 again — a failed message
  must not undo or hide a saved booking.
- Four counters are published on `GET /stats`: `notificationsAccepted`, `notificationsRejected`,
  `notificationsCompleted` and `notificationsQueued`, with the invariant
  `accepted = completed + queued` once nothing is in flight.
- `QueuedNotificationSender` keeps the `NotificationSender` contract, so `BookingService` cannot
  tell the difference and nothing in Reservations changed.
- The Api reads the counters through the Notifications **public contract** (`NotificationCounts`),
  never the module's internal code, so the L03 boundary still holds.
- Stopping the app drains the queue before the worker stops.

The concurrency model is **one bounded queue with a worker** — the simplest thing that has a limit.
The alternatives below are all reasonable and all bigger.

## Alternatives considered

Each reason is a property of *this work*: the request causes the email but does not own it, there
is one stage, it needs a limit, and it shares no mutable state.

**No queue: keep sending inside the request.** Simplest, and already rejected by the measurement:
every guest waits a second for a mail server, and a mail server outage becomes a booking outage.

**An unbounded queue.** One line shorter than a bounded one, and it has no answer to "what happens
when the consumer is slower than the producer for long enough". The answer is always the same:
memory grows until the process dies. Rejected — a queue without a limit means the limit is the
machine, chosen by accident at the worst moment.

**An actor per room.** One mailbox per room, messages handled one at a time. It would also give us
the booking rule for free, since a room's bookings would be serialised. Rejected: that moves the
booking rule out of the database, which ADR-003 has just decided against, and it is a much larger
change than sending an email needs.

**A reactive pipeline.** Backpressure built into the protocol rather than bolted on, and it
composes well across many stages. Rejected for now: we have exactly one stage, and the library and
its operators are a lot to take on for one email.

**Fork–join / parallel streams.** Wrong shape twice over: fork–join splits one piece of work into
parts and waits for all of them, and the email is neither part of the booking nor waited for.

**Structured concurrency.** The right default for work a request genuinely owns, because the task
cannot outlive the scope that started it. That is exactly why it does not fit: the whole point here
is that the email outlives the request.

**Software transactional memory.** Solves a different problem — composing in-memory state changes
without locks. There is no shared state to compose; the queue is the only shared thing and it is
already thread-safe.

## Consequences

- A booking now answers in about 18 ms instead of 1.02 s, and no longer depends on the mail server
  being up. Thirty bookings went from 30.2 s to 0.1 s.
- **Under a burst, some guests get a room and no email.** Measured: 11 accepted, 19 refused out of
  30. That is a real cost paid by real people. What makes it acceptable is that it is a counted,
  visible number (`notificationsRejected`) rather than a silent delay or a silent drop.
- The counters are the monitoring. `rejected` above zero in normal running means the bound, the
  worker count or the sender is wrong, and `queued` says which.
- The queue is in memory. A clean shutdown drains it (`accepted == completed`, `queued == 0`).
  **`kill -9` loses whatever is queued, and nothing records what was lost** — no counter changes,
  no log line is written. We are accepting that for now.
- The booking and the confirmation now succeed and fail independently, which is what makes the
  first consequence possible and the fourth one tolerable.
- One more moving part to understand: a background thread, a bound and four counters, where before
  there was a function call.

## When to revisit

- **When a lost confirmation stops being acceptable.** The fix is to write the job into the
  database in the same transaction as the booking, so the two are saved or lost together: the
  transactional outbox, which P17 builds.
- **When `notificationsRejected` is regularly above zero.** The bound, the worker count or the
  sender is wrong, and the counter is telling you which.
- **When a second kind of background job appears.** Two queues with hand-rolled workers is the
  point at which a real job runner starts being cheaper than maintaining our own.
- When the app runs as more than one instance and the counters need to be read across all of them,
  since each process has its own queue and its own four numbers.

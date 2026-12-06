# ADR-005: a booking can be retried safely

## Status
Accepted (P11), 5 December 2026. Extends ADR-003 (the booking rule in the database) and
ADR-004 (the confirmation queue).

## Context
A client that does not receive a reply cannot tell whether its booking was made. There are three
cases it cannot distinguish: the request was lost on the way, the server crashed before COMMIT, or
the booking committed and the reply was lost on the way back. Only the third leaves a reservation,
and nothing available to the client says which happened.

Retrying blindly is correct twice and wrong once. In the third case ADR-003's exclusion constraint
refuses the retry with `409 Unavailable`, because the room is already booked — by the same guest.
Maya's phone says she has no room while the hotel holds one for her. That failure was invisible to
all 22 of our checks, because every one of them sends a request once and looks at the answer.

The honest advice to a client without a mechanism is "do not retry", which means a lost reply loses
the booking. And retries that all come back at the same instant turn a busy moment into an outage.

## Decision
A client may send an `Idempotency-Key` header with `POST /reservations`. The key identifies the
guest's **intention to book**: the client makes it once when the guest taps Book, and sends it
unchanged on every attempt at that booking.

The server claims the key and makes the booking in **one transaction**. `key` is the primary key of
`idempotency_keys`, so a repeat collides there rather than booking again — and two simultaneous
attempts cannot both decide they are first, because the second INSERT waits for the first
transaction to end.

On a collision the server compares a stored hash of the request
(`md5(guestName|guestEmail|room|checkIn|checkOut)`):

- **the hash matches** → answer `201` with the reservation it already made;
- **the hash differs** → answer `422 IdempotencyKeyReused`; the key was reused for a different
  request, which is a client bug worth reporting rather than guessing at.

A request with **no** header behaves exactly as it did in P10, so nothing that already works breaks.
A refused booking releases the key, so a later attempt is free to try again; the rolled-back
transaction would do that anyway, and the explicit release covers the orderly case where nothing
crashed and the server simply answered 409.

The repeat answers with the reservation id stored under the key and the status of a successful
booking. It does **not** replay the first answer byte for byte from storage: if the reservation was
cancelled in between, the repeat still says `Confirmed`, and `GET` or `DELETE` is how a client
learns the current state.

Clients retry with **exponential backoff** from 100 ms, doubling to a 3200 ms cap, with **full
jitter** (a random wait between zero and the current ceiling), and stop at the caller's
**deadline** — measured on a monotonic clock, so the attempts count as well as the waits. Only
failures that might succeed next time are retried: a timeout, a connection failure, a 503. Never a
400 or a 422.

## Consequences
A retry after a lost reply is answered with the booking the first attempt made, so the guest is
never told her own room is taken, and a client does not have to work out what happened.

It costs a table, a row per booking attempt, and a cleanup job: keys are deleted after **24 hours**,
chosen to comfortably exceed how long any client keeps retrying. **A key deleted too early turns a
retry back into a new booking**, which is the failure this ADR exists to prevent, so the lifetime
must not be shortened casually.

Every request now runs inside one explicit transaction and every handler hands its answer back to
the unit of work, which commits on a 2xx and rolls back otherwise. That is a real change to the
shape of the code, and it is what makes "the key and the booking are written together or not at
all" true rather than hoped for.

Two bookings that claim keys and insert reservations in a different order can deadlock. PostgreSQL
picks a victim; the reservation store rolls back to its savepoint and tries the INSERT once more.

The guarantee covers only what happens **inside one database**. If a future step calls a payment
provider, no transaction spans both, and the attempt will have to be recorded before the call and
marked complete after it.

It does **not** replace the exclusion constraint from ADR-003. That stops two bookings of one room
for the same nights; this makes a repeated request get the answer the first one got. Both are
needed, and neither does the other's job.

The deadline in the retry helper is the rule people leave out, and it is the one that stops a client
doing work nobody is waiting for.

## Rejected
**Checking whether a matching booking already exists.** The check travels over the same network that
just failed, and "a booking like this one" is not well defined when a guest may genuinely want two
rooms for the same nights.

**Making the client ask before retrying.** It has nobody to ask — that is the situation that started
this.

**Writing the key, committing it, then booking.** If the server dies between the two commits, the
key exists and the booking does not, and every retry from then on is answered with a reservation id
that points at nothing: the guest is told she has a booking that was never made. One transaction
leaves neither row, and the retry claims the key cleanly and books, which is correct.

**Catching every error on the key insert.** Only SQLSTATE 23505 means "seen before". Catching
anything broader would turn real faults into silent, wrong 201s.

**A fixed number of retries instead of a deadline.** The number says nothing about whether anybody
is still waiting for the answer.

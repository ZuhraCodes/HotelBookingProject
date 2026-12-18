# ADR-008: a booking is a saga, and the confirmation is an outbox row

## Status

Accepted - P12c, 6 December 2026. **Supersedes ADR-007** (two-phase commit) and
**ADR-004** (the notification queue in memory). Extends ADR-003 (the booking rule in the database)
and ADR-005 (idempotent booking). Does not touch ADR-006: the replica is still a copy of our own
database.

## Context

ADR-007 committed the booking and its deposit together with `PREPARE TRANSACTION`. It was correct,
and it only worked because both databases were ours. From P12c the deposit is taken by a card
company: a separate business, reached over a network, which answers a request and nothing more. It
will not hold a transaction open while our app decides, it has no `COMMIT PREPARED`, and if it did
we would be holding its locks from another country.

The things 2PC bought us are therefore not on offer any more, and three new facts are:

- A charge is **done the moment the card company says so**, whatever our database thinks.
- Nobody can be sure a charge happened when the answer is lost. "Did not answer" is not "did not
  charge".
- A room can be **taken out of service by the front desk** between the deposit and the confirmation.

At the same time, the confirmation email was still being queued in memory before the commit
(ADR-004 and P12b), so a booking that failed at its last step could tell the guest it succeeded, and
a restart lost whatever was waiting.

## Decision

- **A booking is an orchestrated saga of three steps**, each committed as it is done: hold the room
  (`Pending`), charge the card, confirm (`Confirmed`). The app orchestrates; there is no central
  transaction and no lock held across the two systems.
- **The room is held before the card is charged.** A `Pending` reservation counts in the exclusion
  constraint, so the nights are really taken while the deposit is being asked for. Charging first
  would risk taking money for a room that is already gone.
- **`saga_runs` records how far each booking got**, written in the same hotel transaction as the
  step itself. Every state change is a compare-and-set from the state the step expected, so two
  processes resuming one run cannot both drive it.
- **Every unfinished run is carried on at start**, before the app serves a request, by the same code
  a request runs. A resumed charge is the same charge, under the same request id.
- **Request ids are made once and never re-made**: `c-R<n>` for the charge, `r-R<n>` for the refund,
  both derived from the reservation id the sequence handed out. The card company records every
  request id it has answered, so a repeated charge takes nothing twice and a repeated refund gives
  nothing twice.
- **Undo is compensation, not rollback**: release the room, refund the deposit. A refund of a charge
  the card company never made is **voided** rather than paid, which is what makes 503
  `DepositUnconfirmed` safe to answer when nobody knows whether the money moved.
- **A compensation that fails ends in `stuck`**, with the amount, the request id and the reason in
  the row. It is not retried in a loop; it is an in-tray for a person
  (`SELECT ... WHERE state = 'stuck'`).
- **A repeat that arrives while its own booking is still being made** is answered 409
  `BookingInProgress` with `Retry-After: 1`, because the key is claimed in the first commit and the
  answer is not decided yet. Inventing an answer would be worse than asking it to come back.
- **The confirmation is a row in `outbox`, written in the booking's own transaction.** A relay
  publishes it to the broker and only then marks it sent; the email service writes the note id down
  and only then sends. Delivery is at-least-once, and `emails.note_id` as a primary key makes the
  email once.
- **The special request is versioned with a version vector**, one counter per machine, and no clock
  decides anything. SAME or NEWER is accepted, OLDER is 409 `VersionStale`, and a clash keeps both
  sides in `clashes` and answers 409 `EditClash`.
- The `decisions` table, the 2PC coordinator and `tools/commit_cost.py` are **deleted**.
  `max_prepared_transactions` is removed from `docker-compose.yml` as well: nothing calls
  `PREPARE TRANSACTION` any more, so the default of 0 - which refuses it - is the right setting.

## Consequences

- **It works against a system we do not own**, which 2PC did not. No lock is held across the two
  businesses and there is no coordinator whose death freezes rows.
- **Half-finished bookings are visible while they last.** A `Pending` reservation, or a charge with
  no confirmation, can be read by anybody. 2PC never showed either. The room being genuinely held is
  what keeps that honest rather than merely untidy: Step 4 crashed after the charge and an
  overlapping INSERT by hand was still refused by the constraint.
- **A guest's statement shows both entries.** A compensated booking leaves a charge and a refund,
  not an erased charge.
- **A compensation can fail and a person must finish it.** Measured in Step 4: the room was
  withdrawn and the card closed, recovery said `R104 was room_reserved, now stuck`, and the row
  named the 240.00 owed and why the refund was refused. One query lists them.
- **Three commits a booking instead of two writes**, plus a round trip to the card company. Measured:
  30 bookings one after another in 0.3 s, slowest 32 ms (`tools/burst.py`). In P10 the same 30 took
  30.2 s and refused 19 confirmations, so the booking got cheaper and more reliable at once.
- **A broker that is down costs nothing to a guest.** Measured: the broker stopped, a booking still
  answered 201, the note sat unsent as a row, and starting the broker sent it with no intervention
  (`docs/outbox-trace.md`).
- **A note can be published twice.** Measured: a crash between publishing and marking left note 9002
  in the broker twice, `XLEN notes` 3 for two notes, and exactly two emails.
- **The outbox and the clashes table grow for ever** unless something deletes old rows, like the
  24-hour job the idempotency keys need.
- **Two apps can run the relay at once** without sending a note twice (`FOR UPDATE SKIP LOCKED`), but
  nothing elects one, and a stopped relay means notes pile up until it returns. The pile is on disk
  and countable, which the queue in memory never was.

## Rejected

- **Two-phase commit** (ADR-007). Correct for two databases we own, impossible against a card
  company, and its failure mode is the worst of the ones on offer: rows locked with no session, no
  error and no timeout.
- **Charge first, then hold the room.** Money taken for a room that may be gone.
- **One transaction with the charge inside it.** The charge is not undone by a `ROLLBACK`; the money
  has moved. A transaction that spans a network call is a lie about what is atomic.
- **Retrying a refused refund for ever.** A closed card does not open because we ask again. A row a
  person can read is the honest end of an automatic process.
- **Sending the confirmation before marking the note sent, in the other order** - mark, then publish.
  It loses an email whenever the app dies in between, and a silence is harder to notice than a
  duplicate the database swallows.
- **Last-write-wins on a timestamp** for the special request. Two machines' clocks disagree, and it
  cannot tell an edit that saw the other from one that did not (`docs/clash-report.md`).
- **Merging the two sides of a clash automatically.** "late checkout" and "extra bed" cannot be
  combined without knowing what they mean; the front desk asks the guest.

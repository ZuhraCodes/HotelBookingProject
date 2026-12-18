# ADR-007: a booking and its deposit commit together, with two-phase commit

## Status

**Superseded by ADR-008** (P12c, 6 December 2026): the deposit is taken by a card company now, which
will not hold a transaction open for us, so the booking is a saga instead. What is written below was
true of P12b and is kept for the reasoning and the measurements.

Accepted - P12b, 6 December 2026. Extends ADR-003 (the booking rule in the database) and ADR-005
(idempotent booking). Does not replace ADR-006: the replica is a copy, the payments database is not.

## Context

From P12b a booking takes a deposit of 120 EUR a night from the guest's account. The accounts are in
a second PostgreSQL - the payments database - which commits on its own. Nothing connects the two
servers, so one COMMIT is no longer enough.

Committing them one after the other leaves a moment in which half the job is done. In Step 2 I did
exactly that by hand: the hotel database committed booking R901, the payments session ended before
its COMMIT, and the result was a room booked for Omar with no payment and his 500.00 untouched
(`docs/two-databases.md`). Nothing anywhere recorded that the two belonged together, so nothing
would ever have finished the second half; the only repair was `DELETE FROM reservations` by hand,
and only if somebody noticed.

`PREPARE TRANSACTION` changes that: the work and a promise are written to disk and survive the
session that made them, so the job can still be finished by whoever reads the decision.

## Decision

- **The app is the coordinator.** A booking that took a deposit is committed with two-phase commit:
  `PREPARE TRANSACTION 'booking-R<n>'` on the hotel database and `'payment-R<n>'` on payments; then
  the decision, written to the `decisions` table in its own transaction; then `COMMIT PREPARED` on
  both. The name comes from the reservation id the sequence handed out, never from anything a client
  sent.
- **A no from either side means abort**: a declined deposit, a payments database that does not
  answer, a PREPARE that fails. Everything that was asked is rolled back, nothing is booked, and the
  guest gets 402 `DepositDeclined` or 503 `NotBooked`. Every participant that was *asked* is told to
  roll back, including one whose answer may have been lost on the way back - only one that
  PostgreSQL answered "no" out loud is left alone, because undoing that name could undo somebody
  else's job.
- **Once the decision is written, nothing is undone.** A `COMMIT PREPARED` that fails is finished
  later - never rolled back - and the guest is still told 201. If the decision itself cannot be
  written, it is unknown whether it was: both sides stay prepared and a person decides.
- **A request that took no deposit** - a cancel, or a retry answered from its `Idempotency-Key` -
  commits on the hotel database alone and never opens the payments transaction.
- `max_prepared_transactions` is **10** on the hotel database, its replica and the payments database.
  The replica must allow at least as many as the primary or it stops replaying.
- The payments connection has a **2-second connect timeout**, so a stopped payments database refuses
  a booking at once instead of hanging it. Measured: 503 in 0.005 s.
- **The deposit is not given back when a guest cancels.** That is the hotel's rule, not a technical
  limit.

## Consequences

- **No booking without its payment and no payment without its booking, through a crash.** Step 5
  killed the app between the decision and the commits; both halves were still there afterwards and
  were finished correctly from the decisions table.
- **Every booking writes to disk five times instead of two**: two PREPAREs, the decision, two COMMIT
  PREPAREDs. Measured at 0.7 ms -> 1.5 ms median on this machine, about twice as long
  (`docs/two-phase-cost.md`); on a laptop running Docker it is nearer two and a half times, and with
  the databases in different cities every one of those five writes would also wait for the network.
- **The locks are held for the whole exchange**, not for a moment at the end. While a booking is
  prepared, nobody can book that room for those nights and nobody can spend that guest's money.
- **If the app dies between the phases, those rows stay locked with no error and no timeout.** Step 5
  showed another guest's request waiting on `transactionid` with `pg_blocking_pids` = `{0}`: no
  session is blocking him, because a promise holds its locks without one. Six locks in the hotel
  database and four in payments had an empty `pid`. There is **no automatic recovery**: somebody has
  to watch `pg_prepared_xacts` on both databases and finish every promise the way the decisions table
  says - `commit` means COMMIT PREPARED, no row or `abort` means ROLLBACK PREPARED.
- A promise left behind also keeps one of the ten `max_prepared_transactions` slots. Ten forgotten
  promises and no booking can be made at all.
- **The confirmation email is queued before the commit**, so a booking aborted at its last step can
  still have sent one. P12c's outbox fixes that.
- It works **only because both databases are ours**. A card company's system does not speak
  `PREPARE TRANSACTION`, and would never let our app hold its transaction open across a network.

## Rejected

- **One after the other.** The half-finished booking of Step 2: R901 booked, nobody paid, and no
  record that the two belonged together.
- **One database for both.** The cheapest correct answer, and the right one if the hotel could keep
  the money in its own database - one COMMIT and none of the above. Here the payments database stands
  for a separate system that the hotel does not own.
- **A saga** - commit each step as you go, and undo by compensation when a later one fails. No locks
  held across two systems and no coordinator to die in the middle, but the half-finished states are
  visible to everybody while they last, and a compensation can itself fail. That is L06.4 and P12c,
  and it is the answer for a real card company.
- **Writing the key or the payment first and committing it.** Any order in which one side commits
  alone has the Step 2 window; the only difference is which half is left over.

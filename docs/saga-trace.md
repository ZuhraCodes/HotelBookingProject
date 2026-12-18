# A booking that cannot hold the card company's transaction

ADR-007 committed the booking and its deposit together with `PREPARE TRANSACTION`, and that worked
because both databases were ours. A card company's is not. It answers a request and that is all: it
will not hold a transaction open while a hotel in another country makes up its mind, and it has
never heard of `COMMIT PREPARED`.

So the deposit stops being one half of a commit and becomes a step: the booking is a saga of three
steps, each committed as it is done, each with its own undo.

```
hold the room      ->  charge the card      ->  confirm
Pending, committed     the card company's       Confirmed + the outbox note,
                       own answer               one COMMIT
      |                      |
      | release              | refund
      v                      v
   Cancelled              compensated      (and if the refund is refused: stuck)
```

`saga_runs` is the one row that says how far a booking got. It is written in the same hotel
transaction as the step itself, so there is never a step done that the log does not know about -
that is the whole difference between a saga that can be carried on and a half-finished job nobody
can finish (`docs/two-databases.md`, Step 2 of P12b).

Output below is from one machine. The ids come from the sequence, so yours will differ.

## Step 3: the card says no

`docs/requests/maya-r7.json` and `docs/requests/nora-r7.json` are booked; then
`docs/requests/ali-r7.json`, and Ali has 100.00 against a deposit of 240.00:

```
HTTP/1.1 402 Payment Required
{"title":"DepositDeclined","status":402,
 "detail":"The card company declined the deposit for this stay. Nothing was taken."}
```

Four tables, read straight afterwards:

```
reservations                                   saga_runs
  id  | guest | room |  status                   id  |    state    | amount | charge_request
------+-------+------+-----------               -----+-------------+--------+----------------
 R101 | Maya  | R7   | Confirmed                R101 | done        | 240.00 | c-R101
 R102 | Nora  | R7   | Confirmed                R102 | done        | 240.00 | c-R102
 R103 | Ali   | R7   | Cancelled                R103 | compensated | 240.00 | c-R103

charges (the payments database)                accounts
 request_id | reservation |   kind   | amount     guest  | balance | closed
------------+-------------+----------+--------   --------+---------+-------
 c-R101     | R101        | charge   | 240.00     ali     |  100.00 | f
 c-R102     | R102        | charge   | 240.00     maya    |  260.00 | f
 c-R103     | R103        | declined |   0.00     nora    |  260.00 | f
```

Three things worth looking at.

**R103 is Cancelled, not deleted.** The room it was holding is free again - the exclusion constraint
only counts Pending and Confirmed - but the attempt is still on the record. Deleting it would lose
the fact that Ali tried and why it failed.

**The declined attempt has a row of its own**, under the request id `c-R103`. The card company is
asked with a request id it has seen before if the same booking is retried, and answers the same
thing instead of charging twice. A decline is an answer, and answers are recorded (ADR-005's rule,
now on the other side of a network call).

**Ali's 100.00 is untouched.** Nothing was taken, so nothing had to be given back.

## Step 4: the crash after the money is taken

The dangerous gap in a saga is between a step being done out there and being written down here.
`HOTEL_CRASH_AFTER_CHARGE=1` stops the app in exactly that gap, right after the card company has
taken the deposit and before `saga_runs` says `charged`. Then `docs/requests/nora-r8.json`:

```
curl: (52) Empty reply from server          <- the guest got no answer at all

HOTEL_CRASH_AFTER_CHARGE: c-R104 is charged and the run still says room_reserved - stopping now.
```

What is left behind:

```
  id  | guest | room |  status           reservation_id |     state     | charge_request
------+-------+------+---------         ----------------+---------------+----------------
 R104 | Nora  | R8   | Pending           R104           | room_reserved | c-R104

charges: c-R104 | charge | 240.00        nora: balance 20.00, closed f
```

The money is gone and the log still says `room_reserved`. This is the state that two-phase commit
did not allow and a saga does: a half-finished booking, visible to everybody, with a guest's 240.00
in the hotel's account.

It is not a lie, though - the Pending row **really holds the room**, so nobody else can take it
while this is sorted out. By hand, in psql:

```
INSERT INTO reservations (... 'R8','2026-11-17','2026-11-19','Confirmed');
ERROR:  conflicting key value violates exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'))=(R8, [2026-11-17,2026-11-19))
         conflicts with existing key (R8, [2026-11-16,2026-11-18))
```

That is why the room is held before the card is charged and not after. The other order - charge
first, then try for the room - can take money for a room that is already gone.

### Recovery, when the room has been withdrawn in the meantime

Before the app comes back the front desk takes R8 out of service, and Nora's card is closed:

```sql
UPDATE rooms    SET in_service = false WHERE number = 'R8';
UPDATE accounts SET closed     = true  WHERE guest_email = 'nora@example.com';
```

On the next start, before a single request is served:

```
Recovery: R104 was room_reserved, now stuck.
```

It is the same code a request runs - `resume_unfinished` drives the run on from whatever state it is
in - so a resumed charge is the same charge, under the same request id. Here the step before
confirming asks the front desk whether the room is still in service, finds it is not, and turns
round into compensation: let the room go, give the money back. The room goes:

```
 reservation_id | state |  refund  |    outcome    |                   note
----------------+-------+----------+---------------+-------------------------------------------
 R104           | stuck | r-R104   | RoomWithdrawn | refund r-R104 refused: the card is closed

R104 -> Cancelled        charges: c-R104 | charge | 240.00   (and no refund row)
```

The money does not. A compensation can fail, and this is what that looks like: `stuck`, with the
reason written down, the refund's request id reserved, and the amount owed in the same row. It is
not retried in a loop, because no number of retries will open a closed card. It is an in-tray:

```sql
SELECT reservation_id, guest_email, amount, note FROM saga_runs WHERE state = 'stuck';

 R104 | nora@example.com | 240.00 | refund r-R104 refused: the card is closed
```

One query, and a person knows who to telephone and how much to send them. Compare ADR-007's
equivalent - a prepared transaction nobody knew about, holding locks with `pg_blocking_pids` = `{0}`
and no error anywhere.

### The same crash, when the refund works

R8 back in service, `docs/requests/maya-r8.json`, the same crash switch, then R8 withdrawn again -
but Maya's card is open:

```
HOTEL_CRASH_AFTER_CHARGE: c-R105 is charged and the run still says room_reserved - stopping now.
R105 -> Pending        maya: balance 20.00

Recovery: R105 was room_reserved, now compensated.

 reservation_id |    state    | charge_request | refund_request |    outcome
----------------+-------------+----------------+----------------+---------------
 R105           | compensated | c-R105         | r-R105         | RoomWithdrawn

R105 -> Cancelled      charges: c-R105 | charge | 240.00        maya: balance 260.00
                                r-R105 | refund | 240.00
```

Both halves undone, the guest whole again, and two rows in the card company's ledger saying exactly
what happened - which is what a refund is: not an erased charge, but a second entry.

## The five answers a booking can get

| | | |
|---|---|---|
| 201 | the saga finished | `done`, the room is the guest's, a note is in the outbox |
| 402 `DepositDeclined` | the card said no | `compensated`, the room let go, nothing taken |
| 409 `RoomWithdrawn` | the room went out of service after the deposit | `compensated`, refunded |
| 503 `DepositUnconfirmed` | the card company did not answer | the room let go, and a refund sent for a charge that may never have been made - the card company voids it if so |
| 409 `BookingInProgress` | a repeat arrived while its own booking was still being made | `Retry-After: 1` |

The last one is P11's idempotency key meeting a booking that now takes three commits: the key is
claimed in the first one, so a client that retries too early finds the key taken and the answer not
yet decided. Telling it to come back in a second is honest; making up an answer would not be.

## What the saga costs that two-phase commit did not

- **Half-finished states are visible.** For as long as a saga is between steps, the world can see a
  Pending reservation and a charge with no booking confirmed. With 2PC nobody could see either.
- **Compensation is not a rollback.** The charge stays on the card company's ledger with a refund
  next to it; a guest reading a statement sees both.
- **A compensation can fail**, and then a person is in the loop. `stuck` is a row, not an exception.
- **It needs a log of its own.** `saga_runs` is three more writes a booking, and every state change
  is a compare-and-set, so two processes resuming the same run cannot both drive it.

What it buys: no lock held across two systems, no coordinator whose death freezes rows with no
error, and a shape that works against a company that will never run our transaction. ADR-008.

# Two databases, one booking

## One after the other (Step 2)

Omar books R8 for the night of 24 December: booking R901 and a deposit of 120 EUR. Two psql
sessions, one per database, with me as the app.

| Moment | Hotel database | Payments database |
|--------|----------------|-------------------|
| Both pieces of work done | R901 written, not committed | 120 taken from Omar, payment written, not committed |
| The hotel database commits | R901 committed: everybody can see it | still not committed |
| The app dies before the second COMMIT | R901 Confirmed | the transaction is rolled back: no payment, Omar still has 500.00 |

What the two databases answered afterwards:

```
SELECT id, guest_name, room, check_in, status FROM reservations WHERE id = 'R901';
  id  | guest_name | room |  check_in  |  status
------+------------+------+------------+-----------
 R901 | Omar       | R8   | 2026-12-24 | Confirmed

SELECT count(*) AS payments_for_r901 FROM payments WHERE reservation_id = 'R901';   -->  0
SELECT balance FROM accounts WHERE guest_email = 'omar@example.com';                -->  500.00
```

A booking with no payment. Nothing anywhere records that the two belonged together, so nothing will
ever finish the second half. The only repair is by hand - `DELETE FROM reservations WHERE id = 'R901'` -
and only if somebody notices.

## Promises first (Step 2)

The same booking, R902, with `PREPARE TRANSACTION` instead of `COMMIT`.

| Moment | Hotel database | Payments database |
|--------|----------------|-------------------|
| Both prepared | booking-R902: nobody can see it | payment-R902: Omar still shows 500.00 |
| Both psql sessions closed | still prepared | still prepared |
| Decision written | decisions: R902 commit | - |
| COMMIT PREPARED on both | R902 Confirmed | 120.00 taken, Omar has 380.00 |

After both sessions had quit, each database still held its half:

```
-- hotel                                    -- payments
     gid      | owner | database                 gid      | owner | database
--------------+-------+----------           --------------+-------+----------
 booking-R902 | hotel | hotel                payment-R902 | hotel | payments

SELECT count(*) FROM reservations WHERE id = 'R902';   -->  0   (nobody can see it yet)
SELECT balance FROM accounts WHERE guest_email = 'omar@example.com';   -->  500.00
```

The promises outlived the sessions that made them. Whoever comes back - me, or a restarted
coordinator - can finish the job, because each side is still holding its half. After writing the
decision first and then `COMMIT PREPARED` on both: R902 is Confirmed, the payment row exists, Omar
has 380.00, and `pg_prepared_xacts` is empty on both databases.

## The coordinator killed between the phases (Step 5)

The app was started with `HOTEL_CRASH_BETWEEN_PHASES=1` and Maya booked R7 for 12-14 November. curl
got no answer; the app's last line was:

```
HOTEL_CRASH_BETWEEN_PHASES: booking-R105 and payment-R105 are prepared and the decision is written;
stopping before either database is told.
```

**What was left.** One promise on each database, and the decision already committed:

```
-- hotel                       -- payments                  -- hotel
     gid      | database            gid      | database      reservation_id | decision
--------------+----------      --------------+----------    ----------------+----------
 booking-R105 | hotel           payment-R105 | payments       R105           | commit

SELECT balance FROM accounts WHERE guest_email = 'maya@example.com';   -->  260.00  (untouched)
```

Both databases were healthy. Neither may finish on its own, so both waited.

**Who waited, and on what.** The app was restarted normally and Omar booked R7 for 13-15 November -
the 13th is one of Maya's nights. His request never came back:

```
SELECT pid, state, wait_event_type, wait_event, pg_blocking_pids(pid) FROM pg_stat_activity
WHERE wait_event_type = 'Lock';
 pid | state  | wait_event_type |  wait_event   | pg_blocking_pids
-----+--------+-----------------+---------------+------------------
 649 | active | Lock            | transactionid | {0}
```

`{0}` is the point: **no session is blocking him.** A prepared transaction holds its locks without
a session, so there is nobody to ask and no timeout to end the wait.

**The locks nobody holds.** Six in the hotel database and four in payments, all with an empty `pid`:

```
-- hotel                                              -- payments
   locktype    |        on_table         | pid           locktype    |   on_table    | pid
---------------+-------------------------+-----        ---------------+---------------+-----
 relation      | reservations            |             relation      | accounts      |
 relation      | reservations            |             relation      | accounts_pkey |
 relation      | reservations_pkey       |             relation      | payments      |
 relation      | reservations_no_overlap |             transactionid |               |
 relation      | reservation_ids         |
 transactionid |                         |
```

While the promise stands, nobody can book that room for those nights and nobody can spend that
guest's money.

**How it ended.** The decisions table is the authority:

| The decisions table says | On both databases | Why |
|---|---|---|
| `commit` | `COMMIT PREPARED` | The app decided before it died. A database may already have been told; finishing the other way would split the job. |
| nothing for that reservation | `ROLLBACK PREPARED` | The decision is always written first, so nobody can have been told to commit. |
| `abort` | `ROLLBACK PREPARED` | The app decided to undo it. |

R105 said `commit`, so `COMMIT PREPARED 'booking-R105'` in the hotel database and
`COMMIT PREPARED 'payment-R105'` in payments. Half a second after the hotel database was told,
Omar's request finally answered **409 Unavailable** - correctly, because R7 was now Maya's. The end
state: R105 Confirmed, Maya 20.00, Omar 500.00 (his deposit was rolled back with his refused
booking), and `pg_prepared_xacts` empty on both databases.

There is no automatic recovery here. Somebody has to watch `pg_prepared_xacts` on both databases and
finish every promise the way the decisions table says.

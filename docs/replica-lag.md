# How far behind the replica runs

Measured on my laptop, PostgreSQL in Docker, one replica on the same machine. A replica on another
machine would add a network round trip to every number here.

| Moment | replay_lag | bytes_behind |
| --- | --- | --- |
| Nothing happening | (empty) | 0 |
| Straight after inserting 200 000 rows | 1.9 ms (old) | 32 116 176 |
| One second later | 0.5 ms | 736 |

Three bursts of 200 000 rows, timed from the moment the INSERT returned until the replica could
count all 200 000:

| Run | Time until the replica had the last row |
| --- | --- |
| 1 | 134 ms |
| 2 | 190 ms |
| 3 | 113 ms |

## Which column to trust right after a large write

**`bytes_behind`.** Straight after the burst, `replay_lag` still showed 1.9 ms - the quiet figure
from before the burst - while the replica was 32 MB behind. `replay_lag` is the lag of the last
change the replica has **confirmed**, not of the change it is still applying, so during a burst it
reports a past that has stopped being true. `bytes_behind` is a distance between two positions in
the same log, so it cannot be out of date: it is the honest number at that moment.

When nothing is happening the reverse is true: `replay_lag` is empty (there is nothing to report)
and `bytes_behind` is 0, which together mean "caught up".

## What this means for reads

A read sent to the replica within about **150 ms** of a large write can miss it, and a read within
a millisecond or two of a single booking can too. That is why P12's read-your-writes window is
**5 seconds**: about thirty times the worst burst measured here, and a few thousand times the lag
after one booking.

## Step 5: what stopping the replica did

**Experiment 1 - asynchronous replication (how P12 leaves the hotel).** With the replica stopped,
`GET /reservations/R101` answered **200 from the primary**: the read failed on the replica and was
asked again on the primary, and the app logged
`The replica did not answer (terminating connection due to administrator command); reading from the
primary.` A booking sent at the same moment answered **201 in 0.006 s**. Bookings never needed the
replica, and reads only needed it to be *tried*.

**Experiment 2 - `synchronous_commit = remote_apply`.** With `synchronous_standby_names = '*'` the
replica became `sync`, and a booking read back straight away with no cookie answered **200 from the
replica**: no read is ever stale. Then the replica was stopped and Ali's booking was sent with
`--max-time 10`:

```
curl: 000 in 10.001640 s      # curl gave up: no answer at all

SELECT wait_event, state, query FROM pg_stat_activity WHERE wait_event = 'SyncRep';
 wait_event | state  | query
------------+--------+--------
 SyncRep    | active | COMMIT

SELECT count(*) FROM reservations WHERE guest_name = 'Ali';  -->  0
```

The primary had committed locally and was waiting for a machine that was gone. When the replica was
started again the same query answered **1**: the booking had been saved all along, and the guest was
never told. Waiting for the replica removes stale reads and replaces them with bookings that hang,
and then succeed in silence.

What one single-row commit cost, measured with psql's `\timing`, five commits each (both servers on
one laptop; between two cities the wait adds a network round trip to every booking):

| Setting | Time per commit |
| --- | --- |
| Do not wait for the replica (`off`) | 0.35 - 1.34 ms |
| Wait until the replica has it on disk (`on`) | 0.51 - 1.42 ms |
| Wait until the replica has applied it (`remote_apply`) | 0.57 - 1.52 ms |

The primary was then put back to asynchronous replication (`sync_state = async`), which is how P12
leaves the hotel.

# What two-phase commit costs

Measured with the Step 4 tool (`tools/commit_cost.py`): the same job - one row in each database -
200 times each way, taking turns, after 20 to warm up. Both databases on the same machine.

| Run | One after the other (median) | Two-phase commit (median) | Two-phase adds |
|-----|------------------------------|---------------------------|----------------|
| 1 | 0.7 ms | 1.5 ms | 0.8 ms |
| 2 | 0.7 ms | 1.5 ms | 0.8 ms |
| 3 | 0.7 ms | 1.5 ms | 0.8 ms |

95th percentiles: 0.8-1.2 ms one after the other, 1.8-1.9 ms with two-phase commit.

## Why about twice as long

One after the other writes to disk **twice**: one COMMIT in each database. Two-phase commit writes
**five** times - `PREPARE TRANSACTION` in each, the decision row, and `COMMIT PREPARED` in each -
and every one of those waits for its own disk.

| Step | One after the other | Two-phase commit |
|---|---|---|
| The work | one row in each database | one row in each database |
| Phase one | - | `PREPARE TRANSACTION` on both: 2 writes |
| The decision | - | one row in the decisions table: 1 write |
| Making it permanent | `COMMIT` on each: 2 writes | `COMMIT PREPARED` on both: 2 writes |
| Locks held | each for its own commit | both, for the whole exchange |

Two writes against five is the bill, and it is paid on every booking.

## What the number does not show

For the whole 1.5 ms the room **and** the guest's money are locked - not for a moment at the end,
but from the first PREPARE until the last COMMIT PREPARED. Another guest who wants one of those
nights waits for the whole exchange, and if the coordinator dies in the middle she waits until a
person finishes the job (Step 5, `docs/two-databases.md`).

These numbers come from one machine with fast disks, which is why they are so much smaller than a
laptop running three databases in Docker Desktop. The **ratio** is what travels: about two to two
and a half times. With the two databases in different cities, every one of those five writes would
also wait for the network, and the gap would be far larger than twice.

# Two machines editing one special request, and no clock to settle it

The guest can change what they asked for - "late checkout", "extra bed" - from the website, and the
front desk can change it from a tablet at the counter. Both write to the same reservation, and the
tablet is sometimes offline when it is written on. Something has to decide which edit is newer.

A timestamp cannot. The two machines' clocks disagree, by seconds after an hour of drift and by
minutes if one was set by hand; last-write-wins on a wall clock quietly throws away the edit whose
machine happened to be running slow. Worse, it cannot tell the difference between the two cases that
actually matter:

- the tablet **saw** the website's edit and is changing it on purpose, and
- the tablet **never saw** it, and the two edits are about the same thing with no relation between
  them.

A version vector can tell them apart, because it counts changes instead of measuring time. One
counter per machine: `A` is this app, `B` is the front desk's tablet. Every edit says which version
it was based on, and the stored version says what has happened so far.

```
based_on vs stored, counter by counter:

every counter equal                  -> SAME    accept, count this machine's change
every based_on counter >= stored     -> NEWER   accept (the edit has seen everything stored)
every based_on counter <= stored     -> OLDER   refuse: 409 VersionStale
one higher here, another higher there-> CLASH   keep both: 409 EditClash
```

No clock appears anywhere in that, and no counter is ever read from a client and trusted: an edit
claiming a higher `A` than machine A has ever reached is refused as a bad request, because only A
counts A's changes.

Output below is from the running app, against `R101`, which starts with no special request and the
empty version `{}`.

## The three answers

**1. The guest asks for a late checkout** (`docs/requests/maya-late-checkout.json`, `basedOn: {}`).
Nothing has been changed yet, so `{}` versus `{}` is SAME: accepted, and A counts its change.

```
HTTP/1.1 200 OK
{"id":"R101","specialRequest":"late checkout","version":{"A":1}}
```

**2. A second edit still based on `{}`** (`docs/requests/maya-early-check-in.json`) - a stale browser
tab, or a retry sent from a copy read before the first edit. `{}` versus `{"A":1}` is OLDER:

```
HTTP/1.1 409 Conflict
{"title":"VersionStale","status":409,
 "detail":"Your copy is older than the reservation's: read it again, then make your change."}
```

The stored text is untouched. This is the case last-write-wins gets wrong in the most ordinary way:
it would have replaced the newer text with the older one and told nobody.

One exception is built in: if an OLDER edit carries **the same text that is already stored**, it is
answered 200 instead of 409. That is a retry whose first reply was lost, and the honest answer to
"please store this" is "it is stored".

**3. The front desk's tablet edited on its own** (`docs/requests/front-desk-extra-bed.json`,
`basedOn: {"B":1}`). It has made a change of its own that this app has never seen, and it has not
seen A's. `{"B":1}` versus `{"A":1}`: neither is ahead of the other.

```
HTTP/1.1 409 Conflict
{"title":"EditClash","status":409,
 "detail":"This change and the reservation's were made without seeing each other. Both are kept;
           the front desk will decide."}
```

The reservation keeps what it had, and the clash is written down in full:

```
 reservation_id | kept_request  | kept_version | other_request | other_version
----------------+---------------+--------------+---------------+---------------
 R101           | late checkout | {"A": 1}     | extra bed     | {"B": 1}

GET /reservations/R101
{"id":"R101", ... ,"specialRequest":"late checkout","version":{"A":1}}
```

Both sides, both versions, neither thrown away. A person at the counter reads that row and asks the
guest whether they wanted the late checkout, the extra bed or both - which is the only place that
decision can honestly be made, because nothing in the data says which the guest prefers.

The same clash reported again does not pile up:

```
409        select count(*) from clashes;  ->  1
```

`UNIQUE NULLS NOT DISTINCT (reservation_id, other_version, other_request)` sees to that, so a tablet
that retries every thirty seconds until someone deals with it leaves one row, not a thousand.

## One thing this cost to get right

A clash is **refused and still writes something down**, which no other refusal in this app does.
The unit of work commits a 2xx and rolls back everything else - and that rolled the clash back with
the 409, so the answer said "both are kept" and nothing was. The fix is to let the answer decide
rather than its status code: the clash response carries `keeps_writes`, and the transaction is
committed because of it.

```python
# P12c Step 5: a clash is refused and still has something to keep - the two sides of the
# edit, written down for the front desk - so the answer decides, not the status code.
if keeps_writes(answer):
    transaction.commit()
```

It is worth noticing what found this: not a test. Every API test runs against the in-memory store,
where there is no transaction to roll back, so all 45 were green while the real database kept
nothing. It took one `select * from clashes` against PostgreSQL after a 409 that claimed otherwise.

## What a version vector does not do

- **It does not merge.** "late checkout" and "extra bed" are both kept; nothing decides that the
  answer is "late checkout, extra bed". Text cannot be merged without knowing what it means.
- **It grows with the machines.** One counter per machine that has ever edited, kept for ever in the
  `version` column. Two machines is nothing; ten thousand phones each counting their own edits would
  need a different shape.
- **It says nothing about time.** Which edit happened first in real life is not recoverable from a
  version vector, and that is deliberate: what it answers is whether one edit saw the other.
- **The counters are per column, not per booking.** `version` here covers the special request only.
  The room and the dates are decided by the booking rule in the database (ADR-003), not by a vector.

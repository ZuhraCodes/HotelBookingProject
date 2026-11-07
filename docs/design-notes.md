# P03 design notes

## Why design before code
Low-level design decides which classes the app has, what data each class keeps and which methods it has, and which class calls which — before we type the code, so a rule like the overlap check is written once and reused everywhere.

## Where the methods live
- `Cancel()` lives in **Reservation**, because cancelling only changes the reservation's own status (Confirmed → Cancelled) and only the reservation knows its status.
- `HasOverlap(room, stay)` lives in **ReservationStore**, because only the store can see all the reservations and ask each one whether it blocks the room.

## Activity traces
- **Omar, R7, 13–15 November** (Maya has 12–14): First diamond: is check-out after check-in? Yes. Second diamond: does a Confirmed booking share a night? Yes, the 13th. The request ends at "Unavailable · save nothing".
- **Nora, R7, 14–16 November** (Maya has 12–14): First diamond: is check-out after check-in? Yes. Second diamond: does a Confirmed booking share a night? No (Maya checks out on the 14th). The reservation is saved as Confirmed, the email is sent and the request ends at "Accepted + reservation id" (R102).
- **Omar, R8, 15–15 November**: First diamond: is check-out after check-in? No (15 is not after 15). The request ends at "InvalidDates · save nothing"; the second diamond is never reached.

## Prediction
Nora R7 14–16 Nov → **Accepted R102**, because she does not share a night with Maya (12–14) and she is the second reservation saved in the store (Omar was refused).
Result: correct — the program printed "Nora books R7 14-16 Nov: Accepted R102".

## The race
Prediction: R7 will have **2** Confirmed reservations for 12–14 November, because both requests check before either one saves.

Result: the program printed "Maya: Accepted R101", "Omar: Accepted R102" and "Confirmed reservations for R7 on 12-14 Nov: 2" — a double booking.
What happened: both requests called `has_overlap` while the store was still empty, so both got "false" and both saved a Confirmed reservation for the same room and nights. The problem appears in `reserve` between the check `self.store.has_overlap(room, stay)` and the act `self.store.save(reservation)` — another request can change the answer in that gap (check-then-act race condition).

# P04 design notes

## Refactoring
Refactoring changes how the code is organised (names, files, which class depends on which) but must not change what the app does: every input gives exactly the same output as before.

Must stay the same:
- The tests from Step 2: all 6 still pass after every move.
- The demo output: the same nine lines as in P03.
- The race demo: still "Double booking!" — refactoring does not fix bugs.

## What our code breaks
- BookingService asks for exactly ReservationStore (D: dependency inversion).
  In P07 we would have to edit BookingService just to use a database.
- BookingService asks for exactly EmailSender (D and O: dependency inversion, open/closed).
  To add SMS confirmations we would have to open BookingService and change its constructor and `reserve()`, and in tests we cannot replace the sender with one that fails, so we cannot prove a failed email keeps the booking.
- All nine classes live in one file, `hotel_booking.py` (S: single responsibility).
  Every change — a date rule, storage, sending — touches the same file, and code is hard to find.

## Proof
- Tests: `python -m unittest -v` → 6 tests passed (OK) after the refactoring, and no test body changed (only `new_service()` and the import line).
- Demo: `python main.py` → the same nine lines as in P03 (compared line by line, no difference).
- Race: `python main.py --race` → still double-booked: "Maya: Accepted R101", "Omar: Accepted R102", "Confirmed reservations for R7 on 12-14 Nov: 2" — refactoring did not fix the bug (P09 fixes it).

# P06 design notes

## Before
- Tests: `python -m unittest -v` → 8 tests passed (OK) on the P04 code.
- Demo: `python main.py` → the same nine lines as in P04 (R7, R8 free; Accepted R101; Unavailable; Accepted R102; InvalidDates; R8 free; cancel True; R7, R8 free; 2 emails).
- Race: `python main.py --race` → "Confirmed reservations for R7 on 12-14 Nov: 2" — still "Double booking!".

## Modules

| Module | Public contract (others may use) | Internal code (only the module, the wiring and the tests) |
|---|---|---|
| Rooms | `Room`, the room catalog promise (`RoomCatalog`) | `InMemoryRoomCatalog` |
| Reservations | `BookingService`, `BookingResult`, `Reservation`, `DateRange`, `Guest`, `ReservationStatus`, the store promise (`ReservationStore`) | `InMemoryReservationStore` |
| Payments | `PaymentStatus`, the payment service promise (`PaymentService`) | `SimulatedPaymentService` |
| Notifications | `Confirmation`, the notification sender promise (`NotificationSender`) | `EmailNotificationSender`, `SmsNotificationSender` |

Python marks internal code with a package per module and an `internal.py` inside it:
`hotel_booking/rooms/__init__.py`, `catalog.py`, `internal.py`.

Notifications got its own `Confirmation` message (the five fields of the
`ReservationConfirmed` event from docs/contexts.md), so it no longer needs the
`Reservation` class and the two modules do not depend on each other in a circle.

## Architecture rules

| Rule | In plain words | Why |
|---|---|---|
| 1 · Reservations uses only the public contracts of other modules | `BookingService` may use the Notifications contract, never the email sender. | Notifications can change how it sends without touching booking. |
| 2 · Rooms does not depend on any other module | Rooms knows nothing about reservations, money or messages. | Rooms is the base everything else builds on. |
| 3 · Payments and Notifications do not depend on Reservations | The arrows point one way, from Reservations outwards. | No dependency circle, ever. |

Checked with import-linter: the three contracts in `pyproject.toml`, run with `lint-imports`.

## Broken on purpose
Added `from hotel_booking.notifications.internal import EmailNotificationSender` to
`hotel_booking/reservations/booking.py`.

Prediction: rule 1 fails and names `booking.py` and the internal sender. Correct.

The 8 behaviour tests stayed green (the app still works); only rule 1 failed:

```
Reservations uses only the public contracts of other modules BROKEN
hotel_booking.reservations is not allowed to import hotel_booking.notifications.internal:
-   hotel_booking.reservations.booking -> hotel_booking.notifications.internal (l.8)
Contracts: 2 kept, 1 broken.
```

The line was removed again and all checks are green. An architecture check sees a
problem in the structure that the behaviour tests cannot see.

## After
- Tests: `python -m unittest -v` → the same 8 tests passed (OK); only the imports and the fake sender (it now receives a `Confirmation` and records `confirmation.reservation_id`) changed.
- Demo: `python main.py` → the same nine lines as in "Before", compared line by line, no difference.
- Race: `python main.py --race` → still "Double booking!" with 2 Confirmed reservations — moving code into modules does not fix bugs (P09 fixes it).
- New: `lint-imports` → "Contracts: 3 kept, 0 broken." 11 green checks in total.

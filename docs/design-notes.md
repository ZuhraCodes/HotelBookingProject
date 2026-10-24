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
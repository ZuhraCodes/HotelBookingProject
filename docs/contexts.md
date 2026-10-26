# Hotel contexts

## Words

| Word | Meaning here | Name in our code |
|---|---|---|
| Stay | Check-in to check-out, half-open: 12–14 Nov = the nights of the 12th and 13th | DateRange (check_in, check_out) |
| Reservation | Guest + room + stay + status, with an id such as R101 | Reservation (id, guest, room, stay, status) |
| Confirmed | The room is promised to this guest for these nights | ReservationStatus.CONFIRMED |
| Guest | The person who books and stays, with a name and an email: Maya, maya@example.com | Guest (name, email) |
| Room | A room the hotel sells, with its number and type: R7 Standard, R8 Deluxe | Room (number, type) |
| Room type | The kind of room, which decides its price: Standard or Deluxe | Room.type |
| Nightly price | What one night in a room costs; Deluxe costs more than Standard | not in code yet |
| Out of service | The room is not on sale for some dates, e.g. R8 is being repaired next week | not in code yet |
| Cancelled | The reservation is withdrawn and kept; it no longer blocks the room (R4) | ReservationStatus.CANCELLED |
| Book | Ask for a room for a stay; the answer is Accepted + id, Unavailable or InvalidDates | BookingService.reserve(guest, room, stay) |
| Cancel | Withdraw a reservation by its id: Maya cancels R101 and R7 is free again | BookingService.cancel(reservation_id) |
| Free rooms | The rooms with no Confirmed reservation sharing a night with the stay: 12–14 Nov → R7, R8 | BookingService.find_free_rooms(stay) |
| Deposit | 30% of the stay's price, taken when the guest books | not in code yet |
| Paid | The deposit was taken successfully | not in code yet |
| Declined | The payment provider refused the deposit | not in code yet |
| Confirmation message | The email or SMS that tells the guest the booking is Accepted, with room and dates | NotificationSender.send_confirmation(reservation) |
| Sent | The message reached the email/SMS provider | not in code yet |
| Failed | The message could not be sent, e.g. the mail server is down (R6) | not in code yet |

## Rooms

Job: knows which rooms the hotel sells.

| Word | Meaning here |
|---|---|
| Room | A room the hotel sells, with its number, type, nightly price and service state: R8 Deluxe |
| Room type | The kind of room, which decides its price: Standard or Deluxe |
| Nightly price | What one night in a room costs; Deluxe costs more than Standard |
| Out of service | The room is not on sale for some dates, e.g. R8 is being repaired next week |

Rules this context owns:
- A room that is out of service is not offered to guests.
- The nightly price depends on the room type (Deluxe costs more than Standard).

Needs from other contexts: nothing.
Tells other contexts: nothing (it only answers Reservations' question "which rooms exist?").

## Reservations

Job: decides whether a guest gets a room for some nights, and keeps every reservation.

| Word | Meaning here |
|---|---|
| Stay | Check-in to check-out, half-open: 12–14 Nov = the nights of the 12th and 13th |
| Reservation | Guest + room number + stay + status, with an id such as R101 |
| Confirmed | The room is promised to this guest for these nights |
| Cancelled | The promise is withdrawn; the nights are free again |
| Guest | The person who books, with a name and an email: Maya, maya@example.com |
| Book | Ask for a room for a stay; the answer is Accepted + id, Unavailable or InvalidDates |
| Cancel | Withdraw a reservation by its id: Maya cancels R101 |
| Free rooms | The rooms with no Confirmed reservation sharing a night with the stay |

Rules this context owns:
- A room never has two Confirmed reservations that share a night.
- Check-out must be after check-in.
- Cancelling a reservation frees its nights for new bookings.

Needs from other contexts: the list of rooms (Rooms); from P17, a deposit taken (Payments).
Tells other contexts: ReservationConfirmed (Notifications).

## Payments

Job: takes deposits and records whether they were paid.

| Word | Meaning here |
|---|---|
| Deposit | 30% of the stay's price, taken when the guest books; it belongs to one reservation id |
| Paid | The deposit was taken successfully |
| Declined | The payment provider refused the deposit |

Rules this context owns:
- The deposit is 30% of the stay's price.
- Only a Paid deposit can be refunded.

Needs from other contexts: the nightly price of the room (Rooms), to work out the stay's price.
Tells other contexts: nothing (it answers Reservations' "take a deposit" with Paid or Declined).

## Notifications

Job: tells guests what happened, by email or SMS.

| Word | Meaning here |
|---|---|
| Confirmation message | The email or SMS that tells the guest the booking is Accepted, with room and dates |
| Sent | The message reached the email/SMS provider |
| Failed | The message could not be sent, e.g. the mail server is down |

Rules this context owns:
- A failed message is recorded as Failed and never changes the reservation.

Needs from other contexts: nothing (everything it needs arrives in the ReservationConfirmed event).
Tells other contexts: nothing.

## Same word, different meaning

| Word | Rooms | Reservations | Payments | Notifications |
|---|---|---|---|---|
| Room | R8: Deluxe, nightly price, in or out of service | Just the number R8 on a reservation | Not used | Text in the message: "Room R8" |
| Status | In service / out of service | Confirmed / Cancelled | Paid / Declined | Sent / Failed |
| Cancel | Take a room off sale | Withdraw a reservation; its nights are free again | Refund a deposit | Not used |

If Notifications could change a reservation's status to Failed, then a failed SMS to Maya would overwrite Confirmed with Failed, R7 would look free again and Maya would lose her room because of a message — exactly what rule R6 forbids.

## Rule owners

| Card | Rule | Owner | Why this owner |
|---|---|---|---|
| 1 | A room never has two Confirmed reservations that share a night. | Reservations | It keeps every reservation of the room, so it can check them all together. |
| 2 | Check-out must be after check-in. | Reservations | The stay is its word, and it refuses wrong dates before anything else is checked. |
| 3 | Cancelling a reservation frees its nights for new bookings. | Reservations | It keeps the reservation status, and only Confirmed reservations block a room; Cancelled ones do not. |
| 4 | A room that is out of service is not offered to guests. | Rooms | It keeps each room's service state, so it knows which rooms are on sale. |
| 5 | The nightly price depends on the room type (Deluxe costs more than Standard). | Rooms | It keeps each room's type and nightly price. |
| 6 | The deposit is 30% of the stay's price. | Payments | Money rules belong to Payments; it asks Rooms for the nightly price. |
| 7 | Only a Paid deposit can be refunded. | Payments | It keeps each deposit's status (Paid or Declined). |
| 8 | A failed message is recorded as Failed and never changes the reservation. | Notifications | It keeps the message status (Sent or Failed), and never touches the reservation (rule R6). |

## Between contexts

### Reservations → Notifications: ReservationConfirmed (event)

Sent when: a reservation is saved as Confirmed.

Fields:
- reservationId: R101
- guestEmail: maya@example.com
- roomNumber: R7
- checkIn: 2026-11-12
- checkOut: 2026-11-14

Reservations does not wait for an answer. A failed message never changes R101 (rule R6).

Never crosses: Reservations' list of reservations. Notifications never reads it.

### Reservations → Rooms: which rooms exist? (question)

Sent when: Reservations lists free rooms for a stay, or checks a room before booking it.

What Reservations sends: nothing (from the practice that adds out of service: the stay, so Rooms can leave out rooms that are out of service on those dates).

The answer and its fields:
- roomNumber: R7, R8
- roomType: Standard, Deluxe

Reservations waits for the answer, then checks its own reservations to decide which of these rooms are free.

Never crosses: reservations. Rooms never sees who booked which room; Reservations never changes a room's price or service state.

### Reservations → Payments: take a deposit (question, from P17)

Sent when: a guest books and the reservation needs a deposit.

What Reservations sends:
- reservationId: R101
- amount: the deposit to take for this stay (the 30% rule itself belongs to Payments, card 6)

The answer and its fields:
- reservationId: R101
- status: Paid or Declined

Reservations waits for the answer.

Never crosses: card numbers and other payment details stay inside Payments; Payments never decides whether a room is free and never changes a reservation's status.

# Quality scenarios

## Stakeholders

| Who | What they care about |
|---|---|
| Guest | Finds a free room quickly; never loses a booking |
| Receptionist | Never promises one room twice; can cancel at the desk |
| Hotel manager (domain expert) | Knows the rules; wants deposits and SMS soon |
| Development team | Can change one area without breaking the others |
| Email/SMS and payment providers | Outside systems that can be slow or down |

## S3 · Availability: a failed message keeps the booking

| Part | S3 |
|---|---|
| Source | The email provider |
| Stimulus | It stops answering |
| Environment | For 10 minutes, during normal bookings |
| Artifact | BookingService.Reserve and the notification sender |
| Response | Every valid booking is still Accepted and saved; the failed message is reported |
| Measure | 0 lost bookings; every failed message is counted |
| Checked in | P04 (R6 test, done) and P10 |

## S1 · Performance: many guests search at once

| Part | S1 |
|---|---|
| Source | 200 guests |
| Stimulus | They search free rooms for 12–14 Nov |
| Environment | Within one minute, during normal operation |
| Artifact | The free-room search: BookingService.find_free_rooms |
| Response | Every guest gets the correct list of free rooms |
| Measure | p95 response time ≤ 1 second; 0 wrong room lists |
| Checked in | P08 (cache) and P23 (load test) |

## S2 · Data integrity: two guests book the same room at the same moment

| Part | S2 |
|---|---|
| Source | 100 pairs of guests |
| Stimulus | Both guests in a pair book the same room for the same nights |
| Environment | At the same moment (concurrent requests) |
| Artifact | BookingService.reserve and the reservation store |
| Response | Exactly one guest of each pair gets a Confirmed reservation; the other gets Unavailable |
| Measure | Exactly 1 Confirmed reservation per pair; 0 double bookings out of 100 pairs |
| Checked in | P09 |

## S4 · Security: a guest tries to read someone else's reservation

| Part | S4 |
|---|---|
| Source | A guest (for example Omar) |
| Stimulus | Tries 100 times to read another guest's reservation (for example Maya's R101) |
| Environment | Logged in as himself, during normal operation |
| Artifact | Looking up a reservation by its id (ReservationStore.find / the view-booking request) |
| Response | The app refuses every attempt and shows only the guest's own reservations |
| Measure | 0 reservations shown to the wrong guest out of 100 attempts |
| Checked in | P21 |

## S5 · Modifiability: the hotel adds SMS confirmations

| Part | S5 |
|---|---|
| Source | The hotel manager |
| Stimulus | Asks for SMS confirmations as well as email |
| Environment | At development time, with the P04 code |
| Artifact | The notification sender (NotificationSender) and main.py |
| Response | A new sender class is added; BookingService is not edited; all tests still pass |
| Measure | 0 edits to BookingService; at most 2 files change |
| Checked in | P04 (SMS sender, done) |

## S6 · Sustainability: searches use less energy

| Part | S6 |
|---|---|
| Source | The development team |
| Stimulus | Runs the same 1,000 free-room searches before and after a change |
| Environment | Same hardware and same data, before and after the change |
| Artifact | The free-room search (BookingService.find_free_rooms and the store) |
| Response | The searches give the same results and use less energy |
| Measure | At least 20% fewer watt-hours per 1,000 completed searches |
| Checked in | P08 and P24 |

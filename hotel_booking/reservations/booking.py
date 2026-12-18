# hotel_booking/reservations/booking.py
"""The booking rule, and the three steps a booking is made of (P12c).

A booking is no longer one call: the saga holds the room (Pending), the card company takes the
deposit, and the hotel confirms. Each step commits on its own system, so a step that is refused is
made amends for rather than rolled back.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from hotel_booking.notifications import Confirmation, NotificationSender
from hotel_booking.reservations.domain import DateRange, Guest, Reservation, ReservationStatus
from hotel_booking.reservations.versions import MACHINE, Comparison, advance, compare
from hotel_booking.rooms import FrontDesk, Room

# P12b: what a booking takes from the guest's card, per night, in euros. The deposit is not given
# back when a guest cancels: that is the hotel's rule (docs/adr-008-sagas-and-one-database.md).
DEPOSIT_PER_NIGHT = Decimal(120)


@dataclass(frozen=True)
class BookingResult:
    """What one step of a booking decided. "Held" means the room is Pending and the deposit is next."""
    outcome: str
    reservation_id: str | None = None
    notification_failed: bool = False


class OverlapRejected(Exception):
    """The store refused a save because the room already has a reservation holding those nights
    (P09). In PostgreSQL the exclusion constraint says so; in the list store the lock in save does."""


@dataclass(frozen=True)
class SpecialRequestState:
    """P12c Step 5: a reservation's special request as it is stored right now."""
    status: ReservationStatus
    text: str | None
    version: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class SpecialRequestEdit:
    """What happened to one edit: Applied, Stale, Clash, Ahead or NotFound."""
    outcome: str
    text: str | None = None
    version: dict[str, int] | None = None


class ReservationStore(Protocol):
    """What BookingService needs from storage. Today a list in memory; from P07 a database."""

    def count(self) -> int: ...
    def has_overlap(self, room: Room, stay: DateRange) -> bool: ...
    def next_reservation_id(self) -> str: ...
    def save(self, reservation: Reservation) -> None: ...
    def find(self, reservation_id: str) -> Reservation | None: ...
    def count_confirmed(self, room: Room, stay: DateRange) -> int: ...
    # P12c Step 5
    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None: ...
    def write_special_request(self, reservation_id: str, request_text: str | None,
                              version: dict[str, int]) -> None: ...
    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None: ...


class BookingService:
    """Owns the booking rule. Uses only the public contracts of Rooms and Notifications."""

    def __init__(self, rooms: list[Room], store: ReservationStore, front_desk: FrontDesk,
                 notifications: NotificationSender, slow_step_seconds: float = 0) -> None:
        self.rooms = rooms
        self.store = store
        self.front_desk = front_desk
        self.notifications = notifications
        self.slow_step_seconds = slow_step_seconds

    def find_free_rooms(self, stay: DateRange) -> list[Room]:
        return [room for room in self.rooms if not self.store.has_overlap(room, stay)]

    # ------------------------------------------------------------------ the saga's three steps

    def hold(self, guest: Guest, room: Room, stay: DateRange) -> BookingResult:
        """Saga step 1: write the reservation as Pending, which holds the room. Nothing is paid yet."""
        if not stay.is_valid():
            return BookingResult("InvalidDates")
        if not self.front_desk.in_service(room) or self.store.has_overlap(room, stay):
            return BookingResult("Unavailable")

        time.sleep(self.slow_step_seconds)  # 0 normally; the race tool makes this step slow

        reservation = Reservation(self.store.next_reservation_id(), guest, room, stay)  # born Pending
        try:
            self.store.save(reservation)
        except OverlapRejected:
            # Another request saved an overlapping reservation after our check and before our save.
            # The check was honest when it ran; it had simply stopped being true. The guest gets the
            # same answer either way.
            return BookingResult("Unavailable")
        return BookingResult("Held", reservation.id)

    def can_confirm(self, reservation_id: str) -> bool:
        """Saga step 3, asked first: is the held room still in service? The front desk has the last word."""
        reservation = self.store.find(reservation_id)
        return reservation is not None and self.front_desk.in_service(reservation.room)

    def confirm(self, reservation_id: str) -> None:
        """Saga step 3: the reservation is Confirmed, and its confirmation is written in the same
        transaction - the outbox row. A note that cannot be written fails the step."""
        reservation = self.store.find(reservation_id)
        if reservation is None or not reservation.confirm():
            raise LookupError(f"There is no held reservation {reservation_id} to confirm.")
        # Notifications gets its own message: the five fields it needs, not the Reservation.
        self.notifications.send_confirmation(
            Confirmation(reservation.id, reservation.guest.email, reservation.room.number,
                         reservation.stay.check_in, reservation.stay.check_out))

    def release(self, reservation_id: str) -> None:
        """The saga decided "not booked": the held room is let go. Already let go is fine."""
        reservation = self.store.find(reservation_id)
        if reservation is not None:
            reservation.release()

    # ------------------------------------------------------------------ the guest's own calls

    def find_reservation(self, reservation_id: str) -> Reservation | None:
        """P12: one reservation, for the guest's booking page. The store's existing find-by-id."""
        return self.store.find(reservation_id)

    def cancel(self, reservation_id: str) -> bool:
        reservation = self.store.find(reservation_id)
        return reservation is not None and reservation.cancel()

    def edit_special_request(self, reservation_id: str, text: str | None,
                             based_on: dict[str, int]) -> SpecialRequestEdit:
        """P12c Step 5: compare the version the edit was based on with the stored one, counter by counter."""
        current = self.store.lock_special_request(reservation_id)
        if current is None or current.status != ReservationStatus.CONFIRMED:
            return SpecialRequestEdit("NotFound")
        if based_on.get(MACHINE, 0) > current.version.get(MACHINE, 0):
            return SpecialRequestEdit("Ahead")  # only this machine counts its own changes
        comparison = compare(based_on, current.version)
        if comparison in (Comparison.SAME, Comparison.NEWER):
            version = advance(based_on, current.version)
            self.store.write_special_request(reservation_id, text, version)
            return SpecialRequestEdit("Applied", text, version)
        if comparison == Comparison.OLDER:
            if current.text == text:
                # The same edit again, after its reply was lost: it is already stored.
                return SpecialRequestEdit("Applied", current.text, current.version)
            return SpecialRequestEdit("Stale")
        self.store.keep_clash(reservation_id, current, text, based_on)
        return SpecialRequestEdit("Clash")

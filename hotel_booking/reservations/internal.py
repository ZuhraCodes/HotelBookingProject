# hotel_booking/reservations/internal.py
from __future__ import annotations

import json
import threading
from datetime import date

from sqlalchemy import exists, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from hotel_booking.reservations.booking import OverlapRejected, SpecialRequestState
from hotel_booking.reservations.domain import DateRange, Guest, Reservation, ReservationStatus
from hotel_booking.reservations.idempotency import KeyClaim
from hotel_booking.rooms import Room

# The name of the exclusion constraint in db/init.sql. The store recognises this one violation
# and turns it into OverlapRejected; any other IntegrityError is a real fault and is re-raised.
NO_OVERLAP_CONSTRAINT = "reservations_no_overlap"
# P11: PostgreSQL's SQLSTATE for a primary-key collision, which is how a repeated key announces
# itself, and for a deadlock, which two bookings claiming keys in a different order can cause.
UNIQUE_VIOLATION = "23505"
DEADLOCK_DETECTED = "40P01"


class InMemoryReservationStore:
    """Keeps reservations in a list. PostgresReservationStore below has the same methods."""

    def __init__(self) -> None:
        self._rows: list[Reservation] = []
        # P12c Step 5: the clashes a test reads, in the shape the clashes table keeps them.
        self.clashes: list[tuple[str, str | None, dict[str, int], str | None, dict[str, int]]] = []
        # save must check and append without another thread fitting in between: this list is the
        # whole database here, so this lock is this store's version of the exclusion constraint.
        self._lock = threading.Lock()

    def count(self) -> int:
        return len(self._rows)

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return any(row.blocks(room, stay) for row in self._rows)

    def next_reservation_id(self) -> str:
        with self._lock:
            return f"R{101 + len(self._rows)}"

    def save(self, reservation: Reservation) -> None:
        with self._lock:
            if self.has_overlap(reservation.room, reservation.stay):
                raise OverlapRejected(
                    f"{reservation.room.number} already has a reservation holding these nights.")
            self._rows.append(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        return next((row for row in self._rows if row.id == reservation_id), None)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return sum(1 for row in self._rows if row.blocks(room, stay))

    # ------------------------------------------------------------------ P12c Step 5

    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None:
        found = self.find(reservation_id)
        if found is None:
            return None
        return SpecialRequestState(found.status, found.special_request, dict(found.version))

    def write_special_request(self, reservation_id: str, request_text: str | None,
                              version: dict[str, int]) -> None:
        found = self.find(reservation_id)
        found.special_request = request_text
        found.version = dict(version)

    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None:
        clash = (reservation_id, kept.text, dict(kept.version), other_text, dict(other_version))
        if clash not in self.clashes:  # the tablet sending the same edit twice is still one clash
            self.clashes.append(clash)


class InMemoryIdempotencyStore:
    """Keeps idempotency keys in a dictionary, the way InMemoryReservationStore keeps reservations in
    a list. The tests use it; the real app uses PostgresIdempotencyStore below."""

    def __init__(self) -> None:
        # key -> (request hash, reservation id once the booking is made)
        self._keys: dict[str, tuple[str, str | None]] = {}
        # The dictionary is the whole table here, so checking and adding under one lock is this
        # store's version of the primary key: two simultaneous claims cannot both succeed.
        self._lock = threading.Lock()

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        with self._lock:
            if key in self._keys:
                stored_hash, stored_reservation_id = self._keys[key]
                return KeyClaim(False, stored_hash, stored_reservation_id)
            self._keys[key] = (request_hash, None)
            return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        with self._lock:
            self._keys[key] = (self._keys[key][0], reservation_id)

    def release(self, key: str) -> None:
        # The booking was refused, so the key must not stay: a later attempt has to be free to try
        # again. In PostgreSQL the rolled-back transaction does this; here it is explicit.
        with self._lock:
            self._keys.pop(key, None)

    def release_for(self, reservation_id: str) -> None:
        # P12c: the saga decided "not booked" for this reservation; whichever key claimed it is freed.
        with self._lock:
            for key, (_, claimed) in list(self._keys.items()):
                if claimed == reservation_id:
                    del self._keys[key]


class ReservationsTables(DeclarativeBase):
    """The tables the Reservations module owns."""


class ReservationRow(ReservationsTables):
    """One row of the reservations table in db/init.sql."""
    __tablename__ = "reservations"
    id: Mapped[str] = mapped_column(primary_key=True)
    guest_name: Mapped[str]
    guest_email: Mapped[str]
    room: Mapped[str]
    check_in: Mapped[date]
    check_out: Mapped[date]
    status: Mapped[str]
    # P12c Step 5: mapped so that a read shows what an edit wrote. Both carry a Python-side default,
    # because a mapped column with none would be sent as an explicit NULL and version is NOT NULL.
    special_request: Mapped[str | None] = mapped_column(default=None)
    version: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict)


class IdempotencyKeyRow(ReservationsTables):
    """One row of the idempotency_keys table in db/init.sql (P11)."""
    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(primary_key=True)
    request_hash: Mapped[str]
    reservation_id: Mapped[str | None]
    # created_at is not mapped on purpose: db/init.sql fills it with now(), and the app never reads
    # it. It is there for the job that deletes keys older than 24 hours.


class PostgresIdempotencyStore:
    """Keeps idempotency keys in PostgreSQL, on the SAME session as PostgresReservationStore - which
    is what puts the key and the booking in one transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        try:
            # A SAVEPOINT, as in PostgresReservationStore.save: in PostgreSQL a failed statement
            # poisons the whole transaction, so without it the SELECT below could not run.
            with self._session.begin_nested():
                self._session.add(IdempotencyKeyRow(key=key, request_hash=request_hash))
                self._session.flush()  # INSERT now: the primary key answers here
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                raise  # anything else is a real fault, not a retry
            # Seen before. Rolling back to the savepoint has already forgotten the refused row.
            stored = self._session.execute(
                select(IdempotencyKeyRow.request_hash, IdempotencyKeyRow.reservation_id)
                .where(IdempotencyKeyRow.key == key)).one()
            return KeyClaim(False, stored.request_hash, stored.reservation_id)
        return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        row.reservation_id = reservation_id
        self._session.flush()

    def release(self, key: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        if row is None:
            return
        self._session.delete(row)
        self._session.flush()

    def release_for(self, reservation_id: str) -> None:
        # P12c: the key is known by the reservation it produced, not by its own name.
        self._session.execute(text("DELETE FROM idempotency_keys WHERE reservation_id = :id"),
                              {"id": reservation_id})


class PostgresReservationStore:
    """Keeps reservations in PostgreSQL. main.py creates one per request (a unit of work): it
    remembers the reservations it hands out, and save_changes writes their changes and commits."""

    def __init__(self, session: Session, rooms: list[Room]) -> None:
        self._session = session
        self._rooms = {room.number: room for room in rooms}
        self._loaded: list[tuple[ReservationRow, Reservation]] = []

    def count(self) -> int:
        return self._session.scalar(select(func.count()).select_from(ReservationRow))

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return self._session.scalar(select(exists(self._holding(room, stay))))

    def next_reservation_id(self) -> str:
        # nextval never hands the same number to two callers, and it does not wait for, or roll
        # back with, the transaction that asked for it. That is exactly what an id needs.
        return f"R{self._session.scalar(text("SELECT nextval('reservation_ids')"))}"

    def save(self, reservation: Reservation) -> None:
        row = ReservationRow(id=reservation.id, guest_name=reservation.guest.name, guest_email=reservation.guest.email,
                             room=reservation.room.number, check_in=reservation.stay.check_in,
                             check_out=reservation.stay.check_out, status=reservation.status.value)
        for attempt in (1, 2):
            try:
                # A SAVEPOINT, so a refused INSERT rolls back only this statement. Without it the
                # whole request's transaction would be poisoned and nothing after it could run.
                with self._session.begin_nested():
                    self._session.add(row)
                    self._session.flush()  # INSERT now: the constraint answers here, not at commit
                return
            except IntegrityError as error:
                if NO_OVERLAP_CONSTRAINT in str(error.orig):
                    raise OverlapRejected(
                        f"{reservation.room.number} already has a reservation holding these nights.") from error
                raise  # a duplicate id, or anything else: a real fault, not a double booking
            except OperationalError as error:
                # P11: two requests that claim keys and insert reservations in a different order
                # can deadlock. PostgreSQL picks a victim and aborts its subtransaction; rolling
                # back to the savepoint leaves the transaction usable, so try once more.
                if getattr(error.orig, "sqlstate", None) != DEADLOCK_DETECTED or attempt == 2:
                    raise

    def find(self, reservation_id: str) -> Reservation | None:
        row = self._session.get(ReservationRow, reservation_id)
        if row is None:
            return None
        reservation = Reservation(row.id, Guest(row.guest_name, row.guest_email), self._rooms[row.room],
                                  DateRange(row.check_in, row.check_out), ReservationStatus(row.status))
        # P12c Step 5: the guest's special request and the version it carries travel with the booking,
        # so GET /reservations/{id} answers with what the last edit stored.
        reservation.special_request, reservation.version = row.special_request, dict(row.version)
        self._loaded.append((row, reservation))
        return reservation

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return self._session.scalar(select(func.count()).select_from(self._holding(room, stay).subquery()))

    # ------------------------------------------------------------------ P12c Step 5

    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None:
        # FOR UPDATE: two edits of one booking at the same moment are compared one after the other,
        # each against what the other left - never both against the same old version.
        row = self._session.execute(text(
            "SELECT status, special_request, version FROM reservations WHERE id = :id FOR UPDATE"),
            {"id": reservation_id}).first()
        if row is None:
            return None
        return SpecialRequestState(ReservationStatus(row.status), row.special_request, dict(row.version))

    def write_special_request(self, reservation_id: str, request_text: str | None,
                              version: dict[str, int]) -> None:
        self._session.execute(text(
            "UPDATE reservations SET special_request = :request, version = CAST(:version AS jsonb) WHERE id = :id"),
            {"request": request_text, "version": json.dumps(version), "id": reservation_id})

    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None:
        # ON CONFLICT DO NOTHING: the tablet sending the same edit twice is still one clash.
        self._session.execute(text(
            "INSERT INTO clashes (reservation_id, kept_request, kept_version, other_request, other_version)"
            " VALUES (:id, :kept, CAST(:kept_version AS jsonb), :other, CAST(:other_version AS jsonb))"
            " ON CONFLICT DO NOTHING"),
            {"id": reservation_id, "kept": kept.text, "kept_version": json.dumps(kept.version),
             "other": other_text, "other_version": json.dumps(other_version)})

    def save_changes(self) -> None:
        """The end of the request: copy each loaded reservation's status to its row; SQLAlchemy writes
        what changed. P11: it flushes rather than commits, because the unit of work owns the transaction."""
        for row, reservation in self._loaded:
            row.status = reservation.status.value
        self._session.flush()

    @staticmethod
    def _holding(room: Room, stay: DateRange):
        # P12c: reservations of this room that hold at least one night of the stay - Pending counts.
        return select(ReservationRow.id).where(
            ReservationRow.room == room.number, ReservationRow.status.in_(("Pending", "Confirmed")),
            ReservationRow.check_in < stay.check_out, stay.check_in < ReservationRow.check_out)

# hotel_booking/api.py
"""The HTTP API: three endpoints that turn HTTP requests into BookingService calls and back,
and GET /stats with what the searches cost.

P11: POST /reservations accepts an optional Idempotency-Key header, so a client that never saw the
first reply can send the same request again and be told about the booking it already made. Every
handler now hands its answer back to the unit of work, which commits one transaction on a 2xx and
rolls it back otherwise.

P12: reads go to a replica that may be a moment behind - except a guest's own reads for a few
seconds after she writes, which go to the primary. Every read says which database answered it in
the Hotel-Read-From header.

It lives outside the four modules and uses only their public contracts. main.py decides
which store the endpoints use, through unit_of_work, and which cache they look in.
"""
from __future__ import annotations

import hashlib
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import ReadAnswer, ReadWork, ReadYourWrites
from hotel_booking.api_saga import BookingSaga, Outcome, SagaAnswer
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (BookingService, DateRange, Guest, IdempotencyStore,
                                        Reservation, ReservationStore, SpecialRequestEdit)
from hotel_booking.rooms import Room

# One request's work (P11). The endpoint hands the unit of work a function; the unit of work opens
# one transaction, gives that function a BookingService and an IdempotencyStore on it, and commits
# when the answer is a 2xx. The key claim and the booking are therefore written together or not at
# all - which is the whole mechanism.
Work = Callable[[BookingService, IdempotencyStore], Response]
UnitOfWork = Callable[[Work], Response]

# P12: which database answered a read. Diagnostic, for watching the replica in the lab.
READ_FROM_HEADER = "Hotel-Read-From"


def answered(answer: ReadAnswer) -> Response:
    """Puts Hotel-Read-From on a read's answer, so you can see where it came from."""
    answer.result.headers[READ_FROM_HEADER] = answer.read_from.value
    return answer.result

FIELDS = ("guestName", "guestEmail", "room", "checkIn", "checkOut")
BODY_DETAIL = "The body must be JSON with guestName, guestEmail, room, checkIn and checkOut."
DATE_DETAIL = "checkIn and checkOut must be dates such as 2026-11-12."
# P12c Step 5: the special request, and the version an edit was based on.
SPECIAL_REQUEST_LIMIT = 200
MAX_COUNTER = 2 ** 31 - 1
EDIT_DETAIL = ("The body must be JSON with specialRequest (a text of 1 to 200 characters, or null) and "
               "basedOn (an object of machine names and whole counts).")


def hash_request(*fields: str) -> str:
    """P11: what this key was first used for. The fields in the order of FIELDS, joined with |."""
    return hashlib.md5("|".join(fields).encode("utf-8")).hexdigest()


class Stats:
    """The four counters of GET /stats. FastAPI runs requests on several threads at once,
    so a lock makes every += 1 exact."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {"searches": 0, "databaseQueries": 0, "cacheHits": 0, "cacheMisses": 0}

    def add(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def as_dict(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class CountingReservationStore:
    """Passes every call on to the real store and counts it: each call is one question to the database."""

    def __init__(self, store: ReservationStore, stats: Stats) -> None:
        self._store = store
        self._stats = stats

    def count(self) -> int:
        self._stats.add("databaseQueries")
        return self._store.count()

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        self._stats.add("databaseQueries")
        return self._store.has_overlap(room, stay)

    def next_reservation_id(self) -> str:
        self._stats.add("databaseQueries")  # P09: nextval is one more question for PostgreSQL
        return self._store.next_reservation_id()

    def save(self, reservation: Reservation) -> None:
        self._stats.add("databaseQueries")
        self._store.save(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        self._stats.add("databaseQueries")
        return self._store.find(reservation_id)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        self._stats.add("databaseQueries")
        return self._store.count_confirmed(room, stay)

    # P12c Step 5: the special request's three calls, counted like every other question.
    def lock_special_request(self, reservation_id: str):
        self._stats.add("databaseQueries")
        return self._store.lock_special_request(reservation_id)

    def write_special_request(self, reservation_id: str, request_text, version) -> None:
        self._stats.add("databaseQueries")
        self._store.write_special_request(reservation_id, request_text, version)

    def keep_clash(self, reservation_id: str, kept, other_text, other_version) -> None:
        self._stats.add("databaseQueries")
        self._store.keep_clash(reservation_id, kept, other_text, other_version)


class Problem(JSONResponse):
    """Problem details (RFC 9457): every error has the same three keys.

    keeps_writes marks the one refusal that still has something to write down: a clash keeps both
    sides of the edit for the front desk (P12c Step 5), so its transaction is committed even though
    the answer is a 409. Every other refusal leaves the database exactly as it was."""

    def __init__(self, status: int, title: str, detail: str, keeps_writes: bool = False) -> None:
        super().__init__({"title": title, "status": status, "detail": detail}, status,
                         media_type="application/problem+json")
        self.keeps_writes = keeps_writes


def problem(status: int, title: str, detail: str, keeps_writes: bool = False) -> Problem:
    """Problem details (RFC 9457): every error has the same three keys."""
    return Problem(status, title, detail, keeps_writes)


def keeps_writes(answer: Response) -> bool:
    """Whether a request that was refused still wrote something the transaction must keep."""
    return 200 <= answer.status_code < 300 or getattr(answer, "keeps_writes", False)


def parse_date(text: Any) -> date | None:
    """A date written exactly like 2026-11-12, otherwise None."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def to_http(answer: SagaAnswer) -> JSONResponse:
    """Turns the saga's answer into an HTTP status code and a JSON body (L04)."""
    if answer.outcome == Outcome.BOOKED:
        # The confirmation is a row in the same commit as the booking (the outbox): it cannot fail apart.
        return JSONResponse({"id": answer.reservation_id, "status": "Confirmed", "notificationFailed": False}, 201)
    if answer.outcome == Outcome.DEPOSIT_DECLINED:
        return problem(402, "DepositDeclined",
                       "The card company declined the deposit for this stay. Nothing was taken.")
    if answer.outcome == Outcome.ROOM_WITHDRAWN:
        return problem(409, "RoomWithdrawn", "The room went out of service before the booking could be "
                                             "confirmed. Any deposit taken is being refunded.")
    if answer.outcome == Outcome.DEPOSIT_UNCONFIRMED:
        return problem(503, "DepositUnconfirmed", "The card company did not answer, so nothing was booked. "
                                                  "Any deposit it took will be refunded.")
    if answer.in_progress:
        response = problem(409, "BookingInProgress", "This booking is still being made. Send the same request "
                                                     "again in a moment.")
        response.headers["Retry-After"] = "1"
        return response
    if answer.key_reused:
        return problem(422, "IdempotencyKeyReused", "This key was used for a different request.")
    if answer.refused == "Unavailable":
        return problem(409, "Unavailable",
                       "The room is booked, or out of service, for at least one night of this stay.")
    return problem(400, "InvalidDates", "checkOut must be after checkIn.")


def edit_to_http(edit: SpecialRequestEdit, reservation_id: str) -> JSONResponse:
    """P12c Step 5: what happened to one special-request edit."""
    if edit.outcome == "Applied":
        return JSONResponse({"id": reservation_id, "specialRequest": edit.text, "version": edit.version})
    if edit.outcome == "Stale":
        return problem(409, "VersionStale", "Your copy is older than the reservation's: read it again, then "
                                            "make your change.")
    if edit.outcome == "Clash":
        return problem(409, "EditClash", "This change and the reservation's were made without seeing each "
                                         "other. Both are kept; the front desk will decide.",
                       keeps_writes=True)
    if edit.outcome == "Ahead":
        return problem(400, "InvalidRequest", "basedOn counts changes on machine A that machine A never made.")
    return problem(404, "NotFound", f"There is no confirmed reservation {reservation_id}.")


def parse_edit(body: Any) -> tuple[str | None, dict[str, int]] | None:
    """The special request and the version it was based on, or None if the body is not that."""
    if not isinstance(body, dict) or "specialRequest" not in body or "basedOn" not in body:
        return None
    request_text, based_on = body["specialRequest"], body["basedOn"]
    # null is the only way to say "nothing": an empty text is refused, not stored as a second "nothing".
    if request_text is not None and (not isinstance(request_text, str)
                                     or not 1 <= len(request_text) <= SPECIAL_REQUEST_LIMIT):
        return None
    if not isinstance(based_on, dict) or not all(
            isinstance(name, str) and type(count) is int and 0 <= count <= MAX_COUNTER
            for name, count in based_on.items()):
        return None
    return request_text, based_on


def create_app(rooms: list[Room], unit_of_work: UnitOfWork, reads: ReadWork, own_writes: ReadYourWrites,
               saga: BookingSaga, stats: Stats, cache: AvailabilityCache,
               notification_counts: Callable[[], NotificationCounts] | None = None) -> FastAPI:
    # docs/openapi.yaml is the contract, so FastAPI must not publish one of its own.
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    def not_json(request, error) -> JSONResponse:
        return problem(400, "InvalidRequest", BODY_DETAIL)

    @app.get("/openapi.yaml")
    def contract() -> Response:
        return Response(Path("docs/openapi.yaml").read_text(encoding="utf-8"), media_type="application/yaml")

    @app.get("/stats")
    def read_stats() -> JSONResponse:
        counters = stats.as_dict()
        if notification_counts is not None:
            # P10: the queue's four counters, read through the Notifications contract, so the Api
            # never imports that module's internal code and the L03 boundary still holds.
            counts = notification_counts()
            counters |= {"notificationsAccepted": counts.accepted, "notificationsRejected": counts.rejected,
                         "notificationsCompleted": counts.completed, "notificationsQueued": counts.queued}
        return JSONResponse(counters)

    @app.get("/rooms/availability")
    def find_free_rooms(request: Request, checkIn: str = "", checkOut: str = "", limit: str = "20",
                        after: str = "") -> Response:
        check_in, check_out = parse_date(checkIn), parse_date(checkOut)
        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)
        stay = DateRange(check_in, check_out)
        if not stay.is_valid():
            return problem(400, "InvalidDates", "checkOut must be after checkIn.")
        if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
            return problem(400, "InvalidRequest", "limit must be a whole number from 1 to 100.")

        def answer(free: list[Room]) -> JSONResponse:
            # Cursor pagination (L04): the rooms after the last one the client has seen, in text order.
            rest = sorted((room for room in free if room.number > after), key=lambda room: room.number)
            page = rest[:int(limit)]
            return JSONResponse({
                "checkIn": checkIn, "checkOut": checkOut,
                "rooms": [{"number": room.number, "type": room.type} for room in page],
                "next": page[-1].number if len(rest) > len(page) else None,
            })

        stats.add("searches")
        # Cache-aside (L04): Redis first; only on a miss ask PostgreSQL, then keep a copy.
        cache_key = cache.key(checkIn, checkOut)
        cached = cache.get(cache_key)
        if cached is not None:
            stats.add("cacheHits")
            numbers = cached.split(",")
            return answer([room for room in rooms if room.number in numbers])

        stats.add("cacheMisses")

        def search(service: BookingService) -> Response:
            free = service.find_free_rooms(stay)
            cache.set(cache_key, ",".join(sorted(room.number for room in free)))
            return answer(free)

        # P12: a search may be a moment old, so it goes to the replica - unless this guest has just
        # written, in which case her own booking must already be visible to her.
        return answered(reads(own_writes.choose(request), search))

    # P12: one reservation - the guest's booking page. It reads the replica, except for a guest who
    # has just written: she reads the primary, which certainly has her booking.
    @app.get("/reservations/{reservation_id}")
    def read_reservation(request: Request, reservation_id: str) -> Response:
        def find(service: BookingService) -> JSONResponse:
            found = service.find_reservation(reservation_id)
            if found is None:
                return problem(404, "NotFound", f"There is no reservation {reservation_id}.")
            return JSONResponse({"id": found.id, "room": found.room.number,
                                 "checkIn": found.stay.check_in.isoformat(),
                                 "checkOut": found.stay.check_out.isoformat(), "status": found.status.value,
                                 "specialRequest": found.special_request, "version": found.version})

        return answered(reads(own_writes.choose(request), find))

    @app.post("/reservations")
    def reserve(body: Any = Body(None),
                idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> Response:
        if not isinstance(body, dict) or not all(isinstance(body.get(field), str) and body[field] for field in FIELDS):
            return problem(400, "InvalidRequest", BODY_DETAIL)
        check_in, check_out = parse_date(body["checkIn"]), parse_date(body["checkOut"])
        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)
        room = next((room for room in rooms if room.number == body["room"]), None)
        if room is None:
            return problem(400, "UnknownRoom", f"There is no room {body['room']}.")

        guest, stay = Guest(body["guestName"], body["guestEmail"]), DateRange(check_in, check_out)
        # P12c: the booking is a saga - hold the room, charge the card, confirm. The saga owns its own
        # transactions, clears the search cache after every step that changed a room, and writes the
        # outbox note in the same commit as the confirmation.
        answer = to_http(saga.book(guest, room, stay, idempotency_key,
                                   hash_request(*(body[field] for field in FIELDS))))
        if answer.status_code == 201:
            own_writes.remember(answer)  # P12: her next reads go to the primary for a while
        return answer

    # P12c Step 5: the guest's special request, with the version it was based on.
    @app.put("/reservations/{reservation_id}/special-request")
    def update_special_request(reservation_id: str, body: Any = Body(None)) -> Response:
        edit = parse_edit(body)
        if edit is None:
            return problem(400, "InvalidRequest", EDIT_DETAIL)
        request_text, based_on = edit

        def change(service: BookingService, _keys: IdempotencyStore) -> Response:
            return edit_to_http(service.edit_special_request(reservation_id, request_text, based_on),
                                reservation_id)

        answer = unit_of_work(change)
        if answer.status_code == 200:
            own_writes.remember(answer)  # P12: her next read must show her new version
        return answer

    @app.delete("/reservations/{reservation_id}")
    def cancel(reservation_id: str) -> Response:
        def do_cancel(service: BookingService, keys: IdempotencyStore) -> Response:
            if not service.cancel(reservation_id):
                return problem(404, "NotFound", f"There is no confirmed reservation {reservation_id}.")
            return Response(status_code=204)

        answer = unit_of_work(do_cancel)
        if answer.status_code == 204:
            cache.invalidate()  # after the unit of work: the cancel is saved in PostgreSQL
            own_writes.remember(answer)  # P12: a cancel is a write too
        return answer

    return app

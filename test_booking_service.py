"""The booking rule, exercised through the saga: a booking is hold, charge, confirm (P12c)."""
import unittest
from datetime import date

from hotel_booking.api_saga import BookingSaga, HotelWork, InMemorySagaLog, Outcome
from hotel_booking.notifications.internal import SmsNotificationSender
from hotel_booking.payments.internal import InMemoryCardCompany, STARTING_BALANCES
from hotel_booking.reservations import BookingService, DateRange, Guest
from hotel_booking.reservations.internal import InMemoryIdempotencyStore, InMemoryReservationStore
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryFrontDesk

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


class FakeNotificationSender:
    """A stand-in sender for tests: remembers the confirmations it would send, or fails on purpose."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[str] = []

    def send_confirmation(self, confirmation) -> None:
        if self.fail:
            raise RuntimeError("The mail server is down.")
        self.sent.append(confirmation.reservation_id)


def new_saga(failing_sender: bool = False, sender=None):
    """The only place that builds the service and its saga: a booking is three steps now."""
    store = InMemoryReservationStore()
    sender = sender if sender is not None else FakeNotificationSender(failing_sender)
    service = BookingService([R7, R8], store, InMemoryFrontDesk(), sender)
    # One keys store and one saga log for the whole test, as one table serves a whole run: built
    # once here, not inside the lambda, or every transaction would get a fresh empty log.
    keys, runs = InMemoryIdempotencyStore(), InMemorySagaLog()
    saga = BookingSaga(lambda work: work(HotelWork(service, keys, runs)),
                       InMemoryCardCompany(STARTING_BALANCES))
    return saga, service, store, sender


def outcome(answer) -> str:
    """What the guest is told: the decided outcome, or why step 1 refused to hold the room."""
    return answer.outcome.value if answer.outcome is not None else answer.refused


class BookingServiceTests(unittest.TestCase):
    def test_maya_gets_r7_when_it_is_free(self):
        saga, _, _, _ = new_saga()
        answer = saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual((Outcome.BOOKED, "R101"), (answer.outcome, answer.reservation_id))

    def test_omar_is_refused_when_a_night_is_shared(self):
        saga, _, store, _ = new_saga()
        saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual("Unavailable", outcome(saga.book(OMAR, R7, nov(13, 15))))
        self.assertEqual(1, store.count())

    def test_nora_can_arrive_on_the_day_maya_leaves(self):
        saga, _, _, _ = new_saga()
        saga.book(MAYA, R7, nov(12, 14))
        answer = saga.book(NORA, R7, nov(14, 16))
        self.assertEqual((Outcome.BOOKED, "R102"), (answer.outcome, answer.reservation_id))

    def test_check_out_must_be_after_check_in(self):
        saga, _, store, _ = new_saga()
        self.assertEqual("InvalidDates", outcome(saga.book(OMAR, R8, nov(15, 15))))
        self.assertEqual(0, store.count())

    def test_cancelling_frees_the_room_again(self):
        saga, service, _, _ = new_saga()
        saga.book(MAYA, R7, nov(12, 14))
        self.assertTrue(service.cancel("R101"))
        self.assertIn(R7, service.find_free_rooms(nov(12, 14)))

    def test_one_confirmation_per_accepted_booking(self):
        saga, _, _, sender = new_saga()
        saga.book(MAYA, R7, nov(12, 14))
        saga.book(OMAR, R7, nov(13, 15))   # refused: the night is shared
        saga.book(NORA, R7, nov(14, 16))
        self.assertEqual(["R101", "R102"], sender.sent)

    # P12c: the confirmation is a row in the booking's own transaction now, so a note that cannot be
    # written fails the booking. P10's rule - "a failed message must not undo the booking" - was right
    # for a queue in memory and is wrong for a row in the same commit.
    def test_a_confirmation_that_cannot_be_written_fails_the_booking(self):
        saga, _, _, sender = new_saga(failing_sender=True)
        with self.assertRaises(RuntimeError):
            saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual([], sender.sent, "and nobody was told")

    def test_sms_confirmations_need_no_change_to_booking_service(self):
        sms = SmsNotificationSender()
        saga, _, _, _ = new_saga(sender=sms)
        saga.book(MAYA, R7, nov(12, 14))
        self.assertEqual(1, sms.sent)


if __name__ == "__main__":
    unittest.main()

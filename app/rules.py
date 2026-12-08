"""Shared booking availability, cancellation, and publication rules."""

from datetime import datetime


def _booking_is_open(exam, now=None):
    now = now or datetime.utcnow()
    return (exam.status == "Booking Open" and exam.course.status == "active"
            and (not exam.booking_start or now >= exam.booking_start)
            and (not exam.booking_end or now < exam.booking_end))


def _upcoming(booking, now):
    return (booking.status == "Booked" and booking.slot.status not in {"Cancelled", "Completed"}
            and booking.slot.examination.status != "Completed"
            and datetime.combine(booking.slot.date, booking.slot.start_time) > now)


def _can_cancel(booking, now=None):
    now = now or datetime.utcnow()
    deadline = booking.slot.examination.booking_end
    return _upcoming(booking, now) and (not deadline or now < deadline)


def _published(booking):
    return (booking.status == "Completed" and booking.marks_obtained is not None
            and booking.slot.examination.status == "Completed")


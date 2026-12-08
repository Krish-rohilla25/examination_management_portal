"""Booking mutations shared by the HTML pages and JSON API."""

from datetime import datetime
from functools import wraps
from math import isfinite

from flask_login import current_user
from sqlalchemy import case, text, update
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import Booking, Evaluation, ExamRubric, ExamSlot, User
from app.rules import _booking_is_open, _can_cancel
from app.tracking import ensure_booking_history, record_booking


class OperationError(Exception):
    def __init__(self, message, code=409):
        super().__init__(message)
        self.code = code


def write_operation(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            db.session.execute(text("BEGIN IMMEDIATE"))
            db.session.expire_all()
            result = function(*args, **kwargs)
            db.session.commit()
            return result
        except IntegrityError:
            db.session.rollback()
            raise OperationError("The change conflicts with an existing or linked record.")
        except Exception:
            db.session.rollback()
            raise
    return wrapped


def _require(role):
    if not current_user.is_authenticated or not current_user.is_active or current_user.role != role:
        raise OperationError("Access denied.", 403)
    if role == "examiner" and (not current_user.examiner_profile or current_user.examiner_profile.status != "approved"):
        raise OperationError("Examiner approval required.", 403)


def _get(model, record_id):
    record = db.session.get(model, record_id) if record_id is not None else None
    if record is None:
        raise OperationError("Record not found.", 404)
    return record


def _approved(examiner):
    return (examiner.role == "examiner" and examiner.is_active and examiner.examiner_profile
            and examiner.examiner_profile.status == "approved")


def _reserve(slot):
    result = db.session.execute(update(ExamSlot).where(
        ExamSlot.id == slot.id, ExamSlot.status == "Available", ExamSlot.available_seats > 0,
        ExamSlot.available_seats <= ExamSlot.max_capacity
    ).values(available_seats=ExamSlot.available_seats - 1,
             status=case((ExamSlot.available_seats == 1, "Full"), else_="Available")),
        execution_options={"synchronize_session": False})
    if result.rowcount != 1:
        raise OperationError("This slot is full or unavailable.")


def _release(slot):
    result = db.session.execute(update(ExamSlot).where(
        ExamSlot.id == slot.id, ExamSlot.available_seats < ExamSlot.max_capacity,
        ExamSlot.status.in_(["Available", "Full"])
    ).values(available_seats=ExamSlot.available_seats + 1, status="Available"),
        execution_options={"synchronize_session": False})
    if result.rowcount != 1:
        raise OperationError("The slot changed. Please contact Admin.")


@write_operation
def book_slot(slot_id):
    _require("student")
    slot = _get(ExamSlot, slot_id)
    exam = slot.examination
    now = datetime.utcnow()
    if (not _booking_is_open(exam, now) or slot.status != "Available" or slot.available_seats <= 0
            or datetime.combine(slot.date, slot.start_time) <= now or not _approved(slot.examiner)):
        raise OperationError("This slot is unavailable or student booking is closed.")
    duplicate = Booking.query.join(ExamSlot).filter(
        Booking.student_id == current_user.id, ExamSlot.examination_id == exam.id,
        Booking.status.in_(["Booked", "Completed"])).first()
    if duplicate:
        raise OperationError("You already have a booking for this examination.")
    _reserve(slot)
    booking = Booking.query.filter_by(student_id=current_user.id, slot_id=slot.id).first()
    rebooking = booking is not None
    if booking:
        ensure_booking_history(booking)
        booking.status, booking.booking_date = "Booked", now
        booking.marks_obtained, booking.remarks = None, None
    else:
        booking = Booking(student_id=current_user.id, slot_id=slot.id)
        db.session.add(booking)
    db.session.flush()
    record_booking(booking, "Rebooked" if rebooking else "Booked")
    return booking


@write_operation
def cancel_booking(booking_id):
    _require("student")
    booking = _get(Booking, booking_id)
    if booking.student_id != current_user.id:
        raise OperationError("Access denied.", 403)
    if not _can_cancel(booking):
        raise OperationError("Cancellation is allowed only for upcoming bookings before the booking deadline.")
    ensure_booking_history(booking)
    _release(booking.slot)
    booking.status = "Cancelled"
    record_booking(booking, "Cancelled")
    return booking


@write_operation
def reschedule_booking(booking_id, new_slot_id):
    _require("admin")
    booking = _get(Booking, booking_id)
    new_slot = _get(ExamSlot, new_slot_id)
    old_slot = booking.slot
    duplicate = Booking.query.filter_by(student_id=booking.student_id, slot_id=new_slot.id).first()
    if (booking.status != "Booked" or new_slot.id == old_slot.id
            or new_slot.examination_id != old_slot.examination_id or new_slot.status != "Available"
            or new_slot.available_seats <= 0 or duplicate or old_slot.examination.status == "Completed"
            or datetime.combine(new_slot.date, new_slot.start_time) <= datetime.utcnow()
            or not _approved(new_slot.examiner) or old_slot.status not in {"Available", "Full"}
            or not 0 <= old_slot.available_seats < old_slot.max_capacity):
        raise OperationError("Cannot reschedule this booking to the selected slot.")
    ensure_booking_history(booking)
    _reserve(new_slot)
    _release(old_slot)
    old_id = old_slot.id
    booking.slot_id = new_slot.id
    db.session.flush()
    db.session.expire(booking, ["slot"])
    record_booking(booking, "Rescheduled", f"Moved from slot #{old_id} to slot #{new_slot.id}.")
    return booking


@write_operation
def assign_examiner(slot_id, examiner_id):
    _require("admin")
    slot = _get(ExamSlot, slot_id)
    examiner = db.session.get(User, examiner_id) if examiner_id is not None else None
    if not examiner or not _approved(examiner):
        raise OperationError("Select an active, approved examiner.", 400)
    if slot.examiner_id == examiner.id:
        return slot
    previous = slot.examiner.username
    for booking in slot.bookings:
        ensure_booking_history(booking)
    slot.examiner_id = examiner.id
    db.session.flush()
    db.session.expire(slot, ["examiner"])
    for booking in slot.bookings:
        record_booking(booking, "Examiner Changed", f"Previously assigned to {previous}.")
    return slot


@write_operation
def evaluate_booking(booking_id, values):
    _require("examiner")
    booking = _get(Booking, booking_id)
    if booking.slot.examiner_id != current_user.id:
        raise OperationError("You can evaluate only bookings in your own slots.", 403)
    if booking.status != "Booked" or booking.slot.status == "Cancelled":
        raise OperationError("This booking is cancelled or has already been evaluated.")
    exam = booking.slot.examination
    if not isfinite(exam.max_marks) or exam.max_marks <= 0:
        raise OperationError("Ask Admin to configure a valid examination maximum.", 400)
    rubrics = ExamRubric.query.filter_by(examination_id=exam.id).all()
    scores = []
    if rubrics:
        if (any(not isfinite(r.max_marks) or r.max_marks <= 0 or not isfinite(r.weightage)
                or not 0 <= r.weightage <= 100 for r in rubrics)
                or abs(sum(r.weightage for r in rubrics) - 100) > 0.000001):
            raise OperationError("Ask Admin to configure valid rubrics totaling 100%.", 400)
        marks = 0
        for rubric in rubrics:
            try:
                score = float(values.get(f"rubric_{rubric.id}", ""))
            except (ValueError, TypeError):
                raise OperationError(f"Enter a numeric score for {rubric.criterion_name}.", 400)
            if not isfinite(score) or not 0 <= score <= rubric.max_marks:
                raise OperationError(f"Score for {rubric.criterion_name} must be between 0 and {rubric.max_marks}.", 400)
            marks += score / rubric.max_marks * rubric.weightage / 100 * exam.max_marks
            scores.append(dict(criterion=rubric.criterion_name, score=score, max_marks=rubric.max_marks, weightage=rubric.weightage))
    else:
        try:
            marks = float(values.get("marks_obtained", ""))
        except (ValueError, TypeError):
            raise OperationError("Enter valid numeric marks.", 400)
        if not isfinite(marks) or not 0 <= marks <= exam.max_marks:
            raise OperationError(f"Marks must be between 0 and {exam.max_marks}.", 400)
    remarks = values.get("remarks", "").strip()
    if len(remarks) > 10000:
        raise OperationError("Remarks must be at most 10000 characters.", 400)
    ensure_booking_history(booking)
    booking.status, booking.marks_obtained = "Completed", round(marks, 2)
    booking.remarks = remarks
    db.session.add(Evaluation(booking=booking, examiner_id=current_user.id,
                              examiner_name=current_user.username, evaluated_at=datetime.utcnow(),
                              marks=booking.marks_obtained, max_marks=exam.max_marks,
                              remarks=booking.remarks, rubric_scores=scores))
    record_booking(booking, "Evaluated")
    return booking

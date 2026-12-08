"""Record history in the same transaction as the change it describes."""

from flask_login import current_user

from app import db
from app.models import Booking, BookingHistory, ExaminationHistory, ExamSlot


STATUS_TRANSITIONS = {
    "Draft": {"Slot Creation", "Booking Open"},
    "Slot Creation": {"Draft", "Booking Open"},
    "Booking Open": {"Closed", "Completed"},
    "Closed": {"Booking Open", "Completed"},
    "Completed": set(),
}


def record_booking(booking, action, notes=None, imported=False):
    slot = booking.slot
    db.session.add(BookingHistory(
        booking=booking, examination_id=slot.examination_id, slot_id=slot.id,
        action=action, status=booking.status, actor_name="System" if imported else current_user.username,
        examination_name=slot.examination.name, course_code=slot.examination.course.course_code,
        slot_date=slot.date, start_time=slot.start_time, end_time=slot.end_time,
        examiner_name=slot.examiner.username, notes=notes))


def ensure_booking_history(booking):
    if not BookingHistory.query.filter_by(booking_id=booking.id).first():
        record_booking(booking, "Imported", "Existing state; earlier changes are unknown.", imported=True)


def record_examination(exam, action, notes=None, imported=False):
    db.session.add(ExaminationHistory(
        examination=exam, action=action, status=exam.status,
        actor_name="System" if imported else current_user.username,
        examination_name=exam.name, course_code=exam.course.course_code, notes=notes))


def change_examination_status(exam, new_status):
    if new_status == exam.status:
        return
    if new_status not in STATUS_TRANSITIONS.get(exam.status, set()):
        raise ValueError(f"Cannot change examination status from {exam.status} to {new_status}.")
    if new_status == "Completed":
        unfinished = Booking.query.join(ExamSlot).filter(
            ExamSlot.examination_id == exam.id,
            db.or_(Booking.status == "Booked", db.and_(Booking.status == "Completed", Booking.marks_obtained.is_(None)))
        ).first()
        if unfinished:
            raise ValueError("Evaluate or cancel every outstanding booking before completing the examination.")
    if not ExaminationHistory.query.filter_by(examination_id=exam.id).first():
        record_examination(exam, "Imported", "Existing state; earlier status changes are unknown.", imported=True)
    old_status = exam.status
    exam.status = new_status
    record_examination(exam, "Status Changed", f"{old_status} → {new_status}")
    if new_status == "Completed":
        for slot in exam.slots:
            if slot.status != "Cancelled":
                slot.status, slot.available_seats = "Completed", 0

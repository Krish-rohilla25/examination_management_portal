"""Student profile, examinations, slot booking, schedule, and results."""

from datetime import datetime
from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from app import db
from app.validation import valid_email
from app.models import Booking, BookingHistory, Course, Examination, ExaminationHistory, ExaminerProfile, ExamSlot, User
from app.rules import _booking_is_open, _upcoming, _can_cancel, _published
from app.operations import OperationError, book_slot, cancel_booking

student_bp = Blueprint("student", __name__, url_prefix="/student")


def student_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != "student":
            flash("Student access required.", "danger")
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated



def _my_bookings():
    return (Booking.query.join(ExamSlot).filter(Booking.student_id == current_user.id)
            .order_by(ExamSlot.date.desc(), ExamSlot.start_time.desc()).all())


def _existing_booking(exam_id):
    return (Booking.query.join(ExamSlot).filter(
        Booking.student_id == current_user.id, ExamSlot.examination_id == exam_id,
        Booking.status.in_(["Booked", "Completed"])).first())


def _visible_examination(exam_id):
    return (Examination.query.join(Course).filter(
        Examination.id == exam_id, Examination.status != "Draft", Course.status == "active")
        .first_or_404())


@student_bp.context_processor
def student_template_helpers():
    return dict(can_cancel_booking=_can_cancel, result_published=_published)


@student_bp.route("/dashboard")
@login_required
@student_required
def dashboard():
    now = datetime.utcnow()
    bookings = _my_bookings()
    upcoming = sorted((b for b in bookings if _upcoming(b, now)),
                      key=lambda b: (b.slot.date, b.slot.start_time))
    available = Examination.query.join(Course).filter(
        Examination.status == "Booking Open", Course.status == "active").all()
    stats = dict(available_exams=sum(_booking_is_open(e, now) for e in available),
                 bookings=len(bookings), upcoming=len(upcoming),
                 results=sum(_published(b) for b in bookings))
    return render_template("student/dashboard.html", stats=stats, bookings=upcoming[:5])


@student_bp.route("/profile", methods=["GET", "POST"])
@login_required
@student_required
def profile():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        duplicate = User.query.filter(User.id != current_user.id,
                                      db.or_(User.username == username, User.email == email)).first()
        if not username or len(username) > 80 or not valid_email(email) or duplicate:
            flash("Provide a unique username and valid email within the field limits.", "danger")
            return render_template("student/profile.html"), 400
        current_user.username, current_user.email = username, email
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("Username or email already registered.", "danger")
            return render_template("student/profile.html"), 400
        flash("Profile updated.", "success")
        return redirect(url_for("student.profile"))
    return render_template("student/profile.html")


@student_bp.route("/examinations")
@login_required
@student_required
def examinations():
    query = request.args.get("q", "").strip()
    course_id = request.args.get("course_id", type=int)
    exam_type = request.args.get("exam_type", "")
    status = request.args.get("status", "")
    exams = Examination.query.join(Course).filter(Examination.status != "Draft", Course.status == "active")
    if query:
        like = f"%{query}%"
        exams = exams.filter(db.or_(Examination.name.ilike(like), Course.name.ilike(like), Course.course_code.ilike(like)))
    if course_id is not None:
        exams = exams.filter(Examination.course_id == course_id)
    if exam_type:
        exams = exams.filter(Examination.exam_type == exam_type)
    if status:
        exams = exams.filter(Examination.status == status)
    return render_template("student/examinations.html", examinations=exams.order_by(Examination.created_at.desc()).all(),
                           courses=Course.query.filter_by(status="active").order_by(Course.name).all(),
                           booking_is_open=_booking_is_open)


@student_bp.route("/examinations/<int:exam_id>/slots")
@login_required
@student_required
def slots(exam_id):
    exam = _visible_examination(exam_id)
    now = datetime.utcnow()
    available = (ExamSlot.query.join(User, ExamSlot.examiner_id == User.id).join(ExaminerProfile)
                 .filter(ExamSlot.examination_id == exam.id, ExamSlot.status == "Available",
                         ExamSlot.available_seats > 0, User.role == "examiner", User.is_active.is_(True),
                         ExaminerProfile.status == "approved")
                 .order_by(ExamSlot.date, ExamSlot.start_time).all())
    available = [slot for slot in available if datetime.combine(slot.date, slot.start_time) > now]
    return render_template("student/slots.html", exam=exam, slots=available,
                           booking_open=_booking_is_open(exam, now), existing=_existing_booking(exam.id))


@student_bp.route("/slots/<int:slot_id>/book", methods=["POST"])
@login_required
@student_required
def book(slot_id):
    try:
        book_slot(slot_id)
    except OperationError as error:
        if error.code in {403, 404}:
            abort(error.code)
        flash(str(error), "warning")
        return redirect(url_for("student.examinations"))
    flash("Examination slot booked.", "success")
    return redirect(url_for("student.bookings"))


@student_bp.route("/bookings")
@login_required
@student_required
def bookings():
    return render_template("student/bookings.html", bookings=_my_bookings())


@student_bp.route("/bookings/<int:booking_id>")
@login_required
@student_required
def booking_detail(booking_id):
    booking = Booking.query.get_or_404(booking_id)
    if booking.student_id != current_user.id:
        abort(403)
    return render_template("student/bookings.html", bookings=[booking],
                           history_entries=booking.history_entries, evaluation=booking.evaluation,
                           show_evaluation=_published(booking))


@student_bp.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
@login_required
@student_required
def cancel(booking_id):
    try:
        cancel_booking(booking_id)
    except OperationError as error:
        if error.code in {403, 404}:
            abort(error.code)
        flash(str(error), "warning")
        return redirect(url_for("student.bookings"))
    flash("Booking cancelled and the seat released.", "success")
    return redirect(url_for("student.bookings"))


@student_bp.route("/schedule")
@login_required
@student_required
def schedule():
    now = datetime.utcnow()
    upcoming = sorted((b for b in _my_bookings() if _upcoming(b, now)),
                      key=lambda b: (b.slot.date, b.slot.start_time))
    return render_template("student/schedule.html", bookings=upcoming)


@student_bp.route("/history")
@login_required
@student_required
def history():
    now = datetime.utcnow()
    events = (BookingHistory.query.join(Booking).filter(Booking.student_id == current_user.id)
              .order_by(BookingHistory.id.desc()).all())
    exam_ids = db.select(ExamSlot.examination_id).join(Booking).where(Booking.student_id == current_user.id)
    examinations = ExaminationHistory.query.filter(ExaminationHistory.examination_id.in_(exam_ids)).order_by(ExaminationHistory.id.desc()).all()
    return render_template("student/history.html", bookings=[b for b in _my_bookings() if not _upcoming(b, now)],
                           history_entries=events, examination_entries=examinations)


@student_bp.route("/results")
@login_required
@student_required
def results():
    return render_template("student/results.html", bookings=[b for b in _my_bookings() if _published(b)])

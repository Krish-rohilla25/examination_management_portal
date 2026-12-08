"""
app/examiner.py - Examiner blueprint.

Functionalities:
    - Examiner dashboard with summary stats (assigned exams, slots, booked students, pending evaluations)
    - View assigned / available examinations
    - Create examination slots during slot creation period
    - Update / remove slots before booking starts
    - View students booked for their slots
    - Evaluate students using examination rubrics and submit marks and remarks
"""

from functools import wraps
from datetime import datetime

from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import login_required, current_user, logout_user
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import db
from app.validation import valid_email
from app.models import User, Examination, ExamRubric, ExamSlot, Booking, BookingHistory
from app.operations import OperationError, evaluate_booking

examiner_bp = Blueprint("examiner", __name__, url_prefix="/examiner")


# ---------------------------------------------------------------------------
# Access Control Decorator
# ---------------------------------------------------------------------------

def examiner_required(f):
    """Restrict route to approved examiner users only."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != "examiner":
            flash("Examiner access required.", "danger")
            return redirect(url_for("auth.login"))
        profile = getattr(current_user, "examiner_profile", None)
        if not current_user.is_active or not profile or profile.status != "approved":
            logout_user()
            flash("Your account is pending admin approval.", "warning")
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def _can_create_slot(exam):
    """Check if slot creation is open for the given examination."""
    if exam.status != "Slot Creation" or exam.course.status != "active":
        return False
    now = datetime.utcnow()
    return ((not exam.slot_creation_start or now >= exam.slot_creation_start)
            and (not exam.slot_creation_end or now < exam.slot_creation_end)
            and (not exam.booking_start or now < exam.booking_start))


def _can_modify_slot(slot):
    """Check if slot can be edited or deleted (before booking starts & no bookings made)."""
    if slot.status in {"Cancelled", "Completed"} or datetime.combine(slot.date, slot.start_time) <= datetime.utcnow():
        return False, "Cannot modify/remove a past, cancelled, or completed slot."
    if len(slot.bookings) > 0:
        return False, "Cannot modify/remove slot because students have already booked."
    if BookingHistory.query.filter_by(slot_id=slot.id).first():
        return False, "Cannot modify/remove a slot retained in booking history."
    
    exam = slot.examination
    if exam.status in ["Booking Open", "Closed", "Completed"]:
        return False, "Cannot modify/remove slot once booking has started or exam is closed."
    
    if exam.booking_start and datetime.utcnow() >= exam.booking_start:
        return False, "Cannot modify/remove slot after booking period has started."

    return True, ""


def _slot_values(exam, slot=None, form=None):
    form = request.form if form is None else form
    try:
        slot_date = datetime.strptime(form.get("date", ""), "%Y-%m-%d").date()
        start = datetime.strptime(form.get("start_time", ""), "%H:%M").time()
        end = datetime.strptime(form.get("end_time", ""), "%H:%M").time()
        capacity = int(form.get("max_capacity", ""))
    except ValueError:
        raise ValueError("Provide a valid date, times, and whole-number capacity.")
    start_at, end_at = datetime.combine(slot_date, start), datetime.combine(slot_date, end)
    if start_at <= datetime.utcnow() or end_at <= start_at:
        raise ValueError("Choose a future slot with the start before the end.")
    if (end_at - start_at).total_seconds() < exam.duration_minutes * 60:
        raise ValueError("The slot must be at least as long as the examination duration.")
    if capacity < 1 or capacity > 2147483647:
        raise ValueError("Capacity must be a positive whole number within the supported range.")
    if exam.booking_end and start_at <= exam.booking_end:
        raise ValueError("The slot must start after student booking closes.")
    overlap = ExamSlot.query.filter(
        ExamSlot.examiner_id == current_user.id, ExamSlot.date == slot_date,
        ExamSlot.status != "Cancelled", ExamSlot.start_time < end, ExamSlot.end_time > start)
    if slot:
        overlap = overlap.filter(ExamSlot.id != slot.id)
    if overlap.first():
        raise ValueError("This slot overlaps another examination slot assigned to you.")
    return dict(date=slot_date, start_time=start, end_time=end,
                max_capacity=capacity, available_seats=capacity)


@examiner_bp.route("/profile", methods=["GET", "POST"])
@login_required
@examiner_required
def profile():
    profile = current_user.examiner_profile
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        department = request.form.get("department", "").strip()
        contact = request.form.get("contact", "").strip()
        duplicate = User.query.filter(User.email == email, User.id != current_user.id).first()
        if (not full_name or len(full_name) > 150 or not valid_email(email)
                or len(department) > 100 or len(contact) > 50 or duplicate):
            flash("Provide a full name, unique valid email, and profile details within the field limits.", "danger")
            return render_template("examiner/profile.html", profile=profile), 400
        current_user.email = email
        profile.full_name, profile.department, profile.contact = full_name, department, contact
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("Email already registered.", "danger")
            return render_template("examiner/profile.html", profile=profile), 400
        flash("Profile updated.", "success")
        return redirect(url_for("examiner.profile"))
    return render_template("examiner/profile.html", profile=profile)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@examiner_bp.route("/dashboard")
@login_required
@examiner_required
def dashboard():
    # Slots created by this examiner
    my_slots = ExamSlot.query.filter_by(examiner_id=current_user.id).all()
    slot_ids = [s.id for s in my_slots]

    # Bookings under this examiner's slots
    my_bookings = Booking.query.filter(Booking.slot_id.in_(slot_ids)).all() if slot_ids else []
    
    assigned_exam_ids = {s.examination_id for s in my_slots}
    total_slots = len(my_slots)
    total_booked_students = len([b for b in my_bookings if b.status != "Cancelled"])
    pending_evaluations = len([b for b in my_bookings if b.status == "Booked" and b.marks_obtained is None])

    stats = {
        "assigned_exams": len(assigned_exam_ids),
        "created_slots": total_slots,
        "students_booked": total_booked_students,
        "pending_evaluations": pending_evaluations,
    }

    # Recent slots and pending evaluation bookings for quick display
    recent_slots = (
        ExamSlot.query
        .filter_by(examiner_id=current_user.id)
        .order_by(ExamSlot.date.desc())
        .limit(5)
        .all()
    )

    pending_bookings = (
        Booking.query
        .filter(Booking.slot_id.in_(slot_ids), Booking.status == "Booked", Booking.marks_obtained.is_(None))
        .order_by(Booking.booking_date.asc())
        .limit(5)
        .all()
    ) if slot_ids else []

    return render_template(
        "examiner/dashboard.html",
        stats=stats,
        recent_slots=recent_slots,
        pending_bookings=pending_bookings
    )


# ---------------------------------------------------------------------------
# Assigned / Available Examinations
# ---------------------------------------------------------------------------

@examiner_bp.route("/examinations")
@login_required
@examiner_required
def examinations():
    all_exams = Examination.query.order_by(Examination.created_at.desc()).all()
    
    exam_data = []
    for exam in all_exams:
        my_slots_count = ExamSlot.query.filter_by(examination_id=exam.id, examiner_id=current_user.id).count()
        can_create = _can_create_slot(exam)
        if not my_slots_count and not can_create:
            continue
        exam_data.append({
            "exam": exam,
            "my_slots_count": my_slots_count,
            "can_create_slot": can_create
        })

    return render_template("examiner/examinations.html", exam_data=exam_data)


# ---------------------------------------------------------------------------
# Examination Slots Management
# ---------------------------------------------------------------------------

@examiner_bp.route("/slots")
@login_required
@examiner_required
def slots():
    my_slots = (
        ExamSlot.query
        .filter_by(examiner_id=current_user.id)
        .order_by(ExamSlot.date.desc(), ExamSlot.start_time.asc())
        .all()
    )
    return render_template("examiner/slots.html", slots=my_slots, can_modify=_can_modify_slot)


@examiner_bp.route("/slots/new", methods=["GET", "POST"])
@login_required
@examiner_required
def slot_new():
    if request.method == "POST":
        db.session.execute(text("BEGIN IMMEDIATE"))
    exam_id = request.args.get("exam_id", type=int)
    
    # Available exams where slot creation is currently open
    available_exams = [e for e in Examination.query.all() if _can_create_slot(e)]
    
    if request.method == "POST":
        selected_exam_id = request.form.get("examination_id", type=int)
        if selected_exam_id is None or not 0 < selected_exam_id <= 2147483647:
            abort(400, description="Select a valid examination.")
        exam = Examination.query.get_or_404(selected_exam_id)
        
        # Verify slot creation period
        if not _can_create_slot(exam):
            flash("Slot creation is not currently open for this examination.", "danger")
            return redirect(url_for("examiner.slot_new"))
        
        try:
            values = _slot_values(exam)
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("examiner/slot_form.html", slot=None, exams=available_exams, selected_exam_id=selected_exam_id), 400

        slot = ExamSlot(
            examination_id=exam.id,
            examiner_id=current_user.id,
            **values,
            status="Available"
        )
        db.session.add(slot)
        db.session.commit()
        flash("Examination slot created successfully.", "success")
        return redirect(url_for("examiner.slots"))

    return render_template("examiner/slot_form.html", slot=None, exams=available_exams, selected_exam_id=exam_id)


@examiner_bp.route("/slots/<int:slot_id>/edit", methods=["GET", "POST"])
@login_required
@examiner_required
def slot_edit(slot_id):
    if request.method == "POST":
        db.session.execute(text("BEGIN IMMEDIATE"))
    slot = ExamSlot.query.get_or_404(slot_id)

    # Ensure this slot belongs to the current examiner
    if slot.examiner_id != current_user.id:
        abort(403)

    # Check whether slot can be modified
    can_mod, reason = _can_modify_slot(slot)
    if not can_mod:
        flash(reason, "danger")
        return redirect(url_for("examiner.slots"))

    if request.method == "POST":
        try:
            values = _slot_values(slot.examination, slot)
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("examiner/slot_form.html", slot=slot, exams=[slot.examination], selected_exam_id=slot.examination_id), 400
        for field, value in values.items():
            setattr(slot, field, value)
        db.session.commit()
        flash("Slot updated successfully.", "success")
        return redirect(url_for("examiner.slots"))

    return render_template("examiner/slot_form.html", slot=slot, exams=[slot.examination], selected_exam_id=slot.examination_id)


@examiner_bp.route("/slots/<int:slot_id>/delete", methods=["POST"])
@login_required
@examiner_required
def slot_delete(slot_id):
    db.session.execute(text("BEGIN IMMEDIATE"))
    slot = ExamSlot.query.get_or_404(slot_id)

    if slot.examiner_id != current_user.id:
        abort(403)

    can_mod, reason = _can_modify_slot(slot)
    if not can_mod:
        flash(reason, "danger")
        return redirect(url_for("examiner.slots"))

    db.session.delete(slot)
    db.session.commit()
    flash("Slot removed successfully.", "info")
    return redirect(url_for("examiner.slots"))


# ---------------------------------------------------------------------------
# View Booked Students
# ---------------------------------------------------------------------------

@examiner_bp.route("/slots/<int:slot_id>/students")
@login_required
@examiner_required
def slot_students(slot_id):
    slot = ExamSlot.query.get_or_404(slot_id)

    # Security check: only the assigned examiner can view their slot's students
    if slot.examiner_id != current_user.id:
        abort(403)

    bookings = Booking.query.filter_by(slot_id=slot.id).order_by(Booking.booking_date.asc()).all()
    return render_template("examiner/slot_students.html", slot=slot, bookings=bookings)


@examiner_bp.route("/bookings")
@login_required
@examiner_required
def all_bookings():
    my_slots = ExamSlot.query.filter_by(examiner_id=current_user.id).all()
    slot_ids = [s.id for s in my_slots]

    bookings = (
        Booking.query
        .filter(Booking.slot_id.in_(slot_ids))
        .order_by(Booking.booking_date.desc())
        .all()
    ) if slot_ids else []

    return render_template("examiner/bookings.html", bookings=bookings)


# ---------------------------------------------------------------------------
# Evaluate Student
# ---------------------------------------------------------------------------

@examiner_bp.route("/bookings/<int:booking_id>/evaluate", methods=["GET", "POST"])
@login_required
@examiner_required
def evaluate(booking_id):
    booking = Booking.query.get_or_404(booking_id)

    # CRITICAL SECURITY CHECK: Ensure examiner can evaluate ONLY students booked into their own slots
    if booking.slot.examiner_id != current_user.id:
        abort(403)

    exam = booking.slot.examination
    rubrics = ExamRubric.query.filter_by(examination_id=exam.id).all()

    if booking.status == "Cancelled" or booking.slot.status == "Cancelled":
        flash("Cancelled bookings or slots cannot be evaluated.", "warning")
        return redirect(url_for("examiner.slot_students", slot_id=booking.slot_id))

    if request.method == "POST":
        try:
            evaluate_booking(booking_id, request.form)
        except OperationError as error:
            if error.code in {403, 404}:
                abort(error.code)
            flash(str(error), "danger")
            if error.code == 409:
                return redirect(url_for("examiner.evaluate", booking_id=booking_id))
            return render_template("examiner/evaluate.html", booking=booking, exam=exam, rubrics=rubrics), error.code
        flash("Evaluation submitted.", "success")
        return redirect(url_for("examiner.slot_students", slot_id=booking.slot_id))

    return render_template("examiner/evaluate.html", booking=booking, exam=exam, rubrics=rubrics)

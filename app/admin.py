"""
app/admin.py - Admin blueprint.

All admin-only routes for managing courses, examinations, rubrics,
examiners, slots, bookings and search.
"""

from functools import wraps
from datetime import datetime
from math import isfinite

from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import login_required, current_user
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from app import db
from app.validation import valid_email
from app.models import User, ExaminerProfile, Course, Examination, ExamRubric, ExamSlot, Booking, BookingHistory, ExaminationHistory
from app.tracking import change_examination_status, record_examination
from app.operations import OperationError, reschedule_booking, assign_examiner

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


# ---------------------------------------------------------------------------
# Access control decorator
# ---------------------------------------------------------------------------

def admin_required(f):
    """Restrict route to admin users only."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != "admin":
            flash("Admin access required.", "danger")
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@admin_bp.route("/dashboard")
@login_required
@admin_required
def dashboard():
    stats = {
        "courses":      Course.query.count(),
        "examinations": Examination.query.count(),
        "examiners":    User.query.filter_by(role="examiner").count(),
        "students":     User.query.filter_by(role="student").count(),
        "slots":        ExamSlot.query.count(),
        "bookings":     Booking.query.count(),
        "pending_examiners": ExaminerProfile.query.filter_by(status="pending").count(),
    }
    return render_template("admin/dashboard.html", stats=stats)


# ---------------------------------------------------------------------------
# Courses
# ---------------------------------------------------------------------------

@admin_bp.route("/courses")
@login_required
@admin_required
def courses():
    all_courses = Course.query.order_by(Course.created_at.desc()).all()
    return render_template("admin/courses.html", courses=all_courses)


@admin_bp.route("/courses/new", methods=["GET", "POST"])
@login_required
@admin_required
def course_new():
    if request.method == "POST":
        code = request.form.get("course_code", "").strip().upper()
        name = request.form.get("name", "").strip()
        desc = request.form.get("description", "").strip()

        if not code or len(code) > 20 or not name or len(name) > 150 or len(desc) > 10000:
            flash("Provide a course code (1–20 characters), name (1–150), and description of at most 10000 characters.", "danger")
            return render_template("admin/course_form.html", course=None), 400

        if Course.query.filter_by(course_code=code).first():
            flash("Course code already exists.", "danger")
            return render_template("admin/course_form.html", course=None)

        c = Course(course_code=code, name=name, description=desc)
        db.session.add(c)
        if not _commit():
            return render_template("admin/course_form.html", course=None), 400
        flash(f"Course '{name}' created.", "success")
        return redirect(url_for("admin.courses"))

    return render_template("admin/course_form.html", course=None)


@admin_bp.route("/courses/<int:course_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def course_edit(course_id):
    course = Course.query.get_or_404(course_id)

    if request.method == "POST":
        code = request.form.get("course_code", "").strip().upper()
        name = request.form.get("name", "").strip()
        status = request.form.get("status", "active")
        duplicate = Course.query.filter(Course.course_code == code, Course.id != course.id).first()
        if (not code or len(code) > 20 or not name or len(name) > 150
                or len(request.form.get("description", "").strip()) > 10000
                or status not in {"active", "inactive"} or duplicate):
            flash("Provide a unique course code, name, and valid status.", "danger")
            return render_template("admin/course_form.html", course=course), 400
        course.course_code  = code
        course.name         = name
        course.description  = request.form.get("description", "").strip()
        course.status       = status
        if not _commit():
            return render_template("admin/course_form.html", course=course), 400
        flash("Course updated.", "success")
        return redirect(url_for("admin.courses"))

    return render_template("admin/course_form.html", course=course)


@admin_bp.route("/courses/<int:course_id>/delete", methods=["POST"])
@login_required
@admin_required
def course_delete(course_id):
    course = Course.query.get_or_404(course_id)
    if course.examinations:
        flash("Cannot delete a course with examinations. Deactivate it instead.", "warning")
        return redirect(url_for("admin.courses"))
    db.session.delete(course)
    db.session.commit()
    flash("Course deleted.", "info")
    return redirect(url_for("admin.courses"))


# ---------------------------------------------------------------------------
# Examinations
# ---------------------------------------------------------------------------

@admin_bp.route("/examinations")
@login_required
@admin_required
def examinations():
    all_exams = Examination.query.order_by(Examination.created_at.desc()).all()
    return render_template("admin/examinations.html", examinations=all_exams)


@admin_bp.route("/examinations/new", methods=["GET", "POST"])
@login_required
@admin_required
def examination_new():
    courses = Course.query.filter_by(status="active").all()

    if request.method == "POST":
        try:
            values = _examination_values()
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("admin/examination_form.html", exam=None, courses=courses), 400
        exam = Examination(**values)
        db.session.add(exam)
        db.session.flush()
        record_examination(exam, "Created")
        db.session.commit()
        flash(f"Examination '{exam.name}' created.", "success")
        return redirect(url_for("admin.examinations"))

    return render_template("admin/examination_form.html", exam=None, courses=courses)


@admin_bp.route("/examinations/<int:exam_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def examination_edit(exam_id):
    if request.method == "POST":
        db.session.execute(text("BEGIN IMMEDIATE"))
    exam    = Examination.query.get_or_404(exam_id)
    courses = Course.query.filter(db.or_(Course.status == "active", Course.id == exam.course_id)).all()

    if request.method == "POST":
        try:
            values = _examination_values(exam)
            if exam.status == "Completed" and any(getattr(exam, field) != value for field, value in values.items()):
                raise ValueError("Completed examinations are read-only.")
            change_examination_status(exam, values.pop("status"))
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("admin/examination_form.html", exam=exam, courses=courses), 400
        for field, value in values.items():
            setattr(exam, field, value)
        db.session.flush()
        db.session.expire(exam, ["course"])
        record_examination(exam, "Updated")
        db.session.commit()
        flash("Examination updated.", "success")
        return redirect(url_for("admin.examinations"))

    return render_template("admin/examination_form.html", exam=exam, courses=courses)


@admin_bp.route("/examinations/<int:exam_id>/delete", methods=["POST"])
@login_required
@admin_required
def examination_delete(exam_id):
    exam = Examination.query.get_or_404(exam_id)
    if exam.slots or exam.rubrics or exam.status == "Completed":
        flash("Cannot delete an examination with slots or rubrics. Historical records are retained.", "warning")
        return redirect(url_for("admin.examinations"))
    db.session.delete(exam)
    db.session.commit()
    flash("Examination deleted.", "info")
    return redirect(url_for("admin.examinations"))


# Change exam status (open/close slot creation or booking)
@admin_bp.route("/examinations/<int:exam_id>/status", methods=["POST"])
@login_required
@admin_required
def examination_status(exam_id):
    db.session.execute(text("BEGIN IMMEDIATE"))
    exam   = Examination.query.get_or_404(exam_id)
    action = request.form.get("action")

    transitions = {
        "open_slot_creation":  "Slot Creation",
        "close_slot_creation": "Draft",
        "open_booking":        "Booking Open",
        "close_booking":       "Closed",
        "mark_completed":      "Completed",
    }

    new_status = transitions.get(action)
    if new_status:
        try:
            change_examination_status(exam, new_status)
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("admin.examinations"))
        db.session.commit()
        flash(f"Examination status changed to '{new_status}'.", "success")
    else:
        flash("Unknown action.", "danger")

    return redirect(url_for("admin.examinations"))


# ---------------------------------------------------------------------------
# Exam Rubrics
# ---------------------------------------------------------------------------

@admin_bp.route("/examinations/<int:exam_id>/rubrics")
@login_required
@admin_required
def rubrics(exam_id):
    exam         = Examination.query.get_or_404(exam_id)
    exam_rubrics = ExamRubric.query.filter_by(examination_id=exam_id).all()
    return render_template("admin/rubrics.html", exam=exam, rubrics=exam_rubrics)


@admin_bp.route("/examinations/<int:exam_id>/rubrics/new", methods=["GET", "POST"])
@login_required
@admin_required
def rubric_new(exam_id):
    exam = Examination.query.get_or_404(exam_id)

    if request.method == "POST":
        try:
            values = _rubric_values()
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("admin/rubric_form.html", exam=exam, rubric=None), 400
        rubric = ExamRubric(
            examination_id = exam_id,
            **values,
        )
        db.session.add(rubric)
        db.session.commit()
        flash("Rubric criterion added.", "success")
        return redirect(url_for("admin.rubrics", exam_id=exam_id))

    return render_template("admin/rubric_form.html", exam=exam, rubric=None)


@admin_bp.route("/rubrics/<int:rubric_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def rubric_edit(rubric_id):
    rubric = ExamRubric.query.get_or_404(rubric_id)
    exam   = rubric.examination

    if request.method == "POST":
        try:
            values = _rubric_values()
        except ValueError as error:
            flash(str(error), "danger")
            return render_template("admin/rubric_form.html", exam=exam, rubric=rubric), 400
        for field, value in values.items():
            setattr(rubric, field, value)
        db.session.commit()
        flash("Rubric updated.", "success")
        return redirect(url_for("admin.rubrics", exam_id=exam.id))

    return render_template("admin/rubric_form.html", exam=exam, rubric=rubric)


@admin_bp.route("/rubrics/<int:rubric_id>/delete", methods=["POST"])
@login_required
@admin_required
def rubric_delete(rubric_id):
    rubric = ExamRubric.query.get_or_404(rubric_id)
    exam_id = rubric.examination_id
    db.session.delete(rubric)
    db.session.commit()
    flash("Rubric deleted.", "info")
    return redirect(url_for("admin.rubrics", exam_id=exam_id))


# ---------------------------------------------------------------------------
# Examiners
# ---------------------------------------------------------------------------

@admin_bp.route("/examiners/new", methods=["GET", "POST"])
@login_required
@admin_required
def examiner_new():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        full_name = request.form.get("full_name", "").strip()
        password = request.form.get("password", "")
        if (not username or len(username) > 80 or not full_name or len(full_name) > 150
                or not valid_email(email) or not 6 <= len(password) <= 128
                or len(request.form.get("department", "").strip()) > 100
                or len(request.form.get("contact", "").strip()) > 50):
            flash("Provide valid account details within the field limits and a password of 6–128 characters.", "danger")
            return render_template("admin/examiner_form.html"), 400
        if User.query.filter(db.or_(User.username == username, User.email == email)).first():
            flash("Username or email already registered.", "danger")
            return render_template("admin/examiner_form.html"), 400
        user = User(username=username, email=email, role="examiner", is_active=True,
                    password_hash=generate_password_hash(password, method="pbkdf2:sha256"))
        profile = ExaminerProfile(user=user, full_name=full_name, status="approved",
                                  department=request.form.get("department", "").strip(),
                                  contact=request.form.get("contact", "").strip())
        db.session.add(profile)
        if not _commit():
            return render_template("admin/examiner_form.html"), 400
        flash("Examiner created and approved.", "success")
        return redirect(url_for("admin.examiners"))
    return render_template("admin/examiner_form.html")


@admin_bp.route("/examiners")
@login_required
@admin_required
def examiners():
    all_examiners = (
        ExaminerProfile.query
        .join(User, ExaminerProfile.user_id == User.id)
        .order_by(ExaminerProfile.created_at.desc())
        .all()
    )
    return render_template("admin/examiners.html", examiners=all_examiners)


@admin_bp.route("/examiners/<int:profile_id>/approve", methods=["POST"])
@login_required
@admin_required
def examiner_approve(profile_id):
    profile = ExaminerProfile.query.get_or_404(profile_id)
    profile.status           = "approved"
    profile.user.is_active   = True
    db.session.commit()
    flash(f"Examiner '{profile.full_name}' approved.", "success")
    return redirect(url_for("admin.examiners"))


@admin_bp.route("/examiners/<int:profile_id>/deactivate", methods=["POST"])
@login_required
@admin_required
def examiner_deactivate(profile_id):
    profile = ExaminerProfile.query.get_or_404(profile_id)
    profile.status           = "deactivated"
    profile.user.is_active   = False
    db.session.commit()
    flash(f"Examiner '{profile.full_name}' deactivated.", "info")
    return redirect(url_for("admin.examiners"))


# ---------------------------------------------------------------------------
# Students
# ---------------------------------------------------------------------------

@admin_bp.route("/students")
@login_required
@admin_required
def students():
    all_students = User.query.filter_by(role="student").order_by(User.created_at.desc()).all()
    return render_template("admin/students.html", students=all_students)


# ---------------------------------------------------------------------------
# Slots (view all)
# ---------------------------------------------------------------------------

@admin_bp.route("/slots")
@login_required
@admin_required
def slots():
    all_slots = (
        ExamSlot.query
        .join(Examination, ExamSlot.examination_id == Examination.id)
        .order_by(ExamSlot.date.desc())
        .all()
    )
    return render_template("admin/slots.html", slots=all_slots)


# ---------------------------------------------------------------------------
# Bookings (view all, reschedule, change examiner)
# ---------------------------------------------------------------------------

@admin_bp.route("/bookings")
@login_required
@admin_required
def bookings():
    all_bookings = Booking.query.order_by(Booking.booking_date.desc()).all()
    return render_template("admin/bookings.html", bookings=all_bookings)


@admin_bp.route("/bookings/<int:booking_id>/reschedule", methods=["GET", "POST"])
@login_required
@admin_required
def booking_reschedule(booking_id):
    booking = Booking.query.get_or_404(booking_id)
    exam    = booking.slot.examination

    # Available slots for the same examination (excluding current slot, with seats)
    available_slots = (
        ExamSlot.query
        .filter(
            ExamSlot.examination_id == exam.id,
            ExamSlot.id != booking.slot_id,
            ExamSlot.status == "Available",
            ExamSlot.available_seats > 0,
        )
        .all()
    )

    if request.method == "POST":
        try:
            reschedule_booking(booking_id, request.form.get("new_slot_id", type=int))
        except OperationError as error:
            if error.code in {403, 404}:
                abort(error.code)
            flash(str(error), "danger")
            return redirect(url_for("admin.booking_reschedule", booking_id=booking_id))
        flash("Booking rescheduled successfully.", "success")
        return redirect(url_for("admin.bookings"))

    return render_template("admin/booking_reschedule.html",
                           booking=booking, available_slots=available_slots)


@admin_bp.route("/slots/<int:slot_id>/change-examiner", methods=["GET", "POST"])
@login_required
@admin_required
def slot_change_examiner(slot_id):
    slot = ExamSlot.query.get_or_404(slot_id)

    # Approved examiners only
    approved_examiners = (
        ExaminerProfile.query.join(User).filter(
            ExaminerProfile.status == "approved", User.role == "examiner", User.is_active.is_(True)
        ).all()
    )

    if request.method == "POST":
        try:
            assign_examiner(slot_id, request.form.get("examiner_id", type=int))
        except OperationError as error:
            flash(str(error), "danger")
            return render_template("admin/slot_change_examiner.html", slot=slot, examiners=approved_examiners), error.code
        flash("Examiner changed successfully.", "success")
        return redirect(url_for("admin.slots"))

    return render_template("admin/slot_change_examiner.html",
                           slot=slot, examiners=approved_examiners)


@admin_bp.route("/history")
@login_required
@admin_required
def history():
    booking_events = BookingHistory.query.join(Booking)
    examination_events = ExaminationHistory.query
    student_id = request.args.get("student_id", type=int)
    exam_id = request.args.get("exam_id", type=int)
    if student_id is not None:
        booking_events = booking_events.filter(Booking.student_id == student_id)
        exam_ids = db.select(ExamSlot.examination_id).join(Booking).where(Booking.student_id == student_id)
        examination_events = examination_events.filter(ExaminationHistory.examination_id.in_(exam_ids))
    if exam_id is not None:
        booking_events = booking_events.filter(BookingHistory.examination_id == exam_id)
        examination_events = examination_events.filter_by(examination_id=exam_id)
    return render_template("admin/history.html", history_entries=booking_events.order_by(BookingHistory.id.desc()).all(),
                           examination_entries=examination_events.order_by(ExaminationHistory.id.desc()).all())


@admin_bp.route("/bookings/<int:booking_id>")
@login_required
@admin_required
def booking_detail(booking_id):
    booking = Booking.query.get_or_404(booking_id)
    return render_template("admin/booking_detail.html", booking=booking,
                           history_entries=booking.history_entries, evaluation=booking.evaluation)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

@admin_bp.route("/search")
@login_required
@admin_required
def search():
    query = request.args.get("q", "").strip()
    results = {"students": [], "examiners": [], "examinations": [], "bookings": []}

    if query:
        like = f"%{query}%"
        numeric_id = int(query) if query.isascii() and query.isdigit() and len(query) <= 18 else -1

        results["students"] = (
            User.query
            .filter(User.role == "student")
            .filter(db.or_(User.username.ilike(like), User.email.ilike(like), User.id == numeric_id))
            .all()
        )

        results["examiners"] = (
            ExaminerProfile.query
            .join(User)
            .filter(db.or_(
                ExaminerProfile.full_name.ilike(like),
                ExaminerProfile.department.ilike(like),
                User.username.ilike(like),
                ExaminerProfile.id == numeric_id,
                User.id == numeric_id,
            ))
            .all()
        )

        results["examinations"] = (
            Examination.query
            .filter(db.or_(Examination.name.ilike(like), Examination.id == numeric_id))
            .all()
        )

        results["bookings"] = (
            Booking.query
            .join(User, Booking.student_id == User.id)
            .filter(db.or_(
                User.username.ilike(like),
                Booking.id == numeric_id,
            ))
            .all()
        )

    return render_template("admin/search.html", query=query, results=results)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _parse_dt(value):
    """Parse a datetime-local form input string into a Python datetime."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValueError("Enter a valid date and time.")


def _commit():
    try:
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        flash("The change conflicts with an existing or linked record.", "danger")
        return False


def _examination_values(exam=None, form=None):
    form = request.form if form is None else form
    course_id = form.get("course_id", type=int)
    course = db.session.get(Course, course_id) if course_id is not None and 0 < course_id <= 2147483647 else None
    if course_id is not None and not 0 < course_id <= 2147483647:
        raise ValueError("Select a valid course.")
    if not course or (course.status != "active" and (not exam or course.id != exam.course_id)):
        raise ValueError("Select an active course.")
    name = form.get("name", "").strip()
    exam_type = form.get("exam_type", "")
    duration = form.get("duration_minutes", type=int)
    marks = form.get("max_marks", type=float)
    status = form.get("status", exam.status) if exam else "Draft"
    if not name or len(name) > 150 or exam_type not in {"Viva", "Practical", "Project Demo", "Assessment"}:
        raise ValueError("Provide an examination name and valid type.")
    if duration is None or not 1 <= duration <= 2147483647 or marks is None or not isfinite(marks) or marks <= 0:
        raise ValueError("Duration must be a positive whole number within the supported range; maximum marks must be positive and finite.")
    if status not in {"Draft", "Slot Creation", "Booking Open", "Closed", "Completed"}:
        raise ValueError("Select a valid examination status.")
    dates = {field: _parse_dt(form.get(field)) for field in (
        "slot_creation_start", "slot_creation_end", "booking_start", "booking_end")}
    for start, end in (("slot_creation_start", "slot_creation_end"), ("booking_start", "booking_end")):
        if bool(dates[start]) != bool(dates[end]) or (dates[start] and dates[start] >= dates[end]):
            raise ValueError("Provide both timeline dates, with the start before the end.")
    if dates["slot_creation_end"] and dates["booking_start"] and dates["slot_creation_end"] > dates["booking_start"]:
        raise ValueError("Slot creation must end before student booking starts.")
    if exam:
        for slot in exam.slots:
            if slot.status == "Cancelled":
                continue
            start_at = datetime.combine(slot.date, slot.start_time)
            end_at = datetime.combine(slot.date, slot.end_time)
            if (end_at - start_at).total_seconds() < duration * 60:
                raise ValueError("The duration exceeds an existing slot. Adjust the slot first.")
            if dates["booking_end"] and start_at <= dates["booking_end"]:
                raise ValueError("Booking must close before every existing slot starts.")
    return dict(course_id=course_id, name=name, exam_type=exam_type, duration_minutes=duration,
                max_marks=marks, status=status, **dates)


def _rubric_values():
    name = request.form.get("criterion_name", "").strip()
    marks = request.form.get("max_marks", type=float)
    weightage = request.form.get("weightage", type=float)
    if (not name or len(name) > 150 or len(request.form.get("description", "").strip()) > 10000
            or marks is None or not isfinite(marks) or marks <= 0
            or weightage is None or not isfinite(weightage) or not 0 <= weightage <= 100):
        raise ValueError("Provide a criterion, positive marks, and weightage between 0 and 100.")
    return dict(criterion_name=name, max_marks=marks, weightage=weightage,
                description=request.form.get("description", "").strip())

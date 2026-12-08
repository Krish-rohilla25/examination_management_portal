"""JSON API using the portal's existing sessions, roles, and business rules."""

from datetime import datetime, timezone
from math import isfinite

from flask import Blueprint, abort, current_app, jsonify, request, session
from flask_login import current_user, login_user, logout_user
from werkzeug.datastructures import MultiDict
from werkzeug.security import check_password_hash, generate_password_hash

from app import db
from app.validation import valid_email
from app.admin import _examination_values
from app.examiner import _can_create_slot, _can_modify_slot, _slot_values
from app.models import Booking, Course, Examination, ExaminerProfile, ExamSlot, User
from app.operations import (OperationError, assign_examiner, book_slot, cancel_booking,
                            evaluate_booking, reschedule_booking, write_operation)
from app.rules import _booking_is_open, _published
from app.tracking import change_examination_status, record_examination

api_bp = Blueprint("api", __name__, url_prefix="/api")
EXAM_FIELDS = {"course_id", "name", "exam_type", "duration_minutes", "max_marks", "status",
               "slot_creation_start", "slot_creation_end", "booking_start", "booking_end"}
SLOT_FIELDS = {"date", "start_time", "end_time", "max_capacity"}


def _json(fields):
    if not request.is_json:
        abort(415, description="Use Content-Type: application/json.")
    values = request.get_json()
    if not isinstance(values, dict):
        abort(400, description="The JSON body must be an object.")
    unknown = set(values) - set(fields)
    if unknown:
        abort(400, description="Unknown or read-only fields: " + ", ".join(sorted(unknown)))
    return values


def _integer(value, name):
    if type(value) is not int or not 0 < value <= 2147483647:
        abort(400, description=f"{name} must be a positive integer within the supported range.")
    return value


def _number(value, name):
    try:
        valid = type(value) in {int, float} and isfinite(float(value))
    except OverflowError:
        valid = False
    if not valid:
        abort(400, description=f"{name} must be a finite number.")
    return value


def _text(value, name, limit, required=True):
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        abort(400, description=f"Provide a valid {name} of at most {limit} characters.")
    return value.strip()


def _role(*roles):
    if not current_user.is_authenticated or not current_user.is_active:
        abort(401, description="Log in before using this API.")
    if current_user.role == "examiner" and (not current_user.examiner_profile or current_user.examiner_profile.status != "approved"):
        abort(403, description="Examiner approval required.")
    if current_user.role not in roles:
        abort(403, description="Your role cannot perform this operation.")


def _filter_id(name):
    value = request.args.get(name)
    if value is None:
        return None
    try:
        result = int(value)
    except ValueError:
        abort(400, description=f"{name} must be a positive integer.")
    return _integer(result, name)


def _iso(value):
    return value.isoformat() + "Z" if value else None


def _user_json(user):
    result = dict(id=user.id, username=user.username, email=user.email,
                  role=user.role, is_active=user.is_active, created_at=_iso(user.created_at))
    if user.examiner_profile:
        profile = user.examiner_profile
        result["profile"] = dict(full_name=profile.full_name, department=profile.department,
                                 contact=profile.contact, status=profile.status)
    return result


def _exam_json(exam):
    result = {key: getattr(exam, key) for key in EXAM_FIELDS if not key.endswith(("_start", "_end"))}
    for field in ("slot_creation_start", "slot_creation_end", "booking_start", "booking_end"):
        result[field] = _iso(getattr(exam, field))
    result.update(id=exam.id, course_code=exam.course.course_code, booking_open=_booking_is_open(exam),
                  rubrics=[dict(id=r.id, criterion_name=r.criterion_name, max_marks=r.max_marks,
                                weightage=r.weightage, description=r.description) for r in exam.rubrics])
    return result


def _slot_json(slot):
    return dict(id=slot.id, examination_id=slot.examination_id, examiner_id=slot.examiner_id,
                examiner_name=slot.examiner.username, date=slot.date.isoformat(),
                start_time=slot.start_time.strftime("%H:%M"), end_time=slot.end_time.strftime("%H:%M"),
                max_capacity=slot.max_capacity, available_seats=slot.available_seats, status=slot.status)


def _booking_json(booking):
    result = dict(id=booking.id, student_id=booking.student_id, slot_id=booking.slot_id,
                  examination_id=booking.slot.examination_id, booking_date=_iso(booking.booking_date),
                  examination_name=booking.slot.examination.name, slot=_slot_json(booking.slot),
                  status=booking.status, result_published=_published(booking))
    if current_user.role != "student" or _published(booking):
        saved = booking.evaluation
        result.update(marks_obtained=saved.marks if saved else booking.marks_obtained,
                      max_marks=saved.max_marks if saved else booking.slot.examination.max_marks,
                      remarks=saved.remarks if saved else booking.remarks)
        if saved:
            result["evaluation"] = dict(examiner_id=saved.examiner_id, examiner_name=saved.examiner_name,
                                        evaluated_at=_iso(saved.evaluated_at), rubric_scores=saved.rubric_scores,
                                        imported=saved.imported)
    return result


@api_bp.before_request
def require_api_login():
    if request.endpoint in {"api.csrf_token", "api.login"}:
        return
    if not current_user.is_authenticated or not current_user.is_active:
        abort(401, description="Log in before using this API.")
    if current_user.role == "examiner" and (not current_user.examiner_profile or current_user.examiner_profile.status != "approved"):
        abort(403, description="Examiner approval required.")
    if current_user.role not in {"admin", "examiner", "student"}:
        abort(403)
    for field, value in (request.view_args or {}).items():
        if field.endswith("_id"):
            _integer(value, field)


@api_bp.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@api_bp.errorhandler(OperationError)
def operation_error(error):
    return jsonify(error=dict(code=error.code, message=str(error))), error.code


@api_bp.errorhandler(ValueError)
def validation_error(error):
    db.session.rollback()
    return jsonify(error=dict(code=400, message=str(error))), 400


@api_bp.get("/csrf-token")
def csrf_token():
    return jsonify(csrf_token=current_app.jinja_env.globals["csrf_token"]())


@api_bp.post("/login")
def login():
    values = _json({"username", "password"})
    username = _text(values.get("username"), "username", 80)
    password = values.get("password")
    if not isinstance(password, str):
        abort(400, description="Provide a password.")
    user = User.query.filter_by(username=username).first()
    if not user or not check_password_hash(user.password_hash, password):
        abort(401, description="Invalid username or password.")
    if user.role not in {"admin", "examiner", "student"} or not user.is_active or (user.role == "examiner" and (not user.examiner_profile or user.examiner_profile.status != "approved")):
        abort(403, description="The account is inactive or awaiting approval.")
    session.clear()
    login_user(user)
    return jsonify(data=_user_json(user), csrf_token=current_app.jinja_env.globals["csrf_token"]())


@api_bp.post("/logout")
def logout():
    logout_user()
    session.clear()
    return jsonify(message="Logged out.")


def _exams_query():
    exams = Examination.query
    if current_user.role == "student":
        exams = exams.join(Course).filter(Examination.status != "Draft", Course.status == "active")
    elif current_user.role == "examiner":
        own = db.select(ExamSlot.examination_id).where(ExamSlot.examiner_id == current_user.id)
        open_ids = [exam.id for exam in Examination.query.all() if _can_create_slot(exam)]
        exams = exams.filter(db.or_(Examination.id.in_(own), Examination.id.in_(open_ids)))
    return exams


def _exam_form(values, exam=None):
    merged = {field: getattr(exam, field) for field in EXAM_FIELDS} if exam else {}
    merged.update(values)
    for field in ("course_id", "duration_minutes"):
        if field in merged:
            _integer(merged[field], field)
    if "max_marks" in merged:
        _number(merged["max_marks"], "max_marks")
    for field, limit in (("name", 150), ("exam_type", 50), ("status", 30)):
        if field in merged:
            merged[field] = _text(merged[field], field, limit)
    for field in ("slot_creation_start", "slot_creation_end", "booking_start", "booking_end"):
        value = merged.get(field)
        if value is None or value == "":
            merged[field] = ""
            continue
        if not isinstance(value, datetime):
            if not isinstance(value, str) or "T" not in value:
                abort(400, description=f"{field} must be an ISO date and time, or null.")
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.tzinfo:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        merged[field] = value.strftime("%Y-%m-%dT%H:%M")
    return _examination_values(exam, MultiDict(merged))


@write_operation
def _save_exam(values, exam_id=None):
    _role("admin")
    exam = db.session.get(Examination, exam_id) if exam_id is not None else None
    if exam_id is not None and exam is None:
        abort(404)
    if exam is None and values.get("status", "Draft") != "Draft":
        abort(400, description="New examinations start in Draft status.")
    fields = _exam_form(values, exam)
    if exam:
        if exam.status == "Completed" and any(getattr(exam, key) != value for key, value in fields.items()):
            abort(409, description="Completed examinations are read-only.")
        change_examination_status(exam, fields.pop("status"))
        for key, value in fields.items():
            setattr(exam, key, value)
        db.session.flush()
        db.session.expire(exam, ["course"])
        record_examination(exam, "Updated")
    else:
        exam = Examination(**fields)
        db.session.add(exam)
        db.session.flush()
        record_examination(exam, "Created")
    return exam


@api_bp.route("/examinations", methods=["GET", "POST"])
def examinations():
    if request.method == "POST":
        exam = _save_exam(_json(EXAM_FIELDS))
        return jsonify(data=_exam_json(exam)), 201
    exams = _exams_query()
    if request.args.get("q"):
        exams = exams.filter(Examination.name.ilike(f"%{request.args['q']}%"))
    course_id = _filter_id("course_id")
    if course_id is not None:
        exams = exams.filter(Examination.course_id == course_id)
    for field in ("status", "exam_type"):
        if request.args.get(field):
            exams = exams.filter(getattr(Examination, field) == request.args[field])
    return jsonify(data=[_exam_json(exam) for exam in exams.order_by(Examination.id).all()])


@write_operation
def _delete_exam(exam_id):
    _role("admin")
    exam = Examination.query.get_or_404(exam_id)
    if exam.slots or exam.rubrics or exam.status == "Completed":
        abort(409, description="Cannot delete an examination with linked or completed records.")
    db.session.delete(exam)


@api_bp.route("/examinations/<int:exam_id>", methods=["GET", "PUT", "DELETE"])
def examination(exam_id):
    if request.method == "PUT":
        return jsonify(data=_exam_json(_save_exam(_json(EXAM_FIELDS), exam_id)))
    if request.method == "DELETE":
        _delete_exam(exam_id)
        return "", 204
    return jsonify(data=_exam_json(_exams_query().filter(Examination.id == exam_id).first_or_404()))


def _users_query(role):
    users = User.query.filter_by(role=role)
    if current_user.role == "student" or (current_user.role == "examiner" and role == "examiner"):
        users = users.filter(User.id == current_user.id)
    elif current_user.role == "examiner":
        assigned = db.select(Booking.student_id).join(ExamSlot).where(ExamSlot.examiner_id == current_user.id)
        users = users.filter(User.id.in_(assigned))
    return users


def _user_fields(role, creating=False):
    fields = {"username", "email"}
    if creating:
        fields.add("password")
    if role == "examiner":
        fields.update({"full_name", "department", "contact"})
        if current_user.role == "admin":
            fields.add("status")
    elif current_user.role == "admin":
        fields.add("is_active")
    return fields


@write_operation
def _save_user(role, values, user_id=None, deactivate=False):
    _role("admin", "student", "examiner")
    user = User.query.filter_by(id=user_id, role=role).first() if user_id is not None else None
    if user_id is not None and user is None:
        abort(404)
    if not user or deactivate:
        _role("admin")
    elif current_user.role != "admin" and user.id != current_user.id:
        abort(403)
    if deactivate:
        user.is_active = False
        if user.examiner_profile:
            user.examiner_profile.status = "deactivated"
        return user
    username = _text(values.get("username", user.username if user else None), "username", 80)
    email = _text(values.get("email", user.email if user else None), "email", 120).lower()
    if not valid_email(email):
        abort(400, description="Provide a valid email.")
    duplicate = User.query.filter(db.or_(User.username == username, User.email == email))
    if user:
        duplicate = duplicate.filter(User.id != user.id)
    if duplicate.first():
        abort(409, description="Username or email is already registered.")
    if not user:
        password = values.get("password")
        if not isinstance(password, str) or not 6 <= len(password) <= 128:
            abort(400, description="Password must have between 6 and 128 characters.")
        user = User(username=username, email=email, role=role, is_active=True,
                    password_hash=generate_password_hash(password, method="pbkdf2:sha256"))
        db.session.add(user)
        if role == "examiner":
            user.examiner_profile = ExaminerProfile(full_name=username, status="approved")
    user.username, user.email = username, email
    if role == "examiner":
        profile = user.examiner_profile
        if not profile:
            abort(409, description="The examiner has no profile. Contact Admin.")
        profile.full_name = _text(values.get("full_name", profile.full_name), "full name", 150)
        profile.department = _text(values.get("department", profile.department or ""), "department", 100, False)
        profile.contact = _text(values.get("contact", profile.contact or ""), "contact", 50, False)
        if "status" in values:
            _role("admin")
            status = _text(values["status"], "status", 20)
            if status not in {"approved", "deactivated"}:
                abort(400, description="Use approved or deactivated status.")
            profile.status = status
            user.is_active = status == "approved"
    elif "is_active" in values:
        _role("admin")
        if type(values["is_active"]) is not bool:
            abort(400, description="is_active must be true or false.")
        user.is_active = values["is_active"]
    return user


@api_bp.route("/students", defaults={"role": "student"}, methods=["GET", "POST"])
@api_bp.route("/examiners", defaults={"role": "examiner"}, methods=["GET", "POST"])
def users(role):
    if request.method == "POST":
        return jsonify(data=_user_json(_save_user(role, _json(_user_fields(role, True))))), 201
    return jsonify(data=[_user_json(user) for user in _users_query(role).order_by(User.id).all()])


@api_bp.route("/students/<int:user_id>", defaults={"role": "student"}, methods=["GET", "PUT", "DELETE"])
@api_bp.route("/examiners/<int:user_id>", defaults={"role": "examiner"}, methods=["GET", "PUT", "DELETE"])
def user(role, user_id):
    if request.method == "PUT":
        return jsonify(data=_user_json(_save_user(role, _json(_user_fields(role)), user_id)))
    if request.method == "DELETE":
        return jsonify(data=_user_json(_save_user(role, {}, user_id, deactivate=True)))
    return jsonify(data=_user_json(_users_query(role).filter(User.id == user_id).first_or_404()))


def _slots_query():
    slots = ExamSlot.query
    if current_user.role == "examiner":
        slots = slots.filter_by(examiner_id=current_user.id)
    elif current_user.role == "student":
        now = datetime.utcnow()
        visible = db.select(Examination.id).join(Course).where(Examination.status != "Draft", Course.status == "active")
        slots = slots.join(User, ExamSlot.examiner_id == User.id).join(ExaminerProfile).filter(
            ExamSlot.examination_id.in_(visible), ExamSlot.status == "Available", ExamSlot.available_seats > 0,
            User.is_active.is_(True), User.role == "examiner", ExaminerProfile.status == "approved",
            db.or_(ExamSlot.date > now.date(), db.and_(
                ExamSlot.date == now.date(), ExamSlot.start_time > now.time())))
    return slots


@write_operation
def _save_slot(values, slot_id=None, delete=False):
    _role("examiner")
    slot = ExamSlot.query.get_or_404(slot_id) if slot_id is not None else None
    if slot:
        if slot.examiner_id != current_user.id:
            abort(403)
        allowed, reason = _can_modify_slot(slot)
        if not allowed:
            abort(409, description=reason)
        if delete:
            db.session.delete(slot)
            return
        exam = slot.examination
    else:
        exam = Examination.query.get_or_404(_integer(values.get("examination_id"), "examination_id"))
        if not _can_create_slot(exam):
            abort(409, description="Slot creation is not currently open.")
    merged = {field: getattr(slot, field) for field in SLOT_FIELDS} if slot else {}
    merged.update({key: value for key, value in values.items() if key in SLOT_FIELDS})
    _integer(merged.get("max_capacity"), "max_capacity")
    for field in ("date", "start_time", "end_time"):
        value = merged.get(field)
        if slot and field not in values:
            merged[field] = value.isoformat()[:10 if field == "date" else 5]
        else:
            merged[field] = _text(value, field, 10)
    fields = _slot_values(exam, slot, MultiDict(merged))
    if slot:
        for key, value in fields.items():
            setattr(slot, key, value)
    else:
        slot = ExamSlot(examination_id=exam.id, examiner_id=current_user.id, status="Available", **fields)
        db.session.add(slot)
    return slot


@api_bp.route("/slots", methods=["GET", "POST"])
def slots():
    if request.method == "POST":
        slot = _save_slot(_json(SLOT_FIELDS | {"examination_id"}))
        return jsonify(data=_slot_json(slot)), 201
    query = _slots_query()
    exam_id = _filter_id("examination_id")
    if exam_id is not None:
        query = query.filter(ExamSlot.examination_id == exam_id)
    return jsonify(data=[_slot_json(slot) for slot in query.order_by(ExamSlot.date, ExamSlot.start_time).all()])


@api_bp.route("/slots/<int:slot_id>", methods=["GET", "PUT", "DELETE"])
def slot(slot_id):
    if request.method == "PUT":
        return jsonify(data=_slot_json(_save_slot(_json(SLOT_FIELDS), slot_id)))
    if request.method == "DELETE":
        _save_slot({}, slot_id, delete=True)
        return "", 204
    return jsonify(data=_slot_json(_slots_query().filter(ExamSlot.id == slot_id).first_or_404()))


@api_bp.put("/slots/<int:slot_id>/examiner")
def change_examiner(slot_id):
    values = _json({"examiner_id"})
    return jsonify(data=_slot_json(assign_examiner(slot_id, _integer(values.get("examiner_id"), "examiner_id"))))


def _bookings_query():
    query = Booking.query.join(ExamSlot)
    if current_user.role == "student":
        query = query.filter(Booking.student_id == current_user.id)
    elif current_user.role == "examiner":
        query = query.filter(ExamSlot.examiner_id == current_user.id)
    return query


@api_bp.route("/bookings", methods=["GET", "POST"])
def bookings():
    if request.method == "POST":
        values = _json({"slot_id"})
        return jsonify(data=_booking_json(book_slot(_integer(values.get("slot_id"), "slot_id")))), 201
    query = _bookings_query()
    exam_id = _filter_id("examination_id")
    if exam_id is not None:
        query = query.filter(ExamSlot.examination_id == exam_id)
    if request.args.get("status"):
        query = query.filter(Booking.status == request.args["status"])
    return jsonify(data=[_booking_json(booking) for booking in query.order_by(Booking.id).all()])


@api_bp.route("/bookings/<int:booking_id>", methods=["GET", "PUT", "DELETE"])
def booking(booking_id):
    if request.method == "PUT":
        values = _json({"slot_id"})
        return jsonify(data=_booking_json(reschedule_booking(booking_id, _integer(values.get("slot_id"), "slot_id"))))
    if request.method == "DELETE":
        return jsonify(data=_booking_json(cancel_booking(booking_id)))
    return jsonify(data=_booking_json(_bookings_query().filter(Booking.id == booking_id).first_or_404()))


@api_bp.post("/bookings/<int:booking_id>/evaluation")
def evaluation(booking_id):
    _role("examiner")
    values = _json({"marks_obtained", "remarks", "scores"})
    if "marks_obtained" in values:
        _number(values["marks_obtained"], "marks_obtained")
    values["remarks"] = _text(values.get("remarks", ""), "remarks", 10000, False)
    scores = values.pop("scores", {})
    if not isinstance(scores, dict):
        abort(400, description="scores must be an object keyed by rubric ID.")
    target = _bookings_query().filter(Booking.id == booking_id).first_or_404()
    expected = {str(rubric.id) for rubric in target.slot.examination.rubrics}
    if set(scores) - expected:
        abort(400, description="Use rubric IDs belonging to this examination.")
    if scores and "marks_obtained" in values:
        abort(400, description="Provide rubric scores or direct marks, not both.")
    for rubric_id, score in scores.items():
        if not rubric_id.isascii() or not rubric_id.isdigit():
            abort(400, description="Rubric IDs must be numeric object keys.")
        values[f"rubric_{rubric_id}"] = _number(score, "score")
    saved = evaluate_booking(booking_id, values)
    return jsonify(data=_booking_json(saved)), 201

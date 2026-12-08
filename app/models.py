"""
Database models for the Examination Management Portal.

Tables:
    User            - stores all users (Admin / Examiner / Student)
    ExaminerProfile - additional profile details for examiner users
    Course          - courses under which examinations are conducted
    Examination     - an exam linked to a course
    ExamRubric      - evaluation criteria for an examination
    ExamSlot        - a time slot created by an examiner
    Booking         - a student's booking for a slot
    BookingHistory  - snapshots of booking changes
    ExaminationHistory - examination status and edit history
    Evaluation      - saved evaluator, marks, remarks, and rubric scores
"""

from datetime import datetime
from flask_login import UserMixin
from app import db



# User

class User(UserMixin, db.Model):  # UserMixin gives Flask-Login: is_authenticated, get_id(), etc.
    __tablename__ = "user"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)

    # Role: 'admin', 'examiner', or 'student'
    role = db.Column(db.String(20), nullable=False, default="student")

    # Active flag — examiners start inactive until Admin approves
    is_active = db.Column(db.Boolean, default=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    examiner_profile = db.relationship("ExaminerProfile", back_populates="user", uselist=False)
    bookings = db.relationship("Booking", back_populates="student")
    slots = db.relationship("ExamSlot", back_populates="examiner")

    def __repr__(self):
        return f"<User {self.username} ({self.role})>"


# Examiner Profile

class ExaminerProfile(db.Model):
    __tablename__ = "examiner_profile"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), unique=True, nullable=False)

    full_name = db.Column(db.String(150), nullable=False)
    department = db.Column(db.String(100))
    contact = db.Column(db.String(50))

    # 'pending', 'approved', 'deactivated'
    status = db.Column(db.String(20), nullable=False, default="pending")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationship back to User
    user = db.relationship("User", back_populates="examiner_profile")

    def __repr__(self):
        return f"<ExaminerProfile {self.full_name} ({self.status})>"


# Course

class Course(db.Model):
    __tablename__ = "course"

    id = db.Column(db.Integer, primary_key=True)
    course_code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text)

    # 'active' or 'inactive'
    status = db.Column(db.String(20), nullable=False, default="active")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # One course can have many examinations
    examinations = db.relationship("Examination", back_populates="course")

    def __repr__(self):
        return f"<Course {self.course_code} - {self.name}>"


# Examination

class Examination(db.Model):
    __tablename__ = "examination"

    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("course.id"), nullable=False)

    name = db.Column(db.String(150), nullable=False)

    # Type: 'Viva', 'Practical', 'Project Demo', 'Assessment'
    exam_type = db.Column(db.String(50), nullable=False)

    duration_minutes = db.Column(db.Integer, nullable=False)  # exam duration
    max_marks = db.Column(db.Float, nullable=False)

    # Dates controlling when examiners can create slots
    slot_creation_start = db.Column(db.DateTime)
    slot_creation_end = db.Column(db.DateTime)

    # Dates controlling when students can book slots
    booking_start = db.Column(db.DateTime)
    booking_end = db.Column(db.DateTime)

    # Status: 'Draft', 'Slot Creation', 'Booking Open', 'Closed', 'Completed'
    status = db.Column(db.String(30), nullable=False, default="Draft")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    course = db.relationship("Course", back_populates="examinations")
    rubrics = db.relationship("ExamRubric", back_populates="examination")
    slots = db.relationship("ExamSlot", back_populates="examination")
    history_entries = db.relationship("ExaminationHistory", back_populates="examination", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Examination {self.name} ({self.exam_type})>"


# Examination Rubric

class ExamRubric(db.Model):
    __tablename__ = "exam_rubric"

    id = db.Column(db.Integer, primary_key=True)
    examination_id = db.Column(db.Integer, db.ForeignKey("examination.id"), nullable=False)

    criterion_name = db.Column(db.String(150), nullable=False)
    max_marks = db.Column(db.Float, nullable=False)
    weightage = db.Column(db.Float, nullable=False)   # percentage weight (0–100)
    description = db.Column(db.Text)

    # Relationship back to Examination
    examination = db.relationship("Examination", back_populates="rubrics")

    def __repr__(self):
        return f"<ExamRubric {self.criterion_name} for exam_id={self.examination_id}>"


# Examination Slot


class ExamSlot(db.Model):
    __tablename__ = "exam_slot"

    id = db.Column(db.Integer, primary_key=True)
    examination_id = db.Column(db.Integer, db.ForeignKey("examination.id"), nullable=False)
    examiner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)

    date = db.Column(db.Date, nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)

    max_capacity = db.Column(db.Integer, nullable=False, default=1)
    available_seats = db.Column(db.Integer, nullable=False, default=1)

    # Status: 'Available', 'Full', 'Cancelled', 'Completed'
    status = db.Column(db.String(20), nullable=False, default="Available")

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    examination = db.relationship("Examination", back_populates="slots")
    examiner = db.relationship("User", back_populates="slots")
    bookings = db.relationship("Booking", back_populates="slot")

    def __repr__(self):
        return f"<ExamSlot exam_id={self.examination_id} on {self.date} [{self.status}]>"


# Booking

class Booking(db.Model):
    __tablename__ = "booking"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    slot_id = db.Column(db.Integer, db.ForeignKey("exam_slot.id"), nullable=False)

    booking_date = db.Column(db.DateTime, default=datetime.utcnow)

    # Status: 'Booked', 'Cancelled', 'Completed'
    status = db.Column(db.String(20), nullable=False, default="Booked")

    # Marks and remarks filled by the examiner after evaluation
    marks_obtained = db.Column(db.Float)
    remarks = db.Column(db.Text)

    # Prevent a student from booking the same slot twice
    __table_args__ = (
        db.UniqueConstraint("student_id", "slot_id", name="uq_student_slot"),
    )

    # Relationships
    student = db.relationship("User", back_populates="bookings")
    slot = db.relationship("ExamSlot", back_populates="bookings")
    history_entries = db.relationship("BookingHistory", back_populates="booking", order_by="BookingHistory.id")
    evaluation = db.relationship("Evaluation", back_populates="booking", uselist=False)

    def __repr__(self):
        return f"<Booking student_id={self.student_id} slot_id={self.slot_id} [{self.status}]>"


class BookingHistory(db.Model):
    __tablename__ = "booking_history"

    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey("booking.id"), nullable=False, index=True)
    examination_id = db.Column(db.Integer, db.ForeignKey("examination.id"), nullable=False, index=True)
    slot_id = db.Column(db.Integer, db.ForeignKey("exam_slot.id"), nullable=False)
    action = db.Column(db.String(30), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    occurred_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    actor_name = db.Column(db.String(80), nullable=False)
    examination_name = db.Column(db.String(150), nullable=False)
    course_code = db.Column(db.String(20), nullable=False)
    slot_date = db.Column(db.Date, nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    examiner_name = db.Column(db.String(80), nullable=False)
    notes = db.Column(db.Text)

    booking = db.relationship("Booking", back_populates="history_entries")
    slot = db.relationship("ExamSlot")


class ExaminationHistory(db.Model):
    __tablename__ = "examination_history"

    id = db.Column(db.Integer, primary_key=True)
    examination_id = db.Column(db.Integer, db.ForeignKey("examination.id"), nullable=False, index=True)
    action = db.Column(db.String(30), nullable=False)
    status = db.Column(db.String(30), nullable=False)
    occurred_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    actor_name = db.Column(db.String(80), nullable=False)
    examination_name = db.Column(db.String(150), nullable=False)
    course_code = db.Column(db.String(20), nullable=False)
    notes = db.Column(db.Text)

    examination = db.relationship("Examination", back_populates="history_entries")


class Evaluation(db.Model):
    __tablename__ = "evaluation"

    id = db.Column(db.Integer, primary_key=True)
    booking_id = db.Column(db.Integer, db.ForeignKey("booking.id"), nullable=False, unique=True)
    examiner_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    examiner_name = db.Column(db.String(80))
    evaluated_at = db.Column(db.DateTime)
    marks = db.Column(db.Float, nullable=False)
    max_marks = db.Column(db.Float, nullable=False)
    remarks = db.Column(db.Text)
    rubric_scores = db.Column(db.JSON, nullable=False, default=list)
    imported = db.Column(db.Boolean, nullable=False, default=False)

    booking = db.relationship("Booking", back_populates="evaluation")
    examiner = db.relationship("User")


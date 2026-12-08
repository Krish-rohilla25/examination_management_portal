"""
app/auth.py - Login, Register, Logout routes.

Roles:
    admin    - pre-created, login only (no registration)
    examiner - self-registers, needs admin approval before login
    student  - self-registers, can login immediately
"""

from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash, check_password_hash

from app import db
from app.validation import valid_email
from app.models import User, ExaminerProfile

auth_bp = Blueprint("auth", __name__)


def _dashboard_url(role):
    """Return the dashboard URL for a given role string."""
    if role == "admin":
        return url_for("admin.dashboard")
    if role == "examiner":
        return url_for("examiner.dashboard")
    return url_for("student.dashboard")


@auth_bp.route("/")
def index():
    # Redirect to dashboard if already logged in, else show login
    if current_user.is_authenticated:
        return redirect(_dashboard_url(current_user.role))
    return redirect(url_for("auth.login"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(_dashboard_url(current_user.role))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter_by(username=username).first()

        if not user or not check_password_hash(user.password_hash, password):
            flash("Invalid username or password.", "danger")
            return render_template("auth/login.html")

        # Examiners must be approved before they can log in
        if user.role == "examiner":
            profile = user.examiner_profile
            if not profile or profile.status != "approved":
                flash("Your account is pending admin approval.", "warning")
                return render_template("auth/login.html")

        if not user.is_active:
            flash("Your account has been deactivated. Contact admin.", "danger")
            return render_template("auth/login.html")

        if user.role not in {"admin", "examiner", "student"}:
            flash("Invalid account role. Contact admin.", "danger")
            return render_template("auth/login.html"), 403

        session.clear()
        login_user(user)
        current_app.jinja_env.globals["csrf_token"]()
        flash(f"Welcome, {user.username}!", "success")
        return redirect(_dashboard_url(user.role))

    return render_template("auth/login.html")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(_dashboard_url(current_user.role))

    if request.method == "POST":
        username   = request.form.get("username", "").strip()
        email      = request.form.get("email", "").strip().lower()
        password   = request.form.get("password", "")
        confirm    = request.form.get("confirm_password", "")
        role       = request.form.get("role", "student")
        full_name  = request.form.get("full_name", "").strip()
        department = request.form.get("department", "").strip()
        contact    = request.form.get("contact", "").strip()

        # Validation
        if not username or len(username) > 80 or not valid_email(email):
            flash("Provide a username of at most 80 characters and a valid email of at most 120 characters.", "danger")
            return render_template("auth/register.html"), 400

        if role not in ("examiner", "student"):
            flash("Invalid role.", "danger")
            return render_template("auth/register.html"), 400

        if password != confirm:
            flash("Passwords do not match.", "danger")
            return render_template("auth/register.html"), 400

        if not 6 <= len(password) <= 128:
            flash("Password must have between 6 and 128 characters.", "danger")
            return render_template("auth/register.html"), 400

        if len(full_name) > 150 or len(department) > 100 or len(contact) > 50:
            flash("Profile details exceed the field limits.", "danger")
            return render_template("auth/register.html"), 400

        if User.query.filter_by(username=username).first():
            flash("Username already taken.", "danger")
            return render_template("auth/register.html"), 400

        if User.query.filter_by(email=email).first():
            flash("Email already registered.", "danger")
            return render_template("auth/register.html"), 400

        # Create user record
        new_user = User(
            username=username,
            email=email,
            password_hash=generate_password_hash(password, method="pbkdf2:sha256"),
            role=role,
            is_active=True,
        )
        db.session.add(new_user)
        if role == "examiner":
            db.session.add(ExaminerProfile(user=new_user, full_name=full_name or username,
                                          department=department, contact=contact, status="pending"))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("Username or email already registered.", "danger")
            return render_template("auth/register.html"), 400
        if role == "examiner":
            flash("Registered successfully. Wait for admin approval before logging in.", "info")
        else:
            flash("Registered successfully. You can now log in.", "success")

        return redirect(url_for("auth.login"))

    return render_template("auth/register.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))


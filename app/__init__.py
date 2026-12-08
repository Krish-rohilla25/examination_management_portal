import os
import secrets
from datetime import timedelta
from hmac import compare_digest
import sqlite3

from flask import Flask, abort, jsonify, request, session
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, current_user
from sqlalchemy import event
from sqlalchemy.engine import Engine
from werkzeug.exceptions import HTTPException

db = SQLAlchemy()
login_manager = LoginManager()


@event.listens_for(Engine, "connect")
def enable_foreign_keys(connection, connection_record):
    if isinstance(connection, sqlite3.Connection):
        connection.execute("PRAGMA foreign_keys = ON")


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)

    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///emp.db"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",
        SESSION_PROTECTION="strong",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    )
    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"] or len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError("Set SECRET_KEY to a random value of at least 32 characters.")

    def csrf_token():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(32)
        return session["csrf_token"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def refresh_session():
        if request.endpoint == "static":
            return
        if current_user.is_authenticated:
            # Refresh the signed cookie's age while the user is active.
            session.modified = True
        elif "_user_id" in session:
            session.clear()

    @app.before_request
    def protect_forms():
        if request.endpoint is None:
            return
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            token = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
            expected = session.get("csrf_token", "")
            if not expected or not compare_digest(token.encode(), expected.encode()):
                abort(400, description="Invalid CSRF token. Reload the form and try again.")

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        if request.path == "/api" or request.path.startswith("/api/"):
            return jsonify(error=dict(code=error.code, message=error.description)), error.code
        return error

    db.init_app(app)

    # Flask-Login setup
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please log in to access this page."
    login_manager.login_message_category = "warning"

    # Tell Flask-Login how to load a user from the session cookie
    from app.models import User

    @login_manager.user_loader
    def load_user(user_id):
        try:
            record_id = int(user_id)
            if not 0 < record_id <= 9223372036854775807:
                return None
            user = db.session.get(User, record_id)
            if not user or not user.is_active or user.role not in {"admin", "examiner", "student"}:
                return None
            if user.role == "examiner" and (not user.examiner_profile or user.examiner_profile.status != "approved"):
                return None
            return user
        except (ValueError, TypeError):
            return None

    # Register blueprints
    from app.auth import auth_bp
    from app.admin import admin_bp
    from app.examiner import examiner_bp
    from app.student import student_bp
    from app.api import api_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(examiner_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(api_bp)

    return app

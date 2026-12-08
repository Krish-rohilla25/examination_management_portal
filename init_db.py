"""
init_db.py - Creates all tables and seeds the default admin user.

Uses raw SQLite queries (sqlite3 module) — no SQLAlchemy dependency.

Usage:
    python init_db.py
"""

import os
import sqlite3
import argparse
from getpass import getpass
from werkzeug.security import generate_password_hash

# Database lives in the instance/ folder (created if it doesn't exist)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "instance", "emp.db")

CREATE_TABLES_SQL = """
-- Users table: stores admin, examiner and student accounts
CREATE TABLE IF NOT EXISTS user (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE,
    email         TEXT    NOT NULL UNIQUE,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL DEFAULT 'student',  -- 'admin', 'examiner', 'student'
    is_active     INTEGER NOT NULL DEFAULT 1,          -- 1 = active, 0 = inactive
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Examiner profile: extra details for examiner users
CREATE TABLE IF NOT EXISTS examiner_profile (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL UNIQUE REFERENCES user(id),
    full_name  TEXT    NOT NULL,
    department TEXT,
    contact    TEXT,
    status     TEXT    NOT NULL DEFAULT 'pending',     -- 'pending', 'approved', 'deactivated'
    created_at TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Course: a subject under which examinations are held
CREATE TABLE IF NOT EXISTS course (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL,
    description TEXT,
    status      TEXT    NOT NULL DEFAULT 'active',     -- 'active', 'inactive'
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Examination: an exam linked to a course
CREATE TABLE IF NOT EXISTS examination (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id            INTEGER NOT NULL REFERENCES course(id),
    name                 TEXT    NOT NULL,
    exam_type            TEXT    NOT NULL,              -- 'Viva', 'Practical', 'Project Demo', 'Assessment'
    duration_minutes     INTEGER NOT NULL,
    max_marks            REAL    NOT NULL,
    slot_creation_start  TEXT,                          -- ISO datetime
    slot_creation_end    TEXT,
    booking_start        TEXT,
    booking_end          TEXT,
    status               TEXT    NOT NULL DEFAULT 'Draft', -- 'Draft','Slot Creation','Booking Open','Closed','Completed'
    created_at           TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Examination rubric: evaluation criteria for an exam
CREATE TABLE IF NOT EXISTS exam_rubric (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    examination_id  INTEGER NOT NULL REFERENCES examination(id),
    criterion_name  TEXT    NOT NULL,
    max_marks       REAL    NOT NULL,
    weightage       REAL    NOT NULL,                   -- percentage weight (0-100)
    description     TEXT
);

-- Examination slot: a time slot created by an examiner
CREATE TABLE IF NOT EXISTS exam_slot (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    examination_id  INTEGER NOT NULL REFERENCES examination(id),
    examiner_id     INTEGER NOT NULL REFERENCES user(id),
    date            TEXT    NOT NULL,                   -- ISO date YYYY-MM-DD
    start_time      TEXT    NOT NULL,                   -- HH:MM
    end_time        TEXT    NOT NULL,
    max_capacity    INTEGER NOT NULL DEFAULT 1,
    available_seats INTEGER NOT NULL DEFAULT 1,
    status          TEXT    NOT NULL DEFAULT 'Available', -- 'Available','Full','Cancelled','Completed'
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Booking: a student's reservation of an exam slot
CREATE TABLE IF NOT EXISTS booking (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id     INTEGER NOT NULL REFERENCES user(id),
    slot_id        INTEGER NOT NULL REFERENCES exam_slot(id),
    booking_date   TEXT    NOT NULL DEFAULT (datetime('now')),
    status         TEXT    NOT NULL DEFAULT 'Booked',   -- 'Booked','Cancelled','Completed'
    marks_obtained REAL,
    remarks        TEXT,
    UNIQUE (student_id, slot_id)                        -- prevent duplicate bookings
);

CREATE TABLE IF NOT EXISTS booking_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL REFERENCES booking(id),
    examination_id INTEGER NOT NULL REFERENCES examination(id),
    slot_id INTEGER NOT NULL REFERENCES exam_slot(id),
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    occurred_at TEXT NOT NULL DEFAULT (datetime('now')),
    actor_name TEXT NOT NULL,
    examination_name TEXT NOT NULL,
    course_code TEXT NOT NULL,
    slot_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    examiner_name TEXT NOT NULL,
    notes TEXT
);
CREATE INDEX IF NOT EXISTS ix_booking_history_booking_id ON booking_history(booking_id);
CREATE INDEX IF NOT EXISTS ix_booking_history_examination_id ON booking_history(examination_id);

CREATE TABLE IF NOT EXISTS examination_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    examination_id INTEGER NOT NULL REFERENCES examination(id),
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    occurred_at TEXT NOT NULL DEFAULT (datetime('now')),
    actor_name TEXT NOT NULL,
    examination_name TEXT NOT NULL,
    course_code TEXT NOT NULL,
    notes TEXT
);
CREATE INDEX IF NOT EXISTS ix_examination_history_examination_id ON examination_history(examination_id);

CREATE TABLE IF NOT EXISTS evaluation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL UNIQUE REFERENCES booking(id),
    examiner_id INTEGER REFERENCES user(id),
    examiner_name TEXT,
    evaluated_at TEXT,
    marks REAL NOT NULL,
    max_marks REAL NOT NULL,
    remarks TEXT,
    rubric_scores TEXT NOT NULL DEFAULT '[]',
    imported INTEGER NOT NULL DEFAULT 0
);

"""


def create_tables(con):
    con.executescript(CREATE_TABLES_SQL)
    con.executescript("""
        INSERT INTO booking_history
            (booking_id, examination_id, slot_id, action, status, actor_name,
             examination_name, course_code, slot_date, start_time, end_time, examiner_name, notes)
        SELECT b.id, e.id, s.id, 'Imported', b.status, 'System', e.name, c.course_code,
               s.date, s.start_time, s.end_time, u.username,
               'Existing state imported. Earlier changes and their times are unknown.'
        FROM booking b JOIN exam_slot s ON s.id = b.slot_id
        JOIN examination e ON e.id = s.examination_id JOIN course c ON c.id = e.course_id
        JOIN user u ON u.id = s.examiner_id
        WHERE NOT EXISTS (SELECT 1 FROM booking_history h WHERE h.booking_id = b.id);

        INSERT INTO examination_history
            (examination_id, action, status, actor_name, examination_name, course_code, notes)
        SELECT e.id, 'Imported', e.status, 'System', e.name, c.course_code,
               'Existing state imported. Earlier status changes and completion time are unknown.'
        FROM examination e JOIN course c ON c.id = e.course_id
        WHERE NOT EXISTS (SELECT 1 FROM examination_history h WHERE h.examination_id = e.id);

        INSERT INTO evaluation (booking_id, marks, max_marks, remarks, rubric_scores, imported)
        SELECT b.id, b.marks_obtained, e.max_marks, b.remarks, '[]', 1
        FROM booking b JOIN exam_slot s ON s.id = b.slot_id
        JOIN examination e ON e.id = s.examination_id
        WHERE b.status = 'Completed' AND b.marks_obtained IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM evaluation v WHERE v.booking_id = b.id);
    """)
    print("Tables ready; existing records preserved and history initialized.")


def seed_admin(con, password=None, reset=False):
    """Create the admin, or explicitly reset the existing admin's password."""
    cur = con.execute("SELECT id FROM user WHERE role = 'admin' LIMIT 1")
    admin = cur.fetchone()
    if admin and not reset:
        print("Admin already exists — skipping.")
        return

    password = password or os.environ.get("ADMIN_PASSWORD")
    if not password:
        password = getpass("Admin password (at least 12 characters): ")
        if password != getpass("Confirm admin password: "):
            raise ValueError("Passwords do not match.")
    if len(password) < 12:
        raise ValueError("Admin password must have at least 12 characters.")
    hashed = generate_password_hash(password, method="pbkdf2:sha256")
    if admin:
        con.execute("UPDATE user SET password_hash = ? WHERE id = ?", (hashed, admin[0]))
        con.commit()
        print("Admin password updated.")
        return
    con.execute(
        "INSERT INTO user (username, email, password_hash, role, is_active) VALUES (?, ?, ?, 'admin', 1)",
        ("admin", "admin@emp.local", hashed),
    )
    con.commit()
    print("Admin created: username='admin'.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset-admin-password", action="store_true")
    args = parser.parse_args()
    os.makedirs(os.path.join(BASE_DIR, "instance"), exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("PRAGMA foreign_keys = ON")  # enforce FK constraints

    create_tables(con)
    seed_admin(con, reset=args.reset_admin_password)

    con.close()
    print(f"Done. Database: {DB_PATH}")

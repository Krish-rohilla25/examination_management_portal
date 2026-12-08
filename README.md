# Examination Management Portal (EMP)

A web application for managing examinations in educational institutions.

### User Roles
- **Admin:** Manages courses, examinations, examiners and bookings.
- **Examiner:** Creates examination slots and evaluates students.
- **Student:** Books examination slots and views results.

### Tech Stack
- Backend: Flask (Python)
- Frontend: HTML, CSS, Bootstrap, Jinja2
- Database: SQLite

### Project Structure
```
examination_management_portal/
├── app/
│   ├── __init__.py      # Flask app factory + db setup
│   ├── api.py           # JSON resource endpoints
│   ├── operations.py    # Shared booking and evaluation operations
│   ├── rules.py         # Shared booking and publication rules
│   ├── validation.py    # Shared email validation
│   ├── static/js/validation.js # Browser form validation
│   └── models.py        # SQLAlchemy models used by the application
├── instance/
│   └── emp.db           # SQLite database (auto-created)
├── init_db.py           # Creates tables using SQLite + seeds admin user
├── run.py               # Dev server entry point
├── requirements.txt
├── API.md               # API endpoints, permissions, and curl examples
└── README.md
```

### Setup
```bash
pip install -r requirements.txt
export SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
python init_db.py      # creates/upgrades DB and seeds admin
python run.py          # start dev server
```

Keep the same private `SECRET_KEY` across restarts. Changing it invalidates sessions.
Debug mode is disabled by default; set `FLASK_DEBUG=1` for local debugging.

The initial admin username is `admin`. Setup prompts for a password of at least
12 characters, or reads `ADMIN_PASSWORD` from the environment. Passwords are not
printed. Existing admins are preserved unless you explicitly reset their password:

```bash
python init_db.py --reset-admin-password
```

Run that command if your database still uses the previous default password.

Timeline values use UTC. Slot creation requires the admin to open it and, if
configured, the current time to fall within its timeline. Closing it takes effect
even inside the configured timeline. Courses with examinations and examinations
with slots or rubrics cannot be deleted, preserving linked records.

### Development Verification
Automated tests were used during development to check booking rules, validation,
permissions, history, evaluations, and sessions. Test files are excluded from the
intended submission ZIP and are not required to install or run the application.
No Node.js installation is required to run the portal.

To check the main flow manually: Admin creates an examination and approves an
examiner; the examiner creates slots; a student books a slot; the examiner evaluates
the student; Admin completes the examination; the student views the published result.

### Status
Core Milestones 0–6 complete. Recommended milestones: API Integration and
Frontend and Backend Validation, and Flask-Login Integration and Security (complete).

### JSON API
Manual Flask controllers provide GET, POST, PUT, and DELETE endpoints for
examinations, examiners, students, slots, and bookings under `/api`. They share the
website's session login, role permissions, timing and capacity checks, and history
tracking. Additional endpoints support examiner reassignment, booking rescheduling,
and evaluation submission. Unpublished student results remain private.

See [API.md](API.md) for the endpoint list, payload fields, permission rules, error
responses, and curl examples. JSON clients first fetch `/api/csrf-token`, retain the
session cookie, and send the token in `X-CSRF-Token` for write requests. Login returns
a replacement token. This milestone needs no additional dependencies or schema changes.

### Examiner Workflow
- Register as an examiner and wait for Admin approval before logging in.
- Update your full name, email, department, and contact under My Profile.
- View dashboard counts, assigned examinations, slots, student bookings, and pending evaluations.
- Create slots while Admin has opened slot creation and the configured timeline allows it.
- Edit or remove future slots before booking starts, provided no booking records exist for them.
- View booked students and evaluate only bookings in slots assigned to you.

An examination is considered assigned when it has a slot assigned to the examiner.
Examinations open for slot creation are listed separately through their Create Slot
action; they do not increase the assigned examination count until a slot is created.
All slot dates and times use UTC. Overlapping slots, invalid capacities, past slots,
and slots shorter than the examination duration are rejected.

Rubric scores use `sum(score / criterion_max * weightage / 100) * exam_max`.
Rubric weightages must total 100%; otherwise Admin must correct them before
submission. Without rubrics, the examiner enters marks directly within the exam's
maximum. Final marks and remarks are stored on the booking, which becomes Completed.
Submitted evaluations are read-only; cancelled bookings cannot be evaluated.
Milestone 4 required no database schema changes.

### Student Workflow
- Register as a student and log in immediately.
- Update your username and email under My Profile.
- Search examinations by examination name, course name, or course code; filter by course, type, and status.
- View future available slots and book one while Admin has opened student booking and its timeline allows it.
- View booking status, upcoming examinations, schedule, and examination history.
- Cancel an upcoming booking before the booking deadline. Cancellation releases its seat.
- View your marks and feedback after Admin selects Complete and Publish Results for the examination.

Draft examinations and inactive courses are hidden from examination browsing.
Booking requires a future available slot with seats and an active, approved examiner.
Each student can have only one Booked or Completed booking per examination.
SQLite booking transactions prevent simultaneous requests from taking the same last
seat or booking different slots for the same examination. Full slots become Available
again when a student cancels before the deadline.

Cancellation is permitted before the configured booking deadline even if Admin has
closed new bookings early. Without a configured deadline, cancellation is permitted
until the slot starts. Cancelled and completed records appear in History. Rebooking
a previously cancelled slot restores that booking record, matching the existing
unique student/slot constraint. Milestone 6 records each booking, cancellation,
rebooking, rescheduling, examiner change, and evaluation in a separate history entry.

Marks and remarks remain hidden on every student page until both the booking and
examination are Completed. Students can access only their own booking records,
history, results, and feedback. Milestone 5 required no database schema changes.

To try the complete flow: Admin creates a course and examination, an approved
examiner creates a future slot during slot creation, Admin opens student booking,
and a student books the slot. The examiner submits an evaluation; Admin then selects
Complete and Publish Results to make it visible in the student's Results page.

### Milestone 6 Database Upgrade
Stop the running server and run this once before starting the updated application:

```bash
python3 init_db.py
```

The upgrade adds `booking_history`, `examination_history`, and `evaluation` tables
without dropping or replacing existing data. Running it again is safe. Existing
records receive an Imported history entry. Existing completed evaluations retain
their marks and remarks; unknown original examiners, completion times, and rubric
scores remain unknown. Their maximum marks are copied from the examination at
import. Changes made before this upgrade cannot be reconstructed.

### History and Evaluation Tracking
- Admin: open History to view all booking events and examination status changes,
  optionally filtered by student or examination ID. Click a booking number for its
  full timeline and evaluation record.
- Student: History includes past records and a timeline of all your booking changes.
  Click a booking number for its timeline and, after publication, the evaluation.
- Examiner: View Evaluation shows the original evaluator, completion time, marks,
  remarks, and saved rubric scores for bookings currently assigned to you.

History entries preserve examination names, courses, slot dates/times, examiner
names, actions, actors, and timestamps. Each is committed with its related change,
so a failed operation does not leave misleading history or incorrect seat counts.
Evaluation records preserve the original maximum marks and rubric definitions even
if Admin later changes the examination or rubrics. Slots referenced in booking
history cannot be edited or removed.

Examination status changes follow these rules through both the status menu and edit
form:

| Current status | Allowed next status |
| --- | --- |
| Draft | Slot Creation, Booking Open |
| Slot Creation | Draft (pause creation), Booking Open |
| Booking Open | Closed, Completed |
| Closed | Booking Open, Completed |
| Completed | None |

Completion requires all bookings to be evaluated or cancelled. It closes the
examination's remaining slots, records the completion time, and publishes results.
Completed examinations are read-only. Booking and slot creation still require their
admin-controlled open status and configured time windows. Students see only their
own records, and unpublished marks and feedback remain hidden throughout history.

### Frontend and Backend Validation
HTML5 inputs enforce required fields, field lengths, whole-number capacity and
duration, email format, and score ranges. Shared JavaScript checks password
confirmation, positive maximum marks, paired and ordered timeline dates, and
future slot times in UTC. Slots must last at least the examination duration and
start after booking closes. Invalid fields show browser validation messages.

Flask validates submissions even when JavaScript is disabled or requests are sent
directly. Registration, profile forms, and JSON user endpoints reject malformed
email addresses and enforce field limits. New account passwords accept 6–128
characters. Examination edits cannot extend the duration beyond an existing slot
or move the booking deadline past a slot's start. Slot creation closes exactly at
its deadline and requires an active course. Remarks and descriptions allow at
most 10000 characters. Invalid forms retain entered details; passwords are cleared.

Existing transaction checks prevent duplicate bookings and overbooking, including
simultaneous requests. A slot with an inconsistent available-seat count cannot
accept a booking. Evaluation checks reject missing, negative, excessive, or
non-finite marks; rubric weights must total 100% before submission.

No database upgrade or new application dependency is needed.

To try the validation, enter mismatched registration passwords, reverse a booking
timeline, or choose a slot shorter than the examination. The browser should show a
message. Flask also validates requests on the server when browser checks are bypassed.

### Flask-Login Integration and Security
Flask-Login manages authentication with hashed passwords and signed session
cookies. Admin, examiner, and student pages have role restrictions; API endpoints
also enforce role and record ownership. Examiners require Admin approval.
Deactivation or revoked approval removes access on the next request, including
for users who were already logged in. Invalid or deleted session users are rejected.

Successful website and API logins clear previous session data and replace the CSRF
token. Logout clears session data and requires POST with a valid CSRF token.
Sessions expire after 30 minutes without activity. Active requests refresh that
timeout; static assets do not. Cookies are non-permanent, use HttpOnly and
SameSite=Lax, and Flask-Login's strong session protection invalidates authentication
when its browser/IP identifier changes.

For an HTTPS deployment, enable the Secure cookie flag before starting the app:

```bash
export SESSION_COOKIE_SECURE=1
```

Leave this setting unset for the local HTTP development server. Keep SECRET_KEY
private and stable across restarts. Private responses use Cache-Control: no-store;
response headers also prevent framing and MIME type guessing and restrict referrer
information to the same origin.

These settings follow the [Flask security documentation](https://flask.palletsprojects.com/en/stable/web-security/)
and [Flask-Login session protection documentation](https://flask-login.readthedocs.io/en/latest/#session-protection).
No additional dependency or database upgrade is required.

### Final Submission
Include the application source, `init_db.py`, `run.py`, `requirements.txt`, this
README, `API.md`, and the [final PDF report](docs/24f2003053_EMP_Report.pdf) in the ZIP.
Development tests, virtual environments, local databases, caches, cookie files,
and private environment files are not needed in the submission package.
The database is recreated using `init_db.py`.

Before submitting, replace the report's video-link placeholder, remove its draft
notice, and export the edited Word document to a PDF of 3–5 pages. The report must
contain the demo video link and AI usage declaration. Share the video with anyone
with the link using Viewer access. The final commit message is
`Milestone-EMP Final-Submission`. Push the code and final report to GitHub before
submitting on the viva portal.

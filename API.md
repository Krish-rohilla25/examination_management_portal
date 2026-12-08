# JSON API

The API uses manual Flask controllers under `/api` and supports GET, POST, PUT,
and DELETE. No additional packages or database changes are required. Start the
application using the README instructions.

## Login and CSRF

The API shares Flask-Login sessions with the website. You can use either the website
login or `/api/login`. Clients must retain cookies and send `X-CSRF-Token` on every
POST, PUT, and DELETE request, including login and logout. Tokens are never sent in
URLs. Fetch a token before logging in; login returns a replacement token for later
writes. Both the token and session cookie are required.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/csrf-token` | Obtain a CSRF token and session cookie; available before login |
| POST | `/api/login` | JSON `username` and `password`; returns user details and a new CSRF token |
| POST | `/api/logout` | End the session |

Example using curl from any terminal while the server is running:

```bash
curl -c cookies.txt http://127.0.0.1:5000/api/csrf-token
```

Copy the returned token into the next request, and use your chosen admin password:

```bash
curl -b cookies.txt -c cookies.txt \
  -H 'Content-Type: application/json' \
  -H 'X-CSRF-Token: TOKEN_FROM_FIRST_RESPONSE' \
  -d '{"username":"admin","password":"YOUR_ADMIN_PASSWORD"}' \
  http://127.0.0.1:5000/api/login

curl -b cookies.txt http://127.0.0.1:5000/api/examinations
```

Use the new `csrf_token` returned by login for subsequent writes:

```bash
curl -b cookies.txt \
  -X POST \
  -H 'Content-Type: application/json' \
  -H 'X-CSRF-Token: TOKEN_FROM_LOGIN_RESPONSE' \
  -d '{"course_id":1,"name":"API Viva","exam_type":"Viva","duration_minutes":30,"max_marks":100}' \
  http://127.0.0.1:5000/api/examinations
```

Cookie files contain session credentials; leave them out of Git and submission ZIPs.
For Postman, use its cookie jar, set `Content-Type: application/json`, and copy the
CSRF token into the `X-CSRF-Token` request header.

## Resource endpoints

`id` always refers to the resource ID. Examiner endpoints use the **user ID**, not
the examiner profile ID. PUT updates the supplied fields and preserves omitted
fields. Unknown fields and attempts to change IDs, roles, seat counts, or other
protected fields are rejected.

| Resource | GET collection and item | POST collection | PUT item | DELETE item |
| --- | --- | --- | --- | --- |
| Examinations | `/api/examinations`, `/api/examinations/<id>` | Admin creates a Draft examination | Admin edits examination fields or changes status | Admin deletes an unused examination |
| Examiners | `/api/examiners`, `/api/examiners/<id>` | Admin creates an approved examiner | Admin edits/approves/deactivates; examiner edits own profile | Admin deactivates the examiner |
| Students | `/api/students`, `/api/students/<id>` | Admin creates a student | Admin or the student edits profile; Admin can set `is_active` | Admin deactivates the student |
| Slots | `/api/slots`, `/api/slots/<id>` | Approved examiner creates a slot | Assigned examiner edits an eligible slot | Assigned examiner removes an eligible unused slot |
| Bookings | `/api/bookings`, `/api/bookings/<id>` | Student books `slot_id` | Admin reschedules using the new `slot_id` | Student cancels before the deadline |

Deleting users deactivates them, and deleting bookings cancels them. These actions
retain historical records. Deleting eligible examinations or unused slots returns
204 with an empty body. Other successful changes return the updated resource.

Additional operations:

| Method | Endpoint | JSON body | Permission |
| --- | --- | --- | --- |
| PUT | `/api/slots/<id>/examiner` | `{"examiner_id":4}` | Admin; new examiner must be active and approved |
| POST | `/api/bookings/<id>/evaluation` | `{"marks_obtained":80,"remarks":"Good explanation"}` | Assigned examiner; direct marks when no rubrics exist |
| POST | `/api/bookings/<id>/evaluation` | `{"scores":{"1":15,"2":8},"remarks":"Good explanation"}` | Assigned examiner; keys are this examination's rubric IDs |

## Fields and filters

- Examination creation requires `course_id`, `name`, `exam_type`,
  `duration_minutes`, and `max_marks`. It accepts `slot_creation_start`,
  `slot_creation_end`, `booking_start`, and `booking_end`. New examinations must be
  Draft. Editing also accepts `status`, following the same status transitions as the
  website. Completion requires every outstanding booking to be evaluated or cancelled.
- User creation requires `username`, `email`, and `password` (6–128 characters).
  Examiner profiles also accept `full_name`, `department`, and `contact`. Admin can
  set examiner `status` to `approved` or `deactivated`. Role and password hashes are
  never accepted as profile updates. Passwords and hashes are never returned.
- Slot creation requires `examination_id`, `date`, `start_time`, `end_time`, and
  `max_capacity`. Slot updates accept only date, times, and capacity. Ownership,
  timing, overlap, duration, booking, and history restrictions match the website.
- IDs, durations, and capacities must be positive JSON integers, not strings or
  booleans. Marks and scores must be finite JSON numbers within their allowed limits.
- Date/time fields use UTC. Examination timelines accept ISO date/time values such
  as `2027-01-01T10:00:00Z`; offsets are converted to UTC and stored to minute
  precision. Use `YYYY-MM-DD` for slot dates and `HH:MM` for slot times. Set a
  timeline field to `null` to clear it; starts and ends must be configured together.
- Examinations can be filtered using `q` (examination name), `course_id`, `status`,
  and `exam_type`. Slots accept `examination_id`; bookings accept `examination_id`
  and `status`.

## Visibility and responses

Admin can read all five resource types. Students see their own profile and bookings,
non-Draft examinations in active courses, and future available slots with active,
approved examiners. Examiners see their own profile and slots, their booked students
and bookings, plus assigned examinations and examinations open for slot creation.
Student booking responses include the current slot details, including when that slot
has become Full. Unpublished marks, remarks, and evaluation data are omitted from
all student API responses. Published evaluations retain their original maximum,
examiner, completion time, and rubric scores.

Successful reads and updates use `{"data": ...}`. Collections return an array;
individual resources return an object. POST creation returns 201. Login also returns
`csrf_token`. Errors use `{"error":{"code":400,"message":"..."}}`:

- 400: invalid JSON, validation failure, protected fields, or missing/invalid CSRF token.
- 401: authentication required or incorrect login credentials.
- 403: wrong role, missing examiner approval, or forbidden mutation.
- 404: resource missing or outside the caller's visible records.
- 405: unsupported HTTP method.
- 409: duplicate booking, full/closed slot, expired deadline, linked records, or another business conflict.
- 415: a JSON request body was required but the content type was not JSON.

The API and HTML pages call the same booking, cancellation, rescheduling,
reassignment, and evaluation operations. Capacity changes and history entries commit
in one transaction, including when a website request and API request compete for the
same seat. CSRF validation runs before API permission checks on write requests.

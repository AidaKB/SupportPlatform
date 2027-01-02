# FF360 Support

Backend for the FieldFlow360 support portal. Days 1 through 9 are implemented so far: sign-in and invitations, distributors and teams, business hours and customer assignment, the Help popup, ticket and chat core, board and transfer, numbers and calls, FieldFlow360 integrated phone, unmatched calls, agent calendars, and meeting booking.

Roles are fixed: `ff360_admin`, `ff360_agent`, `distributor_admin`, `distributor_agent`. Each distributor sees only its own data. FieldFlow360 is not a distributor. When a ticket owner is `null`, FieldFlow360 owns that ticket.

## Local run

Python 3.12, Django REST Framework, and PostgreSQL. Open Docker Desktop and run these commands from the project folder.

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) {
    .\.venv\Scripts\python.exe -c "from pathlib import Path; import secrets; example = Path('.env.example').read_text(); Path('.env').write_text(example.replace('POSTGRES_PASSWORD=', 'POSTGRES_PASSWORD=' + secrets.token_urlsafe(32)))"
}
docker compose up -d --wait postgres redis
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py test
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

In production `DEBUG` is off and `runserver` does not start the scheduler loop. Keep this command running beside the web process:

```powershell
.\.venv\Scripts\python.exe manage.py run_scheduler
```

For one manual pass: `.\.venv\Scripts\python.exe manage.py run_scheduler --once`

PostgreSQL 17 starts on `127.0.0.1:5433`. The default database name is `ff360_support`. `POSTGRES_*` values can be changed in `.env`. The database user must be able to create Django's test database.

In `DEBUG`, Swagger is at `http://127.0.0.1:8000/api/docs/`. Redis on `127.0.0.1:6379` carries live chat messages between the popup and the agent page. If `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are set in `.env`, email is sent with Amazon SES. Otherwise the email text is printed in the `runserver` terminal. Customer replies use `FF360_INBOUND_EMAIL` and `FF360_EMAIL_DOMAIN`. Ticket mail sets Reply-To to `local+<ticket token>@domain`. AWS SES inbound should post to `POST /api/email/inbound/`. Set `FF360_INBOUND_SECRET` and send it in the `X-Inbound-Secret` header. In `DEBUG`, `POST /api/email/inbound/` with `to` and `text` is enough for a local test. Link origin is set with `FF360_PORTAL_ORIGIN` and defaults to `http://127.0.0.1:8000`. Ticket files are stored under `media/`.

For a local admin:

```powershell
.\.venv\Scripts\python.exe manage.py create_test_admin
```

This command works only in `DEBUG` and creates the account `admin03@example.test`. If that email already exists, it is not created again.

## Staff sessions

Portal routes use a session cookie. Call `GET /api/auth/csrf/` and send the `csrf_token` value in the `X-CSRFToken` header on `POST`, `PATCH`, and `DELETE` requests. After login, the CSRF token changes. Swagger reads this header from the current cookie.

| Method and path | Purpose |
|---|---|
| `GET /api/auth/csrf/` | Create a CSRF token |
| `POST /api/auth/login/` | `email`, `password`, and optional `next` for an internal path |
| `GET /api/auth/me/` | Account and role of the current session |
| `POST /api/auth/logout/` | Sign out and mark Offline |
| `POST /api/auth/invitations/` | Invite with `email`, `role`, and optional `full_name`. An FF360 admin sends `distributor_id` for a distributor |
| `POST /api/auth/invitations/<id>/resend/` | New link; the previous link is revoked |
| `GET /api/auth/setup/<token>/` | Fixed email and initial name from the invitation |
| `POST /api/auth/setup/<token>/` | `full_name`, `password`, `repeat_password` |
| `POST /api/auth/password/forgot/` | Reset request; the reply is the same for known and unknown emails |
| `GET /api/auth/password/reset/<id>/<token>/` | Check the reset link |
| `POST /api/auth/password/reset/<id>/<token>/` | New password and sign-in |
| `POST /api/auth/password/change/` | `current_password`, `password`, `repeat_password` |

The password must be at least 8 characters and include a letter and a number. After 5 failed sign-ins, that email is locked for 15 minutes. An invitation is valid for 7 days. A reset link lasts 1 hour. An idle session ends after 12 hours.

## Distributors and teams

All of these routes are under `/api/` and need a staff session.

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/distributors/` | FF360 admin | Company list |
| `POST /api/distributors/` | FF360 admin | Create a company and invite the owner in one step. `name`, `time_zone`, `owner_full_name`, `owner_email` |
| `GET /api/distributors/<id>/` | FF360 admin | Company details |
| `PATCH /api/distributors/<id>/` | FF360 admin | Name, address, phone, time zone, and hours |
| `PATCH /api/distributors/<id>/status/` | FF360 admin | `{"is_active": false}` closes the company |
| `GET /api/distributors/<id>/tickets/` | FF360 admin | Tickets that started with that company |
| `GET /api/team/` | Any staff member | Own team |
| `GET /api/distributors/<id>/team/` | FF360 admin or members of that company | That company's team |
| `PATCH /api/team/members/<id>/` | Admin of that team | `role`, `is_active`, or `booking_enabled` |
| `PATCH /api/team/invitations/<id>/` | Admin of that team | Change a pending invitation |
| `PATCH /api/distributors/<id>/team/members/<id>/` | FF360 admin or that company's admin | Same member change |
| `PATCH /api/distributors/<id>/team/invitations/<id>/` | FF360 admin or that company's admin | Same invitation change |

Sample company create:

```json
{
  "name": "Prairie QA",
  "time_zone": "America/Chicago",
  "owner_full_name": "Tom Hayes",
  "owner_email": "tom.qa@example.test"
}
```

A new company's default hours are Monday to Friday `07:00` to `17:00`. The weekend is empty. `booking_enabled` alone does not make someone bookable; a calendar must also be connected.

## Business hours

Use `/api/hours/` for the signed-in user's own company. Use `/api/fieldflow360/hours/` for FieldFlow360, and `/api/distributors/<id>/hours/` for a specific company.

| Method | Purpose |
|---|---|
| `GET` | Schedule, closed days, and open or closed status. `customer_time_zone` is optional |
| `PATCH` | `open_24_7`, `time_zone`, or `opening_hours`. All seven days `mon` through `sun` are required |
| `POST .../copy/` | `{"from_day":"mon","to_days":["tue","wed"]}` |
| `POST .../closed-days/` | `{"date":"2026-12-25","reason":"Christmas"}` |
| `DELETE .../closed-days/<id>/` | Delete that closed day |

A distributor admin changes that company's hours. An agent can only read them. Only an FF360 admin changes FieldFlow360 hours, and the default is always open. Turning `open_24_7` off restores the previous schedule. Overlapping ranges, and a range whose end is before its start, are rejected.

## Customers

CMS and Tile Design organizations are stored locally for now. The live host contract is not defined yet.

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/customers/` | Authorized staff | List. Filters: `search`, `distributor`, `product`, `no_distributor`, `page`, `page_size` |
| `GET /api/customers/<id>/` | Authorized staff | One organization |
| `PATCH /api/customers/<id>/` | FF360 admin | `{"distributor_id": 4}` or `null` |
| `POST /api/customers/assign/` | FF360 admin | `customer_ids` and `distributor_id` |
| `POST /api/customers/` | FF360 admin, `DEBUG` only | Create a local organization for testing |

A distributor and its agents see only their own organizations and cannot change assignment. Changing the distributor does not move ownership of earlier tickets.

## Help

The customer does not sign in to the staff portal. Help requests need the `X-Help-Token` header. This token is not the final CMS contract; an FF360 admin creates it for local testing.

| Method and path | Purpose |
|---|---|
| `GET /api/help/fallback/` | FieldFlow360 phone and email if the popup does not load within 8 seconds. No sign-in required |
| `GET /api/help/` | First popup page: person, cards, open or closed status, continue conversation |
| `GET /api/help/how/?side=distributor` | Contact methods. `side` is `distributor` or `ff360` |
| `PATCH /api/help/default/` | `side` and `save_for_organization`. When the box is checked, this is the organization default |
| `DELETE /api/help/default/` | Remove the organization default |
| `GET /api/help/conversations/` | That person's conversations |
| `GET /api/help/conversations/<id>/` | One conversation with messages |
| `POST /api/help/conversations/` | Start a chat. `side` and `body` |
| `POST /api/help/conversations/<id>/messages/` | Continue the chat. Optional `client_id` prevents duplicate offline messages |
| `POST /api/help/conversations/<id>/rating/` | `{"rating":"yes"}` or `no` after the ticket is solved |
| `POST /api/help/conversations/<id>/popup/` | `{"open": false}` to close the popup |
| `GET /api/help/files/<id>/` | Download that customer's file |
| `POST /api/help/debug/people/` | Create a local person. FF360 admin and `DEBUG` only |
| `POST /api/help/debug/session/` | `{"person_external_id":"sam"}` and receive `help_token` |
| `POST /api/help/debug/tickets/` | Create a sample ticket for history |

The Help default belongs to the customer organization, not the distributor. If the distributor is inactive, the popup goes straight to FieldFlow360. A colleague in the same organization cannot see another person's conversations.

## Tickets and chat

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/tickets/<id>/` | Authorized side | Ticket page, timeline, and customer card |
| `PATCH /api/tickets/<id>/` | Authorized writer | `status` or `assignee_id` |
| `POST /api/tickets/<id>/messages/` | Authorized writer | `body`. With `"internal": true` it is an internal note |
| `GET /api/tickets/files/<id>/` | Authorized side | Download a file |
| `GET /api/saved-replies/` | Staff of that side | Saved replies |
| `POST /api/saved-replies/` | Admin of that side | `title` and `body` |
| `POST /api/tickets/debug/email/` | FF360 admin, `DEBUG` only | Inbound email reply with `token` and `body` |
| `POST /api/email/inbound/` | AWS SES or local test | Customer reply. Use `to` with the plus token, or `token`, and `text` |

The agent's first reply sets the ticket to `open` and makes that agent the owner. Internal notes are not shown in the customer popup. Allowed files are images, PDF, video, and zip, and each file can be at most 25 MB.

Statuses: `new`, `open`, `waiting`, `solved`, `closed`. In a real run, three days with no reply in waiting closes the ticket and emails the customer. `runserver` checks due tickets every minute: it closes overdue waiting tickets and emails the customer, and if the popup has been closed for five minutes it emails the agent's reply. The same work can be run with `manage.py close_waiting_tickets`. A customer reply within 7 days after Solved reopens the same ticket. After that, a new message creates a new ticket.

An FF360 admin can see a company's tickets, but a ticket owned by a distributor is read-only. An FF360 agent sees tickets opened with FieldFlow360.

## Integrated phone and meetings

In-portal calling is only for FieldFlow360. To test without a phone service, in `DEBUG` an FF360 admin can create an incoming call with `POST /api/fieldflow360/calls/debug/incoming/`. Real Google connection uses `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Real Outlook connection uses `OUTLOOK_CLIENT_ID` and `OUTLOOK_CLIENT_SECRET`. If `account_email` is sent, `DEBUG` still connects a test calendar.

Meeting invite, join, Meet now, Schedule, change, and cancel are built. The meeting room keeps people, lobby, screen share, drawing, chat, and recording state in the backend. Video, audio, and screen share run on LiveKit. After join, the client uses the `video` object, or `GET /api/meetings/<id>/video/` and `GET /api/help/meetings/<id>/video/`, to connect to LiveKit. Recording uses LiveKit Egress and also stores the drawing list. Set `FF360_MEETING_RECORDING_ENABLED=0` to turn recording off. The transcript is written from the LiveKit webhook or, in `DEBUG`, from `POST /api/meetings/<id>/debug/video/`. For a local LiveKit server run `docker compose up -d livekit` and set `LIVEKIT_API_KEY=devkey` and `LIVEKIT_API_SECRET=secret`. Without those keys, `DEBUG` still returns a local test token so the APIs can be checked.

`GET /api/board/closed/` returns closed tickets with `page`, `page_size`, and the same list filters. Each sign-in makes the staff member Available, and `POST /api/auth/presence/` changes that by hand. A meeting link is valid from 10 minutes before the start until 5 hours after the start (`closes_at`), unless the meeting ends earlier.

FieldFlow360's phone service is QUO (API version `2026-03-30`). Put the key in `QUO_API_KEY` in `.env` and run `python manage.py quo_setup_webhook https://<domain>`. This command registers the webhook only for the FF360 number and stores the signing secret in `QUO_WEBHOOK_SECRET`. Then restart the server and connect the phone.

`POST /api/fieldflow360/phone/quo/` checks the QUO signature and writes incoming and outgoing calls, missed calls, voicemail, recording, transcript, and summary onto the call record. The agent is identified by the QUO user email. Audio files are stored in `media/recordings/quo/` and played from `GET /api/fieldflow360/calls/<id>/recordings/<recording_id>/`. Answering, ending, and placing a call happen in the QUO app, because the public QUO API does not provide those actions. In `DEBUG`, `python manage.py quo_sample_call` (with `--voicemail` for voicemail) creates one signed sample call.

The public route `POST /api/fieldflow360/phone/events/` also accepts `incoming`, `answered`, `ended`, `voicemail`, and `media` events and requires `FF360_PHONE_WEBHOOK_SECRET` in the `X-Phone-Secret` header. Outside `DEBUG`, connecting the phone is refused without `QUO_WEBHOOK_SECRET` or this value.

## Organization history and data retention

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/customers/<id>/history/` | Authorized staff | Counts and tabs for tickets, calls, meetings, and people, only within that staff member's access |
| `GET /api/customers/<id>/people/<person_id>/delete-data/` | FF360 admin | Delete confirmation text and open-ticket warning |
| `POST /api/customers/<id>/people/<person_id>/delete-data/` | FF360 admin | `{"confirm": true}` permanently deletes all data for that person |
| `GET /api/retention/` | FF360 admin | Data retention rules |
| `POST /api/retention/debug/run/` | FF360 admin, `DEBUG` only | Run retention cleanup immediately |

Call recordings, meeting recordings, and voicemail are deleted after two years; transcripts and summaries stay. A `Not a customer` call is deleted after 30 days. In `DEBUG`, the `runserver` loop checks this work. In production, `manage.py run_scheduler` must run separately and clean due items every `FF360_SCHEDULER_SECONDS` seconds, default 60. A manual run is also possible with `manage.py apply_retention` or `manage.py run_scheduler --once`.

## What is not built yet

The real CMS and Tile Design identity contract is not in this version. Phone uses QUO. Video uses LiveKit. `debug` routes are for local testing only. Sample local data: `python manage.py seed_video_email_test`.

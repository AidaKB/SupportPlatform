from django.conf import settings
from django.db import connection

SCHEDULER_LOCK = 36012012


def run_due_jobs():
    """Run retention cleanup and the other due support jobs. Skip if another process holds the lock."""
    if not _acquire_lock():
        return None
    try:
        from .board_services import email_unanswered_tickets, mark_closed_portals
        from .meeting_invite import send_due_reminders
        from .retention_services import apply_retention
        from .ticket_services import run_due_ticket_mail

        retention = apply_retention()
        run_due_ticket_mail()
        mark_closed_portals()
        email_unanswered_tickets()
        send_due_reminders()
        return retention
    finally:
        _release_lock()


def watch_due_jobs():
    import sys
    import time

    from django.db import close_old_connections

    while True:
        close_old_connections()
        try:
            run_due_jobs()
        except Exception as error:
            print(f"Scheduled job check failed: {error}", file=sys.stderr)
        time.sleep(settings.SCHEDULER_SECONDS)


def _acquire_lock():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [SCHEDULER_LOCK])
        return bool(cursor.fetchone()[0])


def _release_lock():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", [SCHEDULER_LOCK])

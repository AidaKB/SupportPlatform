from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import (
    CallLog, CustomerOrganization, CustomerPerson, Meeting, MeetingPerson, MeetingRecording,
    PhoneCall, PhoneRecording, RememberedNumber, Role, Ticket, TicketEntry, TicketFile,
)

RECORDING_YEARS = 2
RECORDING_DELETED = "recording deleted after 2 years"
OPEN = (Ticket.Status.NEW, Ticket.Status.OPEN, Ticket.Status.WAITING)


def require_ff360_admin(actor):
    if actor.role != Role.FF360_ADMIN:
        raise PermissionDenied()


def retention_policy(actor):
    require_ff360_admin(actor)
    return {"rules": [
        {"what": "tickets, messages, notes, transcripts, summaries", "kept": "as long as the organization exists"},
        {"what": "call and meeting recordings, voicemails", "kept": "2 years, then deleted"},
        {"what": "unmatched calls marked 'Not a customer'", "kept": "30 days, then deleted with their recording"},
    ]}


def recording_text(item):
    if item.recording_deleted_at:
        return RECORDING_DELETED
    return item.recording


def recording_cutoff(now=None):
    now = now or timezone.now()
    try:
        return now.replace(year=now.year - RECORDING_YEARS)
    except ValueError:
        return now.replace(year=now.year - RECORDING_YEARS, day=28)


def stored_recording(reference):
    """Map a recording reference to a file under media/recordings/. Other references are placeholders."""
    name = (reference or "").strip()
    if name.startswith(settings.MEDIA_URL):
        name = name[len(settings.MEDIA_URL):]
    if not name.startswith("recordings/") or ".." in name.split("/"):
        return ""
    return name


def call_files(calls):
    names = list(calls.values_list("recording", flat=True))
    names += PhoneRecording.objects.filter(call__in=calls).values_list("file", flat=True)
    return list(dict.fromkeys(stored_recording(name) for name in names))


def delete_stored_files(names):
    names = [name for name in names if name]

    def remove():
        for name in names:
            try:
                default_storage.delete(name)
            except (OSError, SuspiciousFileOperation):
                continue

    if names:
        transaction.on_commit(remove)


@transaction.atomic
def expire_recordings(ticket_ids=None):
    now = timezone.now()
    cutoff = recording_cutoff(now)
    calls = PhoneCall.objects.filter(started_at__lte=cutoff, recording_deleted_at__isnull=True).filter(
        ~Q(recording="") | Q(status__in=(PhoneCall.Status.ENDED, PhoneCall.Status.VOICEMAIL)),
    )
    meetings = MeetingRecording.objects.filter(started_at__lte=cutoff, recording_deleted_at__isnull=True)
    if ticket_ids is not None:
        calls = calls.filter(ticket_id__in=ticket_ids)
        meetings = meetings.filter(meeting__ticket_id__in=ticket_ids)
    files = call_files(calls)
    files += [stored_recording(name) for name in meetings.values_list("recording", flat=True)]
    PhoneRecording.objects.filter(call__in=calls).delete()
    call_count = calls.update(recording="", recording_deleted_at=now)
    meeting_count = meetings.update(recording="", recording_deleted_at=now)
    delete_stored_files(files)
    return call_count, meeting_count


def apply_retention():
    from .phone_services import purge_hidden_calls
    from .quo_services import purge_deliveries
    purge_deliveries()
    hidden = purge_hidden_calls()
    calls, meetings = expire_recordings()
    return {
        "call_recordings_deleted": calls,
        "meeting_recordings_deleted": meetings,
        "not_a_customer_calls_deleted": hidden,
    }


def person_or_404(actor, customer_id, person_id):
    require_ff360_admin(actor)
    person = get_object_or_404(CustomerPerson.objects.select_related("organization"), pk=person_id)
    if person.organization_id != customer_id and not person.tickets.filter(customer_id=customer_id).exists():
        from rest_framework.exceptions import NotFound
        raise NotFound()
    return person


def person_data(person):
    tickets = Ticket.objects.filter(person=person)
    calls = PhoneCall.objects.filter(Q(person=person) | Q(ticket__person=person))
    meetings = Meeting.objects.filter(Q(person=person) | Q(ticket__person=person))
    return tickets, calls, meetings


def delete_preview(person):
    tickets, calls, meetings = person_data(person)
    open_count = tickets.filter(status__in=OPEN).count()
    question = f"Delete all tickets, calls and recordings of {person.name}?"
    warning = ""
    if open_count == 1:
        warning = f"{person.name} has 1 open ticket. It will be deleted too."
    elif open_count:
        warning = f"{person.name} has {open_count} open tickets. They will be deleted too."
    recordings = calls.exclude(recording="").count() + MeetingRecording.objects.filter(
        meeting__in=meetings,
    ).exclude(recording="").count()
    return {
        "person_id": person.pk,
        "name": person.name,
        "question": question,
        "warning": warning,
        "open_tickets": open_count,
        "tickets": tickets.count(),
        "calls": calls.count() + CallLog.objects.filter(ticket__person=person).count(),
        "meetings": meetings.count(),
        "recordings": recordings,
    }


def remove_calendar_events(meetings):
    from .meeting_services import account_for, delete_calendar_meeting
    for meeting in meetings:
        if not meeting.calendar_event_id:
            continue
        account = account_for(meeting.agent)
        if account is None or not account.connected or not account.refresh_token:
            raise ValidationError({
                "calendar": f"Reconnect {meeting.agent.full_name}'s calendar to remove this meeting from it.",
            })
        delete_calendar_meeting(meeting)
        Meeting.objects.filter(pk=meeting.pk).update(calendar_event_id="")


def delete_person_data(actor, customer_id, person_id, confirm):
    person = person_or_404(actor, customer_id, person_id)
    preview = delete_preview(person)
    if confirm is not True:
        raise ValidationError({"confirm": " ".join(part for part in (preview["question"], preview["warning"]) if part)})
    _, _, meetings = person_data(person)
    remove_calendar_events(list(meetings.select_related("agent", "person", "ticket")))
    with transaction.atomic():
        person = get_object_or_404(CustomerPerson.objects.select_for_update(), pk=person.pk)
        preview = delete_preview(person)
        tickets, calls, meetings = person_data(person)
        ticket_rows = list(tickets.select_for_update())
        ticket_ids = [ticket.pk for ticket in ticket_rows]
        call_entry_ids = list(calls.exclude(entry__isnull=True).values_list("entry_id", flat=True))
        entries = TicketEntry.objects.filter(
            Q(ticket_id__in=ticket_ids) | Q(author_person=person) | Q(pk__in=call_entry_ids),
        )
        files = list(TicketFile.objects.filter(entry__in=entries).values_list("file", flat=True))
        files += call_files(calls)
        files += [
            stored_recording(name)
            for name in MeetingRecording.objects.filter(meeting__in=meetings).values_list("recording", flat=True)
        ]
        from .chat_live import publish_board
        for ticket in ticket_rows:
            publish_board(ticket)
        calls.delete()
        meetings.delete()
        MeetingPerson.objects.filter(
            Q(person=person) | Q(user__isnull=True, person__isnull=True, email__iexact=person.email),
        ).delete()
        entries.delete()
        Ticket.objects.filter(pk__in=ticket_ids).delete()
        RememberedNumber.objects.filter(person=person).delete()
        CustomerOrganization.objects.filter(
            pk=person.organization_id, default_set_by_name=person.name,
        ).update(default_set_by_name="")
        person.delete()
        delete_stored_files(files)
    return {
        "deleted": True,
        "tickets": preview["tickets"],
        "calls": preview["calls"],
        "meetings": preview["meetings"],
        "recordings": preview["recordings"],
    }

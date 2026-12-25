from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .hours_serializers import WEEKDAYS, validate_opening_hours
from .models import ClosedDay, Distributor, FieldFlow360Hours, Role

DAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def hours_scope(actor, distributor_id, write=False, *, ff360=False):
    if ff360 or (distributor_id is None and not actor.distributor_id):
        if actor.role not in (Role.FF360_ADMIN, Role.FF360_AGENT):
            raise PermissionDenied()
        if write and actor.role != Role.FF360_ADMIN:
            raise PermissionDenied()
        return None
    if distributor_id is None:
        distributor_id = actor.distributor_id
    company = get_object_or_404(Distributor, pk=distributor_id)
    if actor.role != Role.FF360_ADMIN and actor.distributor_id != company.pk:
        raise PermissionDenied()
    if write and actor.role not in (Role.FF360_ADMIN, Role.DISTRIBUTOR_ADMIN):
        raise PermissionDenied()
    return company.pk


def schedule_for(distributor_id):
    if distributor_id is None:
        return FieldFlow360Hours.load()
    return get_object_or_404(Distributor, pk=distributor_id)


def closed_days_for(distributor_id):
    return ClosedDay.objects.filter(distributor_id=distributor_id).order_by("date")


def hours_payload(distributor_id, customer_time_zone=None):
    schedule = schedule_for(distributor_id)
    closed = list(closed_days_for(distributor_id))
    return {
        "open_24_7": schedule.open_24_7,
        "time_zone": schedule.time_zone,
        "opening_hours": schedule.opening_hours,
        "usual_reply_time": schedule.usual_reply_time,
        "closed_days": closed,
        "status": hours_status(schedule, closed, customer_time_zone),
    }


@transaction.atomic
def save_hours(distributor_id, data):
    schedule = schedule_for(distributor_id)
    if distributor_id is not None:
        schedule = Distributor.objects.select_for_update().get(pk=distributor_id)
    else:
        FieldFlow360Hours.load()
        schedule = FieldFlow360Hours.objects.select_for_update().get(pk=1)
    if "opening_hours" in data:
        schedule.opening_hours = data["opening_hours"]
    if "time_zone" in data:
        schedule.time_zone = data["time_zone"]
    if "usual_reply_time" in data:
        schedule.usual_reply_time = data["usual_reply_time"]
    if "open_24_7" in data:
        # Days stay stored while 24/7 is on, so turning it off restores the previous week.
        schedule.open_24_7 = data["open_24_7"]
    if not schedule.time_zone:
        raise ValidationError({"time_zone": "Choose a valid time zone."})
    schedule.save()
    return schedule


@transaction.atomic
def copy_hours(distributor_id, from_day, to_days):
    schedule = schedule_for(distributor_id)
    hours = {day: [list(pair) for pair in periods] for day, periods in schedule.opening_hours.items()}
    source = [list(pair) for pair in hours[from_day]]
    for day in to_days:
        hours[day] = [list(pair) for pair in source]
    schedule.opening_hours = validate_opening_hours(hours)
    schedule.save(update_fields=["opening_hours"])
    return schedule


@transaction.atomic
def add_closed_day(distributor_id, date, reason):
    try:
        day = ClosedDay.objects.create(distributor_id=distributor_id, date=date, reason=reason)
    except IntegrityError as error:
        raise ValidationError({"date": "This closed day is already saved."}) from error
    from .meeting_services import warn_closed_day_meetings
    warn_closed_day_meetings(distributor_id, date)
    return day


def delete_closed_day(distributor_id, pk):
    deleted, _ = ClosedDay.objects.filter(pk=pk, distributor_id=distributor_id).delete()
    if not deleted:
        from rest_framework.exceptions import NotFound
        raise NotFound()


def parse_clock(value):
    if value == "24:00":
        return time(23, 59, 59)
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour, minute)


def clock_label(value):
    if value == "24:00":
        return "24:00"
    hour, minute = value.split(":")
    return f"{int(hour)}:{minute}"


def current_time():
    return timezone.now()


def localize(moment, zone_name):
    zone = ZoneInfo(zone_name or "UTC")
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, timezone.utc)
    return moment.astimezone(zone)


def day_intervals(schedule, weekday):
    if schedule.open_24_7:
        return [["00:00", "24:00"]]
    return schedule.opening_hours.get(WEEKDAYS[weekday], [])


def is_open_at(schedule, closed_dates, local_dt):
    if local_dt.date() in closed_dates:
        return False
    current = local_dt.strftime("%H:%M")
    return any(start <= current < end or (end == "24:00" and start <= current)
               for start, end in day_intervals(schedule, local_dt.weekday()))


def next_opening(schedule, closed_dates, local_dt):
    for offset in range(0, 8):
        day = local_dt.date() + timedelta(days=offset)
        if day in closed_dates:
            continue
        for start, _end in day_intervals(schedule, day.weekday()):
            opens = datetime.combine(day, parse_clock(start), tzinfo=local_dt.tzinfo)
            if opens > local_dt:
                return opens
    return None


def hours_status(schedule, closed_days, customer_time_zone=None, at=None):
    side_now = localize(at or current_time(), schedule.time_zone)
    closed_dates = {item.date for item in closed_days}
    open_now = is_open_at(schedule, closed_dates, side_now)
    display_zone = customer_time_zone or schedule.time_zone or "UTC"
    next_open = None if open_now else next_opening(schedule, closed_dates, side_now)
    next_label = None
    if next_open:
        shown = next_open.astimezone(ZoneInfo(display_zone))
        clock = clock_label(shown.strftime("%H:%M"))
        if shown.date() == side_now.astimezone(ZoneInfo(display_zone)).date():
            next_label = f"today {clock}"
        else:
            next_label = f"{DAY_LABELS[shown.weekday()]} {clock}"
    if open_now and schedule.open_24_7 and side_now.date() not in closed_dates:
        label = "Open 24/7"
    elif open_now:
        label = "Open now"
    elif next_label:
        label = f"Closed · opens {next_label}"
    else:
        label = "Closed"
    return {
        "is_open": open_now,
        "label": label,
        "next_opens_at": next_label,
        "time_zone": schedule.time_zone,
        "customer_time_zone": customer_time_zone,
    }

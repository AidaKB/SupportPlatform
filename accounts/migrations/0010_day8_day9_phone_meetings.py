from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone

import accounts.models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_day7_phone_calls"),
    ]

    operations = [
        migrations.AddField(
            model_name="ticket",
            name="call_alert",
            field=models.CharField(blank=True, max_length=16),
        ),
        migrations.AddField(
            model_name="ticket",
            name="call_alert_text",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.CreateModel(
            name="RememberedNumber",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("digits", models.CharField(max_length=32, unique=True)),
                ("phone", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("person", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="remembered_numbers", to="accounts.customerperson")),
            ],
        ),
        migrations.CreateModel(
            name="PhoneCall",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("direction", models.CharField(max_length=16)),
                ("from_number", models.CharField(blank=True, max_length=64)),
                ("status", models.CharField(choices=[("ringing", "Ringing"), ("answered", "Answered"), ("ended", "Ended"), ("voicemail", "Voicemail"), ("missed", "Missed"), ("busy", "Busy"), ("closed", "Closed")], default="ringing", max_length=16)),
                ("unmatched", models.BooleanField(default=False)),
                ("hidden", models.BooleanField(default=False)),
                ("hidden_at", models.DateTimeField(blank=True, null=True)),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("ring_until", models.DateTimeField(blank=True, null=True)),
                ("answered_at", models.DateTimeField(blank=True, null=True)),
                ("ended_at", models.DateTimeField(blank=True, null=True)),
                ("length_seconds", models.PositiveIntegerField(blank=True, null=True)),
                ("notes", models.TextField(blank=True)),
                ("result", models.CharField(blank=True, max_length=16)),
                ("recording", models.CharField(blank=True, max_length=255)),
                ("transcript", models.TextField(blank=True)),
                ("summary", models.TextField(blank=True)),
                ("summary_ready_at", models.DateTimeField(blank=True, null=True)),
                ("declined_by", models.JSONField(default=list)),
                ("agent", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="phone_calls", to="accounts.user")),
                ("entry", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="phone_call", to="accounts.ticketentry")),
                ("person", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="accounts.customerperson")),
                ("ticket", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="phone_calls", to="accounts.ticket")),
            ],
            options={"ordering": ["-started_at", "-id"]},
        ),
        migrations.CreateModel(
            name="CalendarAccount",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("provider", models.CharField(choices=[("google", "Google"), ("outlook", "Outlook")], max_length=10)),
                ("account_email", models.EmailField(max_length=254)),
                ("connected", models.BooleanField(default=True)),
                ("warning", models.CharField(blank=True, max_length=255)),
                ("checked_at", models.DateTimeField(blank=True, null=True)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="calendar_account", to="accounts.user")),
            ],
        ),
        migrations.CreateModel(
            name="CalendarBusy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("starts_at", models.DateTimeField()),
                ("ends_at", models.DateTimeField()),
                ("all_day", models.BooleanField(default=False)),
                ("busy", models.BooleanField(default=True)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="calendar_busy", to="accounts.user")),
            ],
        ),
        migrations.CreateModel(
            name="MeetingProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("use_team_hours", models.BooleanField(default=True)),
                ("meeting_hours", models.JSONField(default=accounts.models.standard_hours)),
                ("length_minutes", models.PositiveIntegerField(default=30)),
                ("gap_minutes", models.PositiveIntegerField(default=10)),
                ("earliest_hours", models.PositiveIntegerField(default=2)),
                ("furthest_days", models.PositiveIntegerField(default=14)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="meeting_profile", to="accounts.user")),
            ],
        ),
        migrations.CreateModel(
            name="Meeting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("side", models.CharField(max_length=16)),
                ("starts_at", models.DateTimeField()),
                ("ends_at", models.DateTimeField()),
                ("about", models.TextField()),
                ("invite_email", models.EmailField(max_length=254)),
                ("status", models.CharField(default="booked", max_length=16)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("agent", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="meetings", to="accounts.user")),
                ("person", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="meetings", to="accounts.customerperson")),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="meetings", to="accounts.ticket")),
            ],
            options={"ordering": ["starts_at", "id"]},
        ),
    ]

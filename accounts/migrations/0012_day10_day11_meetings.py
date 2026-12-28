from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0011_google_calendar_tokens"),
    ]

    operations = [
        migrations.AddField(
            model_name="meetingprofile",
            name="record_every_meeting",
            field=models.BooleanField(default=True),
        ),
        migrations.AddField(model_name="meeting", name="kind", field=models.CharField(default="booked", max_length=16)),
        migrations.AddField(model_name="meeting", name="join_token", field=models.CharField(blank=True, max_length=64, null=True, unique=True)),
        migrations.AddField(model_name="meeting", name="previous_join_token", field=models.CharField(blank=True, max_length=64)),
        migrations.AddField(model_name="meeting", name="cancelled_by", field=models.CharField(blank=True, max_length=255)),
        migrations.AddField(model_name="meeting", name="room_opened_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="ended_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="customer_joined_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="agent_joined_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="empty_since", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="last_drop_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="notice_shown_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="recording_active", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="meeting", name="customer_can_draw", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="meeting", name="drawing_stopped", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="meeting", name="share_mode", field=models.CharField(blank=True, max_length=16)),
        migrations.AddField(model_name="meeting", name="summary", field=models.TextField(blank=True)),
        migrations.AddField(model_name="meeting", name="screen_shared", field=models.BooleanField(default=False)),
        migrations.AddField(model_name="meeting", name="reminder_hour_sent_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="reminder_soon_sent_at", field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name="meeting", name="card_red", field=models.BooleanField(default=False)),
        migrations.AlterField(
            model_name="ticketentry",
            name="kind",
            field=models.CharField(
                choices=[
                    ("message", "Message"),
                    ("note", "Internal note"),
                    ("status", "Status change"),
                    ("transfer", "Transfer"),
                    ("call", "Call"),
                    ("meeting", "Meeting"),
                ],
                max_length=10,
            ),
        ),
        migrations.CreateModel(
            name="MeetingPerson",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=255)),
                ("email", models.EmailField(blank=True, max_length=254)),
                ("role", models.CharField(max_length=16)),
                ("status", models.CharField(default="waiting", max_length=16)),
                ("lobby_token", models.CharField(blank=True, max_length=64)),
                ("joined_at", models.DateTimeField(blank=True, null=True)),
                ("left_at", models.DateTimeField(blank=True, null=True)),
                ("meeting", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="people", to="accounts.meeting")),
                ("person", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="accounts.customerperson")),
                ("user", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="accounts.user")),
            ],
        ),
        migrations.CreateModel(
            name="MeetingDrawing",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("author_name", models.CharField(max_length=255)),
                ("tool", models.CharField(max_length=16)),
                ("color", models.CharField(max_length=16)),
                ("data", models.JSONField(default=dict)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("meeting", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="drawings", to="accounts.meeting")),
            ],
        ),
        migrations.CreateModel(
            name="MeetingChat",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("author_name", models.CharField(max_length=255)),
                ("body", models.TextField()),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("meeting", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="chats", to="accounts.meeting")),
            ],
        ),
        migrations.CreateModel(
            name="MeetingRecording",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("ended_at", models.DateTimeField(blank=True, null=True)),
                ("recording", models.CharField(blank=True, max_length=255)),
                ("transcript", models.TextField(blank=True)),
                ("meeting", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="recordings", to="accounts.meeting")),
            ],
        ),
    ]

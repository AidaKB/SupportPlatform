from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0010_day8_day9_phone_meetings"),
    ]

    operations = [
        migrations.AddField(
            model_name="calendaraccount",
            name="access_token",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="calendaraccount",
            name="refresh_token",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="calendaraccount",
            name="token_expiry",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="calendarbusy",
            name="source",
            field=models.CharField(default="debug", max_length=16),
        ),
        migrations.AddField(
            model_name="meeting",
            name="calendar_event_id",
            field=models.CharField(blank=True, max_length=255),
        ),
    ]

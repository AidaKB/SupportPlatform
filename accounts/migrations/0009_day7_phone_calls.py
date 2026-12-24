import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0008_day6_board_transfer_presence"),
    ]

    operations = [
        migrations.AddField(
            model_name="distributor",
            name="phone_note",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="fieldflow360hours",
            name="phone",
            field=models.CharField(blank=True, default="(800) 555-0360", max_length=64),
        ),
        migrations.AddField(
            model_name="fieldflow360hours",
            name="phone_connected",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="fieldflow360hours",
            name="closed_message",
            field=models.CharField(
                blank=True, default="FieldFlow360 is closed. Leave a message and we call you back.", max_length=255,
            ),
        ),
        migrations.AddField(
            model_name="fieldflow360hours",
            name="busy_message",
            field=models.CharField(
                blank=True, default="All our people are busy. Leave a message and we call you back.", max_length=255,
            ),
        ),
        migrations.AddField(
            model_name="ticket",
            name="channel",
            field=models.CharField(blank=True, max_length=16),
        ),
        migrations.AddField(
            model_name="ticket",
            name="call_due_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="ticket",
            name="callback_phone",
            field=models.CharField(blank=True, max_length=64),
        ),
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
                ],
                max_length=10,
            ),
        ),
        migrations.CreateModel(
            name="CallLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("direction", models.CharField(max_length=16)),
                ("happened_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("length_minutes", models.PositiveIntegerField(blank=True, null=True)),
                ("talked", models.BooleanField(default=False)),
                ("notes", models.TextField(blank=True)),
                ("result", models.CharField(max_length=16)),
                ("edited_at", models.DateTimeField(blank=True, null=True)),
                ("author", models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, to="accounts.user")),
                ("entry", models.OneToOneField(
                    blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                    related_name="call_log", to="accounts.ticketentry",
                )),
                ("ticket", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="calls", to="accounts.ticket",
                )),
            ],
        ),
    ]

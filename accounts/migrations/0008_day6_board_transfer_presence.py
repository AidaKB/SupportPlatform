import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0007_ambiguity_decisions"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="portal_seen_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="ticket",
            name="transfer_reason",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="ticket",
            name="transfer_note",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="ticket",
            name="transferred_from",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="handed_tickets", to="accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="ticket",
            name="ff360_replied_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="ticket",
            name="no_reply_alerted_at",
            field=models.DateTimeField(blank=True, null=True),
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
                ],
                max_length=10,
            ),
        ),
        migrations.CreateModel(
            name="Notification",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(max_length=32)),
                ("body", models.CharField(max_length=255)),
                ("sound", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("read_at", models.DateTimeField(blank=True, null=True)),
                ("ticket", models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to="accounts.ticket",
                )),
                ("user", models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name="notifications", to="accounts.user",
                )),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
    ]

# Generated manually for personal saved replies.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0015_quo_phone"),
    ]

    operations = [
        migrations.AddField(
            model_name="savedreply",
            name="owner",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="saved_replies",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]

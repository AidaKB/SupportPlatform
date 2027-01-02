from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0016_saved_reply_owner"),
    ]

    operations = [
        migrations.AddField(
            model_name="meeting",
            name="video_room",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="meeting",
            name="egress_id",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="meetingrecording",
            name="drawings",
            field=models.JSONField(blank=True, default=list),
        ),
    ]

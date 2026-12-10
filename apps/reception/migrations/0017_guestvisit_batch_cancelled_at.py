from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("reception", "0016_guestvisit_departure_timestamps"),
    ]

    operations = [
        migrations.AddField(
            model_name="guestvisit",
            name="batch_cancelled_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("reception", "0017_guestvisit_batch_cancelled_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="guestvisit",
            name="vehicle_plate",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
    ]

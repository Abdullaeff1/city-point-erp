import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounting", "0005_ensure_ar_parent_accounts"),
        ("residents", "0019_supply_directory_contact_position"),
    ]

    operations = [
        migrations.AddField(
            model_name="residentcompany",
            name="rent_ar_account",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="rent_ar_residents",
                to="accounting.account",
                verbose_name="İcarə üzrə subhesab",
            ),
        ),
    ]

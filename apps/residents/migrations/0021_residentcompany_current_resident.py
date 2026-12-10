from django.db import migrations, models


class Migration(migrations.Migration):
    """Cari rezident üzvlüyü (AxTrax siyasəti) — mövcud siyahı olduğu kimi qalır.

    ``is_current_resident`` default True verilir: bütün mövcud şirkətlər son
    təsdiqlənmiş siyahıda qalır; ilk uğurlu və doğrulanmış AxTrax sinxronu onları
    qiymətləndirib yenidən yazır.
    """

    dependencies = [
        ("residents", "0020_residentcompany_rent_ar_account"),
    ]

    operations = [
        migrations.AddField(
            model_name="residentcompany",
            name="is_current_resident",
            field=models.BooleanField(db_index=True, default=True),
        ),
        migrations.AddField(
            model_name="residentcompany",
            name="membership_changed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="residentcompany",
            name="membership_employee_count",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="residentcompany",
            name="membership_review",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
    ]

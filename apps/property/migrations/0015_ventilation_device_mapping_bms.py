import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("property", "0014_rename_vent_device_index"),
    ]

    operations = [
        migrations.AddField(
            model_name="ventilationdevice",
            name="service_kind",
            field=models.CharField(
                choices=[
                    ("unmapped", "Əlaqələndirilməyib"),
                    ("tenant", "Sahə / icarəçi"),
                    ("shared", "Ortaq zona"),
                ],
                db_index=True,
                default="unmapped",
                help_text="tenant = təsdiqlənmiş sahə; shared = ortaq zona; unmapped = hələ təyin edilməyib",
                max_length=16,
                verbose_name="Xidmət növü",
            ),
        ),
        migrations.AddField(
            model_name="ventilationdevice",
            name="space",
            field=models.ForeignKey(
                blank=True,
                help_text="Yalnız təsdiqlənmiş əlaqə; koordinatdan çıxarılmır",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="ventilation_devices",
                to="property.space",
                verbose_name="Xidmət etdiyi sahə",
            ),
        ),
        migrations.AddField(
            model_name="ventilationdevice",
            name="bms_control_url",
            field=models.URLField(
                blank=True,
                help_text="Provayderin verdiyi dəqiq HTTPS ünvan; format təxmin edilmir",
                max_length=500,
                verbose_name="Webservis idarəetmə URL",
            ),
        ),
    ]

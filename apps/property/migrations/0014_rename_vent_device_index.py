from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("property", "0013_ventilation_floor_plan"),
    ]

    operations = [
        migrations.RenameIndex(
            model_name="ventilationdevice",
            new_name="property_ve_floor_p_d2c2bc_idx",
            old_name="property_ve_floor_p_7f8b0a_idx",
        ),
    ]

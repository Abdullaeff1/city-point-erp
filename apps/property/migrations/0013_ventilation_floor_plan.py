from django.db import migrations, models
import django.db.models.deletion

import apps.security.storage


class Migration(migrations.Migration):

    dependencies = [
        ("property", "0012_m_sales_space_amenities"),
    ]

    operations = [
        migrations.CreateModel(
            name="VentilationFloorPlan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(blank=True, max_length=160, verbose_name="Başlıq")),
                (
                    "base_image",
                    models.FileField(
                        max_length=500,
                        storage=apps.security.storage.PrivatePlanStorage(),
                        upload_to="ventilation/plans/%Y/%m/",
                        verbose_name="Təmiz plan şəkli",
                    ),
                ),
                ("width", models.PositiveIntegerField(default=1760)),
                ("height", models.PositiveIntegerField(default=1036)),
                (
                    "source_key",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        help_text="Təkrarlanan import üçün sabit açar (məs. floor2-v1)",
                        max_length=64,
                    ),
                ),
                ("is_active", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "floor",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="ventilation_plan",
                        to="property.floor",
                        verbose_name="Mərtəbə",
                    ),
                ),
            ],
            options={
                "verbose_name": "Havalandırma planı",
                "verbose_name_plural": "Havalandırma planları",
            },
        ),
        migrations.CreateModel(
            name="VentilationDevice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "import_key",
                    models.CharField(
                        help_text="Sabit import kimliyi; təkrar import dublikat yaratmır",
                        max_length=64,
                        unique=True,
                    ),
                ),
                (
                    "display_label",
                    models.CharField(
                        help_text="Planda görünən düymə mətni (məs. 66)",
                        max_length=32,
                        verbose_name="Ekran nömrəsi",
                    ),
                ),
                (
                    "equipment_code",
                    models.CharField(
                        help_text="Orijinal etiket (məs. AS 66)",
                        max_length=64,
                        verbose_name="Avadanlıq kodu",
                    ),
                ),
                (
                    "section",
                    models.CharField(
                        blank=True,
                        choices=[("left", "Sol"), ("centre", "Mərkəz"), ("right", "Sağ")],
                        max_length=16,
                    ),
                ),
                ("x", models.FloatField(verbose_name="X (plan px)")),
                ("y", models.FloatField(verbose_name="Y (plan px)")),
                (
                    "placement_edited",
                    models.BooleanField(
                        default=False,
                        help_text="Operator yerləşdirməni dəyişibsə import üzərinə yazmır",
                    ),
                ),
                ("is_active", models.BooleanField(default=True)),
                ("notes", models.CharField(blank=True, max_length=255)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "floor_plan",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="devices",
                        to="property.ventilationfloorplan",
                        verbose_name="Plan",
                    ),
                ),
            ],
            options={
                "verbose_name": "Havalandırma cihazı",
                "verbose_name_plural": "Havalandırma cihazları",
                "ordering": ["section", "display_label"],
            },
        ),
        migrations.AddIndex(
            model_name="ventilationdevice",
            index=models.Index(fields=["floor_plan", "display_label"], name="property_ve_floor_p_7f8b0a_idx"),
        ),
    ]

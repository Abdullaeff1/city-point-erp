# Generated manually for cost responsibility ternary state.

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def backfill_responsibility(apps, schema_editor):
    """Only promote known resident charges; never invent a building decision."""
    WorkOrder = apps.get_model("maintenance", "WorkOrder")
    Charge = apps.get_model("billing", "Charge")
    wo_ids_with_charge = set(
        Charge.objects.filter(source="work_order", work_order_id__isnull=False).values_list(
            "work_order_id", flat=True
        )
    )
    WorkOrder.objects.filter(pk__in=wo_ids_with_charge).update(cost_responsibility="resident", billable=True)
    WorkOrder.objects.filter(billable=True).exclude(cost_responsibility="resident").update(
        cost_responsibility="resident"
    )


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("maintenance", "0005_wo_material_fulfilment"),
        ("billing", "0004_charge_work_order"),
    ]

    operations = [
        migrations.AddField(
            model_name="workorder",
            name="cost_responsibility",
            field=models.CharField(
                choices=[
                    ("pending", "Qərar gözlənilir"),
                    ("building", "Bina qarşılayır"),
                    ("resident", "Rezident qarşılayır"),
                ],
                db_index=True,
                default="pending",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="workorder",
            name="cost_responsibility_decided_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="workorder",
            name="cost_responsibility_decided_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="wo_cost_decisions",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="workorder",
            name="cost_charge_basis",
            field=models.CharField(
                blank=True,
                choices=[
                    ("material", "Material"),
                    ("labor", "İşçilik"),
                    ("both", "Material və işçilik"),
                ],
                default="",
                max_length=16,
            ),
        ),
        migrations.RunPython(backfill_responsibility, migrations.RunPython.noop),
    ]

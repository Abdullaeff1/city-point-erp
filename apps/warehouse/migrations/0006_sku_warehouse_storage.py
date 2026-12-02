from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def backfill_sku_warehouse_links(apps, schema_editor):
    """Link SKUs to warehouses known from Stock or StockMovement; keep legacy floor."""
    SKU = apps.get_model("warehouse", "SKU")
    SKUWarehouse = apps.get_model("warehouse", "SKUWarehouse")
    Stock = apps.get_model("warehouse", "Stock")
    StockMovement = apps.get_model("warehouse", "StockMovement")

    for sku in SKU.objects.all().iterator():
        wh_ids = set(
            Stock.objects.filter(sku_id=sku.pk).values_list("warehouse_id", flat=True)
        )
        wh_ids.update(
            StockMovement.objects.filter(sku_id=sku.pk).values_list(
                "warehouse_id", flat=True
            )
        )
        for wh_id in wh_ids:
            SKUWarehouse.objects.get_or_create(
                sku_id=sku.pk,
                warehouse_id=wh_id,
                defaults={"reorder_level": sku.reorder_level or 0},
            )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("warehouse", "0005_stocktake"),
    ]

    operations = [
        migrations.CreateModel(
            name="SKUWarehouse",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "reorder_level",
                    models.DecimalField(decimal_places=2, default=0, max_digits=12),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, editable=False
                    ),
                ),
                (
                    "sku",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="warehouse_links",
                        to="warehouse.sku",
                    ),
                ),
                (
                    "warehouse",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="sku_links",
                        to="warehouse.warehouse",
                    ),
                ),
            ],
            options={
                "ordering": ["warehouse__code", "sku__code"],
            },
        ),
        migrations.AddConstraint(
            model_name="skuwarehouse",
            constraint=models.UniqueConstraint(
                fields=("sku", "warehouse"), name="uniq_sku_warehouse_storage"
            ),
        ),
        migrations.RunPython(backfill_sku_warehouse_links, noop_reverse),
    ]

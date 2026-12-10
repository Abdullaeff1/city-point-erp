import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("parties", "0001_scope0_foundation"),
        ("billing", "0008_invoice_payment_evidence"),
    ]

    operations = [
        migrations.CreateModel(
            name="SupplierContract",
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
                ("code", models.CharField(max_length=64)),
                ("title", models.CharField(blank=True, max_length=200)),
                (
                    "value",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=14, null=True
                    ),
                ),
                ("currency", models.CharField(default="AZN", max_length=8)),
                (
                    "work_label",
                    models.CharField(blank=True, max_length=200, verbose_name="İş"),
                ),
                (
                    "work_category",
                    models.CharField(
                        blank=True, max_length=120, verbose_name="Kateqoriya"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, editable=False
                    ),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "supplier_party",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="supplier_contracts",
                        to="parties.party",
                    ),
                ),
            ],
            options={
                "ordering": ["supplier_party_id", "code"],
            },
        ),
        migrations.AddConstraint(
            model_name="suppliercontract",
            constraint=models.UniqueConstraint(
                fields=("supplier_party", "code"),
                name="uniq_supplier_contract_code_per_party",
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="advance_number",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="advance_series",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="contract",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="invoices",
                to="billing.suppliercontract",
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="extra_note",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="main_note",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="official_confirmed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="official_confirmed_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="official_confirmed_supplier_invoices",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="qaima_akt_type",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="qaima_number",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="qaima_series",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="recognized_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="source_gross",
            field=models.DecimalField(
                blank=True, decimal_places=4, max_digits=14, null=True
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="source_net",
            field=models.DecimalField(
                blank=True, decimal_places=4, max_digits=14, null=True
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="source_status",
            field=models.CharField(
                blank=True,
                help_text="Mənbə sənəd vəziyyəti (məs. Təsdiqləndi) — rəsmi ✓ vermir",
                max_length=64,
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="source_vat",
            field=models.DecimalField(
                blank=True, decimal_places=4, max_digits=14, null=True
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="voided_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="work_category",
            field=models.CharField(
                blank=True, max_length=120, verbose_name="Kateqoriya"
            ),
        ),
        migrations.AddField(
            model_name="supplierinvoice",
            name="work_label",
            field=models.CharField(blank=True, max_length=200, verbose_name="İş"),
        ),
    ]

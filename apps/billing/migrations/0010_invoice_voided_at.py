from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0009_supplier_creditors_qaima"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="voided_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]

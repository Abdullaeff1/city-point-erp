import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("workflows", "0001_scope0_foundation"),
        ("accounting", "0003_m10_idempotent_je_payment_party"),
    ]

    operations = [
        migrations.CreateModel(
            name="AccountCodeHistory",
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
                ("code", models.CharField(db_index=True, max_length=32)),
                ("valid_from", models.DateTimeField()),
                ("valid_to", models.DateTimeField(blank=True, null=True)),
                (
                    "account",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="code_history",
                        to="accounting.account",
                    ),
                ),
                (
                    "approval_request",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="account_code_history",
                        to="workflows.approvalrequest",
                    ),
                ),
                (
                    "changed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="account_code_changes",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-valid_from", "-id"],
            },
        ),
        migrations.AddField(
            model_name="account",
            name="lifecycle_status",
            field=models.CharField(
                choices=[("draft", "Draft"), ("active", "Active")],
                default="active",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="account",
            name="proposed_code",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="account",
            name="proposed_name",
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name="account",
            name="renumber_approval",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="account_renumber_targets",
                to="workflows.approvalrequest",
            ),
        ),
    ]

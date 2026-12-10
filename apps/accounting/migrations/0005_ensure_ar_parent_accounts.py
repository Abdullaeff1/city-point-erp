from django.db import migrations


def ensure_ar_parents(apps, schema_editor):
    """Create statutory parents 214 / 217 if missing; never overwrite existing rows."""
    Account = apps.get_model("accounting", "Account")
    parents = [
        ("214", "İcarə üzrə qısamüddətli debitor borcları"),
        ("217", "Digər qısamüddətli debitor borcları"),
    ]
    for code, name in parents:
        existing = Account.objects.filter(code=code).first()
        if existing is None:
            Account.objects.create(
                code=code,
                name=name,
                account_type="asset",
                parent=None,
                is_active=True,
                lifecycle_status="active",
            )


def noop_reverse(apps, schema_editor):
    # Do not delete 214/217 — may have children or history in environments
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("accounting", "0004_account_lifecycle_subaccounts"),
    ]

    operations = [
        migrations.RunPython(ensure_ar_parents, noop_reverse),
    ]

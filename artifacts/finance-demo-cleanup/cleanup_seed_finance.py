"""Atomic deletion of confirmed seed finance records only."""
from __future__ import annotations

from django.apps import apps
from django.db import transaction


def run():
    Charge = apps.get_model("billing", "Charge")
    Invoice = apps.get_model("billing", "Invoice")
    InvoiceLine = apps.get_model("billing", "InvoiceLine")
    Payment = apps.get_model("billing", "Payment")
    JournalEntry = apps.get_model("accounting", "JournalEntry")

    seed_descs = {"Seed rent Sep", "Seed SC Sep"}
    charges = list(Charge.objects.filter(description__in=seed_descs).order_by("id"))
    if len(charges) != 2:
        raise RuntimeError(f"Gözlənilən 2 seed charge, tapıldı: {len(charges)}")
    for c in charges:
        if c.description not in seed_descs:
            raise RuntimeError(f"Gözlənilməyən charge: {c.id} {c.description}")

    inv = Invoice.objects.filter(code="INV-1001").first()
    if inv is None:
        raise RuntimeError("INV-1001 tapılmadı")
    inv_charges = list(Charge.objects.filter(invoice=inv))
    if not inv_charges or any(c.description not in seed_descs for c in inv_charges):
        raise RuntimeError("INV-1001 qarışıq və ya boşdur — silinmir")
    if Payment.objects.filter(invoice=inv).exists():
        raise RuntimeError("INV-1001-də ödəniş var — silinmir")
    if JournalEntry.objects.filter(source_ref__icontains="INV-1001").exists():
        raise RuntimeError("INV-1001-ə bağlı jurnal var — silinmir")

    # Preserve checks
    keep_inv = Invoice.objects.filter(code="INV-1002").first()
    keep_charges = Charge.objects.filter(description__in=[
        "Kirayə 2026-11 · LS-1001",
        "Xidmət haqqı 2026-11 · LS-1001",
    ]).count()
    if keep_inv is None or keep_charges < 2:
        raise RuntimeError("Saxlanılmalı INV-1002 / noyabr charge-lər tapılmadı — abort")

    before = {
        "charges": Charge.objects.count(),
        "invoices": Invoice.objects.count(),
        "lines": InvoiceLine.objects.count(),
    }

    with transaction.atomic():
        line_ids = list(InvoiceLine.objects.filter(invoice=inv).values_list("id", flat=True))
        deleted_lines, _ = InvoiceLine.objects.filter(id__in=line_ids).delete()
        charge_ids = [c.id for c in charges]
        # unlink then delete charges (PROTECT on party is fine; invoice SET_NULL)
        Charge.objects.filter(id__in=charge_ids).update(invoice=None)
        deleted_charges, _ = Charge.objects.filter(id__in=charge_ids).delete()
        inv_id = inv.id
        inv.delete()

        # consistency
        if Charge.objects.filter(description__in=seed_descs).exists():
            raise RuntimeError("Seed charge qalıb — rollback")
        if Invoice.objects.filter(code="INV-1001").exists():
            raise RuntimeError("INV-1001 qalıb — rollback")
        if not Invoice.objects.filter(code="INV-1002").exists():
            raise RuntimeError("INV-1002 itdi — rollback")
        if Charge.objects.filter(description__in=[
            "Kirayə 2026-11 · LS-1001",
            "Xidmət haqqı 2026-11 · LS-1001",
        ]).count() < 2:
            raise RuntimeError("Noyabr charge-lər itdi — rollback")

    after = {
        "charges": Charge.objects.count(),
        "invoices": Invoice.objects.count(),
        "lines": InvoiceLine.objects.count(),
    }
    print(
        {
            "ok": True,
            "deleted": {
                "invoice": "INV-1001",
                "invoice_id": inv_id,
                "charges": charge_ids,
                "invoice_lines_deleted_count": deleted_lines,
                "charges_deleted_count": deleted_charges,
            },
            "before": before,
            "after": after,
        }
    )


if __name__ == "__main__":
    run()

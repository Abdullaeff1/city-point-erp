"""Read-only inventory of finance demo candidates on the operator DB."""
from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal

from django.apps import apps


def dec(v):
    if v is None:
        return None
    return str(v)


def main():
    Charge = apps.get_model("billing", "Charge")
    Invoice = apps.get_model("billing", "Invoice")
    InvoiceLine = apps.get_model("billing", "InvoiceLine")
    Payment = apps.get_model("billing", "Payment")
    JournalEntry = apps.get_model("accounting", "JournalEntry")
    JournalLine = apps.get_model("accounting", "JournalLine")
    Account = apps.get_model("accounting", "Account")
    AccountingPeriod = apps.get_model("accounting", "AccountingPeriod")

    out = {
        "counts": {
            "charges": Charge.objects.count(),
            "invoices": Invoice.objects.count(),
            "invoice_lines": InvoiceLine.objects.count(),
            "payments": Payment.objects.count(),
            "journals": JournalEntry.objects.count(),
            "journal_lines": JournalLine.objects.count(),
            "accounts": Account.objects.count(),
            "periods": AccountingPeriod.objects.count(),
        },
        "seed_charges": [],
        "invoices": [],
        "payments": [],
        "journals": [],
        "demo_proc_markers": {},
        "charge_description_groups": {},
    }

    # Group charge descriptions for pattern hunting
    groups = defaultdict(list)
    for c in Charge.objects.all().order_by("id"):
        groups[c.description or ""].append(c.id)
    out["charge_description_groups"] = {k: v for k, v in groups.items()}

    for c in Charge.objects.filter(description__icontains="Seed").select_related(
        "party", "invoice", "lease", "space"
    ):
        out["seed_charges"].append(
            {
                "id": c.id,
                "description": c.description,
                "amount": dec(c.amount),
                "source": c.source,
                "party_id": c.party_id,
                "party": getattr(c.party, "name", None),
                "invoice_id": c.invoice_id,
                "lease_id": c.lease_id,
                "space_id": c.space_id,
                "period_start": str(c.period_start) if c.period_start else None,
                "period_end": str(c.period_end) if c.period_end else None,
            }
        )

    for inv in Invoice.objects.all().order_by("id").select_related("party"):
        charges = list(
            Charge.objects.filter(invoice=inv).values(
                "id", "description", "amount", "source", "lease_id", "space_id"
            )
        )
        lines = list(
            InvoiceLine.objects.filter(invoice=inv).values(
                "id", "description", "amount", "charge_id"
            )
        )
        # serialize decimals
        for row in charges:
            row["amount"] = dec(row["amount"])
        for row in lines:
            row["amount"] = dec(row["amount"])
        out["invoices"].append(
            {
                "id": inv.id,
                "code": inv.code,
                "status": inv.status,
                "party_id": inv.party_id,
                "party": getattr(inv.party, "name", None),
                "total": dec(inv.total),
                "issue_date": str(inv.issue_date) if getattr(inv, "issue_date", None) else None,
                "due_date": str(inv.due_date) if getattr(inv, "due_date", None) else None,
                "charges": charges,
                "lines": lines,
                "all_charges_are_seed": bool(charges)
                and all(
                    (ch.get("description") or "").startswith("Seed ")
                    or "Seed " in (ch.get("description") or "")
                    for ch in charges
                ),
                "has_any_seed_charge": any(
                    "Seed" in (ch.get("description") or "") for ch in charges
                ),
                "has_non_seed_charge": any(
                    "Seed" not in (ch.get("description") or "") for ch in charges
                ),
            }
        )

    for p in Payment.objects.all().order_by("id")[:100]:
        out["payments"].append(
            {
                "id": p.id,
                "amount": dec(p.amount),
                "invoice_id": getattr(p, "invoice_id", None),
                "party_id": getattr(p, "party_id", None),
                "status": getattr(p, "status", None),
                "reference": getattr(p, "reference", None)
                or getattr(p, "external_ref", None)
                or getattr(p, "note", None),
                "created": str(getattr(p, "created_at", "")),
            }
        )

    for je in JournalEntry.objects.all().order_by("id")[:200]:
        lines = list(
            JournalLine.objects.filter(entry=je).values(
                "id", "account_id", "debit", "credit", "memo"
            )
        )
        for row in lines:
            row["debit"] = dec(row["debit"])
            row["credit"] = dec(row["credit"])
        out["journals"].append(
            {
                "id": je.id,
                "code": je.code,
                "posted": je.posted,
                "memo": je.memo,
                "source": je.source,
                "source_ref": je.source_ref,
                "entry_date": str(je.entry_date) if je.entry_date else None,
                "lines": lines,
            }
        )

    # Procurement demo markers (finance side may show approved purchases)
    try:
        PurchaseRequest = apps.get_model("procurement", "PurchaseRequest")
        PurchaseOrder = apps.get_model("procurement", "PurchaseOrder")
        ContractorInvoice = None
        for name in ("ContractorInvoice", "VendorInvoice", "PayableInvoice", "APInvoice"):
            try:
                ContractorInvoice = apps.get_model("procurement", name)
                break
            except LookupError:
                pass
        for name in ("ContractorInvoice", "VendorInvoice", "Payable", "APInvoice"):
            if ContractorInvoice:
                break
            try:
                ContractorInvoice = apps.get_model("finance", name)
            except LookupError:
                pass
            try:
                ContractorInvoice = apps.get_model("accounting", name)
            except LookupError:
                pass

        demo_prs = list(
            PurchaseRequest.objects.filter(notes__icontains="DEMO-PROC-2026").values_list(
                "id", "code", "notes"
            )[:50]
        )
        # also search title/code
        demo_prs2 = list(
            PurchaseRequest.objects.filter(code__startswith="DEMO").values_list(
                "id", "code"
            )[:50]
        )
        out["demo_proc_markers"]["purchase_requests"] = [list(x) for x in demo_prs]
        out["demo_proc_markers"]["purchase_requests_code"] = [list(x) for x in demo_prs2]
        out["demo_proc_markers"]["purchase_orders_notes"] = [
            list(x)
            for x in PurchaseOrder.objects.filter(notes__icontains="DEMO-PROC").values_list(
                "id", "code", "notes"
            )[:50]
        ]
        out["demo_proc_markers"]["purchase_orders_seed"] = [
            list(x)
            for x in PurchaseOrder.objects.filter(notes__icontains="Seed PO").values_list(
                "id", "code", "notes"
            )[:50]
        ]
    except Exception as exc:  # noqa: BLE001
        out["demo_proc_markers"]["error"] = str(exc)

    # Finance payables models
    finance_models = [m.__name__ for m in apps.get_app_config("finance").get_models()] if apps.is_installed("finance") else []
    out["finance_models"] = finance_models
    billing_models = [m.__name__ for m in apps.get_app_config("billing").get_models()]
    out["billing_models"] = billing_models
    accounting_models = [m.__name__ for m in apps.get_app_config("accounting").get_models()]
    out["accounting_models"] = accounting_models

    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()

from django.db import connection, transaction

from apps.billing.models import SupplierInvoice, SupplierPayment
from apps.accounting.models import JournalEntry
from apps.comms.models import Notification
from apps.core import events as bus
from apps.finance.approved_purchases import build_purchases, notify_accountants_of_approved_commitment, open_purchase_count
from apps.procurement.models import PurchaseOrder
from apps.workflows.models import ApprovalRequest

assert connection.settings_dict["NAME"] == "citypoint_accept"
P = "finance.approved_purchase."


def snap(label):
    notes = Notification.objects.filter(event_key__startswith=P)
    per_user = {}
    for n in notes:
        per_user.setdefault(n.user.email, []).append(n.event_key)
    print(label, "notifications:", notes.count(), per_user)
    print(label, "PO:", PurchaseOrder.objects.count(), "invoices:", SupplierInvoice.objects.count(),
          "payments:", SupplierPayment.objects.count(), "journals:", JournalEntry.objects.count())


snap("BEFORE")
req = ApprovalRequest.objects.filter(workflow_code="procurement.commitment", status="approved", payload__code="PR-1001").get()
payload = {"approval_id": req.pk, "workflow_code": req.workflow_code, "status": "approved"}
for key in ("approval.decided.replay.1", "approval.decided.replay.2"):
    bus.emit(bus.APPROVAL_DECIDED, payload=payload, event_key=key)
notify_accountants_of_approved_commitment(req.pk)
snap("AFTER-REPLAY")
for p in SupplierPayment.objects.all():
    print("payment", p.supplier_invoice.code, p.amount, p.reference)
print("open queue count", open_purchase_count(), [p.code for p in build_purchases()])
print("inactive accountant notified:", Notification.objects.filter(event_key__startswith=P, user__email="acct-off@accept.az").exists())

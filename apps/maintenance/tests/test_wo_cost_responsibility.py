"""Explicit repair cost responsibility — pending / building / resident."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Role
from apps.billing.models import Charge, ChargeSource, InvoiceStatus
from apps.billing.services import confirm_invoice, generate_invoice_from_charges
from apps.core.services import DomainError
from apps.maintenance.billing import apply_cost_responsibility, ensure_work_order_charge
from apps.maintenance.models import CostResponsibility, WorkOrder, WorkOrderStatus
from apps.maintenance.services import WorkOrderService
from apps.parties.resolvers import party_for_company
from apps.residents.models import ResidentCompany
from apps.tickets.models import TicketCategory, TicketSubcategory, TicketType
from apps.tickets.seed_taxonomy import seed_ticket_taxonomy
from apps.tickets.services import create_ticket_from_portal

User = get_user_model()


class WorkOrderCostResponsibilityTests(TestCase):
    def setUp(self):
        seed_ticket_taxonomy()
        self.company = ResidentCompany.objects.create(
            name="Hose Co", slug="hose-co", portal_active=True, is_internal=False
        )
        self.other = ResidentCompany.objects.create(
            name="Other Co", slug="other-hose", portal_active=True, is_internal=False
        )
        self.desk = User.objects.create_user(
            username="cost-desk",
            email="cost-desk@test.az",
            password="x",
            role=Role.SERVICE_DESK,
            ticket_department_id=self._dept("servicedesk").pk,
        )
        self.accountant = User.objects.create_user(
            username="cost-acc",
            email="cost-acc@test.az",
            password="x",
            role=Role.ACCOUNTANT,
        )
        self.resident = User.objects.create_user(
            username="cost-res",
            email="cost-res@test.az",
            password="x",
            role=Role.RESIDENT_USER,
            resident_company=self.company,
        )
        self.ticket = create_ticket_from_portal(
            company=self.company,
            requester=self.resident,
            ticket_type=TicketType.INCIDENT,
            category=TicketCategory.objects.get(slug="technical"),
            subcategory=TicketSubcategory.objects.get(slug="hvac"),
            description="Kran sızır — sintetik",
        )
        self.client.force_login(self.desk)
        self.client.post(
            reverse("erp:ticket_detail", args=[self.ticket.code]),
            {"action": "create_wo"},
        )
        self.wo = WorkOrder.objects.get(ticket=self.ticket)

    def _dept(self, code):
        from apps.tickets.models import TicketDepartment

        return TicketDepartment.objects.get(code=code)

    def test_default_is_pending_not_building(self):
        self.assertEqual(self.wo.cost_responsibility, CostResponsibility.PENDING)
        self.assertFalse(self.wo.billable)

    def test_pending_complete_creates_no_charge(self):
        WorkOrderService.set_status(
            self.wo, WorkOrderStatus.COMPLETED, actor=self.desk, note="texniki ok"
        )
        self.assertEqual(
            Charge.objects.filter(work_order=self.wo, source=ChargeSource.WORK_ORDER).count(),
            0,
        )
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.cost_responsibility, CostResponsibility.PENDING)

    def test_building_complete_creates_no_charge(self):
        apply_cost_responsibility(
            self.wo, responsibility=CostResponsibility.BUILDING, actor=self.desk
        )
        WorkOrderService.set_status(self.wo, WorkOrderStatus.COMPLETED, actor=self.desk)
        self.assertEqual(
            Charge.objects.filter(work_order=self.wo, source=ChargeSource.WORK_ORDER).count(),
            0,
        )

    def test_resident_complete_creates_one_charge_idempotent(self):
        apply_cost_responsibility(
            self.wo,
            responsibility=CostResponsibility.RESIDENT,
            resident_amount=Decimal("25.00"),
            charge_basis="material",
            actor=self.desk,
        )
        WorkOrderService.set_status(self.wo, WorkOrderStatus.COMPLETED, actor=self.desk)
        WorkOrderService.set_status(self.wo, WorkOrderStatus.COMPLETED, actor=self.desk)
        ensure_work_order_charge(self.wo)
        charges = list(
            Charge.objects.filter(work_order=self.wo, source=ChargeSource.WORK_ORDER)
        )
        self.assertEqual(len(charges), 1)
        self.assertEqual(charges[0].amount, Decimal("25.00"))
        self.assertEqual(charges[0].party, party_for_company(self.company, ensure=False))

    def test_decision_after_complete_creates_charge(self):
        WorkOrderService.set_status(self.wo, WorkOrderStatus.COMPLETED, actor=self.desk)
        self.assertEqual(Charge.objects.filter(work_order=self.wo).count(), 0)
        apply_cost_responsibility(
            self.wo,
            responsibility=CostResponsibility.RESIDENT,
            resident_amount=Decimal("25.00"),
            charge_basis="both",
            actor=self.desk,
        )
        self.assertEqual(
            Charge.objects.filter(work_order=self.wo, source=ChargeSource.WORK_ORDER).count(),
            1,
        )

    def test_sheet_post_resident_sets_decision(self):
        detail = reverse("erp:work_order_detail", args=[self.wo.code])
        self.client.post(
            detail,
            {
                "action": "sheet",
                "material_id": [""],
                "material_description": [""],
                "material_qty": [""],
                "material_unit": [""],
                "material_price": [""],
                "labor_id": [""],
                "labor_description": [""],
                "labor_qty": [""],
                "labor_unit": [""],
                "labor_price": [""],
                "cost_responsibility": "resident",
                "resident_amount": "25",
                "cost_charge_basis": "material",
            },
        )
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.cost_responsibility, CostResponsibility.RESIDENT)
        self.assertTrue(self.wo.billable)
        self.assertEqual(self.wo.resident_amount, Decimal("25.00"))
        self.assertEqual(self.wo.cost_responsibility_decided_by_id, self.desk.pk)
        page = self.client.get(detail)
        self.assertContains(page, "Təmir xərcini kim qarşılayır?")
        self.assertContains(page, "Rezident qarşılayır")

    def test_unauthorized_cannot_post_sheet(self):
        self.client.force_login(self.accountant)
        detail = reverse("erp:work_order_detail", args=[self.wo.code])
        resp = self.client.post(
            detail,
            {
                "action": "sheet",
                "cost_responsibility": "resident",
                "resident_amount": "25",
            },
        )
        self.assertIn(resp.status_code, {302, 403})
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.cost_responsibility, CostResponsibility.PENDING)

    def test_invoiced_charge_blocks_responsibility_change(self):
        apply_cost_responsibility(
            self.wo,
            responsibility=CostResponsibility.RESIDENT,
            resident_amount=Decimal("25.00"),
            actor=self.desk,
        )
        WorkOrderService.set_status(self.wo, WorkOrderStatus.COMPLETED, actor=self.desk)
        charge = Charge.objects.get(work_order=self.wo)
        inv = generate_invoice_from_charges(charge.party, [charge.pk])
        confirm_invoice(inv, actor=self.accountant)
        self.assertEqual(inv.status, InvoiceStatus.ISSUED)
        with self.assertRaises(DomainError):
            apply_cost_responsibility(
                self.wo,
                responsibility=CostResponsibility.BUILDING,
                actor=self.desk,
            )

    def test_finance_charges_lists_pending_and_unbilled(self):
        WorkOrderService.set_status(self.wo, WorkOrderStatus.COMPLETED, actor=self.desk)
        self.client.force_login(self.accountant)
        page = self.client.get(reverse("finance:charges") + "?focus=wo_pending")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.wo.code)
        self.assertContains(page, "Təmir xərci qərarı gözlənilir")

        apply_cost_responsibility(
            self.wo,
            responsibility=CostResponsibility.RESIDENT,
            resident_amount=Decimal("25.00"),
            actor=self.desk,
        )
        page2 = self.client.get(reverse("finance:charges") + "?focus=wo_unbilled")
        self.assertContains(page2, self.wo.code)
        self.assertContains(page2, "25")

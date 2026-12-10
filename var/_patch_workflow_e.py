from pathlib import Path

p = Path("apps/erp/tests/test_workflow_e.py")
text = p.read_text(encoding="utf-8")
start = text.index("    def test_d_unpriced_pr_escalates_not_local_qty")
end = text.index("\nclass WorkflowEConcurrencyTests")
new = r'''    def test_d_unpriced_pr_no_local_process_approve(self):
        """New rule: process approve_pr is retired; WO PR stays submitted for RFQ."""
        pr = ProcurementService.create_pr_for_work_order(
            self.wo, actor=self.fm, description="unpriced", qty="4", sku=self.sku
        )
        with self.assertRaises(DomainError):
            ProcurementService.approve_pr(pr, actor=self.fm)
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.SUBMITTED)
        self.assertFalse(
            ApprovalRequest.objects.filter(
                workflow_code="procurement.pr",
                status=ApprovalStatus.PENDING,
                entity_id=pr.pk,
            ).exists()
        )
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=self.fm)
        self.assertTrue(rfq.code.startswith("RFQ-"))

    def test_e_hub_primary_queue_is_satinalma_tesdiqleri(self):
        self.client.force_login(self.mgmt)
        hub = self.client.get(reverse("erp:dashboard"))
        self.assertContains(hub, "Satınalma təsdiqləri")
        approvals = self.client.get(reverse("erp:approvals"))
        self.assertContains(approvals, "Satınalma təsdiqləri")

    def test_f_manual_blocked_for_fm_even_below_limit(self):
        pr = ProcurementService.create_manual_pr(
            actor=self.fm,
            title="Manual WE",
            lines=[{"description": "pen", "qty": "1"}],
        )
        self.assertEqual(pr.source, PRSource.MANUAL)
        with self.assertRaises(DomainError):
            ProcurementService.approve_pr(pr, actor=self.fm)
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.SUBMITTED)
        self.assertFalse(
            ApprovalRequest.objects.filter(
                workflow_code="procurement.pr",
                status=ApprovalStatus.PENDING,
                entity_id=pr.pk,
            ).exists()
        )

    def test_g_submitted_allows_draft_po_reject_blocks(self):
        from apps.parties.models import Party, PartyRole, PartyRoleCode
        from apps.workflows.services import ApprovalService

        pr = ProcurementService.create_pr_for_work_order(
            self.wo, actor=self.fm, description="esc", qty="20", sku=self.sku
        )
        supplier = Party.objects.create(legal_name="WE Supplier")
        PartyRole.objects.get_or_create(party=supplier, role=PartyRoleCode.SUPPLIER)
        po = ProcurementService.create_po_from_pr(pr, supplier_party=supplier, actor=self.fm)
        self.assertIsNotNone(po.pk)
        self.assertEqual(po.status, "draft")

        pr_rej = ProcurementService.create_pr_for_work_order(
            self.wo, actor=self.fm, description="rej", qty="30", sku=self.sku
        )
        req_rej = ApprovalService.request(
            workflow_code="procurement.pr",
            requested_by=self.fm,
            entity=pr_rej,
            payload={
                "pr_id": pr_rej.pk,
                "code": pr_rej.code,
                "decision_scope": "process_only",
            },
        )
        self.client.force_login(self.mgmt)
        self.client.post(
            reverse("erp:approvals"),
            {"action": "reject", "approval_id": req_rej.pk, "comment": "büdcə yox"},
        )
        pr_rej.refresh_from_db()
        self.assertEqual(pr_rej.status, PRStatus.REJECTED)
        with self.assertRaises(DomainError):
            ProcurementService.create_po_from_pr(
                pr_rej, supplier_party=supplier, actor=self.fm
            )

    def test_unusable_amount_approve_pr_retired(self):
        pr = PurchaseRequest.objects.create(
            code="PR-WE-EMPTY",
            title="Empty lines",
            status=PRStatus.SUBMITTED,
            requested_by=self.fm,
            source=PRSource.WO,
            work_order=self.wo,
        )
        self.assertIsNone(ProcurementService.pr_estimated_amount(pr))
        with self.assertRaises(DomainError):
            ProcurementService.approve_pr(pr, actor=self.fm)
        pending = ApprovalRequest.objects.filter(
            workflow_code="procurement.pr", status=ApprovalStatus.PENDING, entity_id=pr.pk
        )
        self.assertEqual(pending.count(), 0)

    def test_hub_counts_include_procurement_and_docs(self):
        from apps.erp.management_hub import build_management_hub
        from apps.workflows.services import ApprovalService

        pr = ProcurementService.create_pr_for_work_order(
            self.wo, actor=self.fm, description="hub", qty="9", sku=self.sku
        )
        ApprovalService.request(
            workflow_code="procurement.commitment",
            requested_by=self.fm,
            entity=pr,
            payload={
                "pr_id": pr.pk,
                "code": pr.code,
                "amount": "100.00",
                "currency": "AZN",
                "decision_scope": "process_and_amount",
                "amount_basis": "rfq_quote_lines_gross",
                "fingerprint": "hub-test-fp",
                "unit_price": "10.00",
            },
        )
        hub = build_management_hub(self.mgmt)
        self.assertGreaterEqual(hub["pending_procurement"], 1)
        self.assertGreaterEqual(hub["pending_total"], hub["pending_procurement"])

    def test_repeated_decision_post_is_safe(self):
        from apps.workflows.services import ApprovalService

        pr = ProcurementService.create_pr_for_work_order(
            self.wo, actor=self.fm, description="stale", qty="11", sku=self.sku
        )
        req = ApprovalService.request(
            workflow_code="procurement.pr",
            requested_by=self.fm,
            entity=pr,
            payload={
                "pr_id": pr.pk,
                "code": pr.code,
                "decision_scope": "process_only",
            },
        )
        self.client.force_login(self.mgmt)
        url = reverse("erp:approvals")
        r1 = self.client.post(url, {"action": "approve", "approval_id": req.pk})
        self.assertEqual(r1.status_code, 302)
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.APPROVED)
        r2 = self.client.post(url, {"action": "reject", "approval_id": req.pk})
        self.assertEqual(r2.status_code, 404)
        pr.refresh_from_db()
        self.assertEqual(pr.status, PRStatus.APPROVED)
        req.refresh_from_db()
        self.assertEqual(req.status, ApprovalStatus.APPROVED)


'''
p.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("patched", start, end)

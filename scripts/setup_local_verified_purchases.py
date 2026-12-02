"""Idempotent local development setup:
1. Warehouse OFF ("Ofis ləvazimatları") + preserve CLN existing balances.
2. Re-verify & delete 5 unreferenced supplier-only demo records (55, 57, 58, 59, 79);
   re-verify & mark INACTIVE 3 historical supplier-only records (56, 60, 61).
3. Register 5 primary-source verified Azerbaijani suppliers (by VÖEN).
4. Execute 3 independent traceable purchases (A/REP, B/CLN, C/OFF) using
   PR -> RFQ -> line invitations -> local sample quotes -> line awards ->
   single Management approval -> linked PO(s) -> normal receive_po into target warehouse.

Local development only. No external sending, no payments, clearly labeled sample prices.
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from apps.audit.models import AuditLog
from apps.parties.models import Party, PartyRoleCode, PartyStatus
from apps.procurement.line_sourcing import quote_line_amounts
from apps.procurement.models import (
    GoodsReceiptOperation,
    POStatus,
    PurchaseOrder,
    PurchaseRequest,
    RFQDispatchChannel,
)
from apps.procurement.services import ProcurementService
from apps.rbac.services import user_has_permission
from apps.warehouse.models import SKU, Stock, StockMovement, Warehouse
from apps.warehouse.services import create_sku, ensure_sku_warehouse
from apps.workflows.models import ApprovalRequest, ApprovalStatus
from apps.workflows.services import ApprovalService

BATCH_TAG = "LOCAL-WH-PURCHASE-2026-12-02"
DELETE_IDS = (55, 57, 58, 59, 79)
RETIRE_IDS = (56, 60, 61)

VERIFIED_SUPPLIERS = [
    {
        "key": "omid",
        "legal_name": '"Fab Boya və Kimya Sənayesi" MMC',
        "brand_name": "OMİD / FAB Boya",
        "tax_id": "1000017711",
        "contact_email": "corporatesales@omid.az",
        "contact_phone": "+994 55 515 19 94",
        "notes": (
            f"[{BATCH_TAG}] Rəsmi mənbə yoxlaması: "
            "omid.az/pages/haqqimizda («Satıcı barədə məlumatlar»: Fab Boya və Kimya Sənayesi MMC, "
            "VÖEN 1000017711, Bakı ş., Binəqədi r., Xutor sıraları ev sıra 15, qanuni təmsilçi "
            "Məhərrəmov Kənan Məhərrəm oğlu, help@omid.az, qısa nömrə 890, corporatesales@omid.az); "
            "customs.gov.az/uploads/pdfcontent/import.pdf (#471 «OMİD» MMC VÖEN 1504919041 pərakəndə şəbəkə, "
            "#472 «FAB BOYA VƏ KİMYA SƏNAYESİ» MMC VÖEN 1000017711); fabboya.az/az/pages/haqqimizda. "
            "Doğrulanmış təmir məhsulları (omid.az): STARGİL N2,5 50 mm fırça, Rulon 81125 25 sm, "
            "BT10 48 mm kağız maskalama lenti, FAB Silikon Ağ 280 ml."
        ),
    },
    {
        "key": "antaris",
        "legal_name": '"Antaris" QSC',
        "brand_name": "Antaris",
        "tax_id": "1800169021",
        "contact_email": "info@antaris.az",
        "contact_phone": "+994 70 440 13 43",
        "notes": (
            f"[{BATCH_TAG}] Rəsmi mənbə yoxlaması: "
            "antaris.az/haqqimizda/ (Bakı, Əhməd Rəcəbli 46B, +994 70 440 13 43 / +994 51 277 11 27, info@antaris.az); "
            "taxes.gov.az/files/2/covid19/M14042020.pdf (#193 «ANTARİS» QSC, VÖEN 1800169021); "
            "antaris.az/wp-content/uploads/2026/05/Antaris-QSC-Maliyy%C9%99-Hesabati-2025.pdf. "
            "Doğrulanmış CLN məhsulları: Maratem 5L maye sabun (5L=17.20 AZN / 3.44 AZN/L), MR.Oxy 1L döşəmə təmizləyici, "
            "Vileda 120L 80x110sm zibil torbası rulonu, Mikrofiber 60x80sm təmizlik bezi (1 ədəd). "
            "Doğrulanmış OFF məhsulları: HP Home Office A4 80qr 500v, YES 0.7mm mavi qələm, Centrum/Mondo skoç, Mondo/Noki A4 arxiv qovluğu."
        ),
    },
    {
        "key": "ofisait",
        "legal_name": '"İnci Group of Companies" QSC',
        "brand_name": "Ofisait",
        "tax_id": "1700311911",
        "contact_email": "",
        "contact_phone": "+994 77 444 88 88",
        "notes": (
            f"[{BATCH_TAG}] Rəsmi mənbə yoxlaması: "
            "ofisait.az/about_us («Satıcı barədə məlumatlar»: İnci Group of Companies QSC, "
            "VÖEN 1700311911, Bakı ş., Nəsimi r., Natiq Şahbazov ev 25); ofisait.az/contact-us "
            "(Dilarə Əliyeva 235a, +994 77 444 88 88); "
            "statix.az/tender-analytics/suppliers/i-nci-group-of-companies-qapali-sehmdar-cemiyyeti. "
            "Doğrulanmış OFF məhsulları (4/4): SNEQUROÇKA A4 80qr 500v, Şnayder 132903 mavi qələm, P-017 şəffaf skoç, A-430 A4 arxiv qovluğu. "
            "Doğrulanmış CLN məhsulları (yalnız 1-2 sətirlər): Hayvi 500 ml maye sabun (40x500ml=20L), Silsil/Pronto 750 ml döşəmə təmizləyici (20x750ml=15L). "
            "CLN 3-4 sətirlərə dəvət edilməyib (120L zibil torbası kataloqda yoxdur; mikrofiber bez 4-lü bağlamadadır)."
        ),
    },
    {
        "key": "akkik",
        "legal_name": '"Azərsun Kağız və Karton İstehsalat Korporasiyası" MMC',
        "brand_name": "AKKİK",
        "tax_id": "2901075111",
        "contact_email": "info@azersun.com",
        "contact_phone": "+994 12 496 60 01",
        "notes": (
            f"[{BATCH_TAG}] Rəsmi mənbə yoxlaması: "
            "akkik.az/az/haqqimizda/, akkik.az/az/feyliyyet-salhaneleri/temizlik-vasiteleri/ "
            "(AZ 5000, Sumqayıt, Mil küç., giriş 18, +994 12 496 60 01, info@azersun.com); "
            "taxes.gov.az/files/2/covid19/M14042020.pdf (#437, VÖEN 2901075111); "
            "12.08.2026-da təşkilati-hüquqi forma ASC-dən MMC-yə çevrilib (fed.az / report.az). "
            "Status qeydi: ictimai kataloqda yalnız marka xətləri (Pure Sense, Crystalex, Praxi, Wipelex, Biodaxi, Oxywhite) var, "
            "konkret SKU qablaşdırma ölçüsü, vahid və qiymət təsdiqlənmədiyi üçün B alışının RFQ-sunə dəvət edilməyib."
        ),
    },
    {
        "key": "matanat_a",
        "legal_name": '"Mətanət-A" Şirkəti',
        "brand_name": "Mətanət A",
        "tax_id": "1500288661",
        "contact_email": "info@matanata.com",
        "contact_phone": "+994 12 404 14 34",
        "notes": (
            f"[{BATCH_TAG}] Rəsmi mənbə yoxlaması: "
            "matanata.com/en/products, matanata.com/az/contacts (AZ 1052, Bakı, Nərimanov r., "
            "Əliyar Əliyev 67, mən. 86, +994 12 404 14 34, info@matanata.com); "
            "customs.gov.az/uploads/pdfcontent/import.pdf (#123, VÖEN 1500288661). "
            "A alışındakı fırça, rulo, maskalama lenti və 280 ml sanitar silikon üçün kataloqda məhsul uyğunluğu təsdiqlənmədiyi üçün təyin edilməyib."
        ),
    },
]

PURCHASES = [
    {
        "key": "A-REP",
        "warehouse_code": "REP",
        "title": "Alış A (REP): Təmir materialları",
        "notes": f"[{BATCH_TAG}:A-REP] Təmir anbarı (REP) üçün OMİD / FAB Boya təsdiqlənmiş təchizatçı ilə lokal sınaq satınalması.",
        "items": [
            {"name": "50 mm boya fırçası", "unit": "ədəd", "qty": Decimal("12")},
            {"name": "25 sm boya rulosu", "unit": "ədəd", "qty": Decimal("8")},
            {"name": "48 mm kağız maskalama lenti", "unit": "rulon", "qty": Decimal("20")},
            {"name": "280 ml ağ sanitar silikon", "unit": "tuba", "qty": Decimal("10")},
        ],
        "invites": [
            {
                "supplier_key": "omid",
                "line_indices": [0, 1, 2, 3],
                "prices": ["1.40", "4.30", "1.10", "5.80"],
                "lead_days": 3,
                "note": "NÜMUNƏ / LOKAL SINAQ QİYMƏTİ (omid.az kataloq istinadı, ƏDV daxil — real təklif/alış deyil)",
            },
        ],
        "awards": [
            {"line_index": 0, "supplier_key": "omid"},
            {"line_index": 1, "supplier_key": "omid"},
            {"line_index": 2, "supplier_key": "omid"},
            {"line_index": 3, "supplier_key": "omid"},
        ],
    },
    {
        "key": "B-CLN",
        "warehouse_code": "CLN",
        "title": "Alış B (CLN): Təmizlik ləvazimatları",
        "notes": f"[{BATCH_TAG}:B-CLN] Təmizlik anbarı (CLN) üçün Antaris (tam) və Ofisait (yalnız uyğun 1–2 sətir) lokal sınaq satınalması.",
        "items": [
            {"name": "Maye əl sabunu", "unit": "litr", "qty": Decimal("20")},
            {"name": "Döşəmə təmizləyici maye", "unit": "litr", "qty": Decimal("15")},
            {"name": "120 L zibil torbası", "unit": "rulon", "qty": Decimal("12")},
            {"name": "Mikrofiber təmizlik bezi", "unit": "ədəd", "qty": Decimal("30")},
        ],
        "invites": [
            {
                "supplier_key": "antaris",
                "line_indices": [0, 1, 2, 3],
                "prices": ["3.44", "3.90", "1.30", "8.10"],
                "lead_days": 2,
                "note": "NÜMUNƏ / LOKAL SINAQ QİYMƏTİ (antaris.az kataloq istinadı, ƏDV daxil — real təklif/alış deyil)",
            },
            {
                "supplier_key": "ofisait",
                "line_indices": [0, 1],
                "prices": ["8.73", "11.27"],
                "lead_days": 3,
                "note": "NÜMUNƏ / LOKAL SINAQ QİYMƏTİ (ofisait.az 500ml/750ml vahid uyğunluğu üzrə 1-2 sətir, ƏDV daxil — real təklif/alış deyil)",
            },
        ],
        "awards": [
            {"line_index": 0, "supplier_key": "antaris"},
            {"line_index": 1, "supplier_key": "antaris"},
            {"line_index": 2, "supplier_key": "antaris"},
            {"line_index": 3, "supplier_key": "antaris"},
        ],
    },
    {
        "key": "C-OFF",
        "warehouse_code": "OFF",
        "title": "Alış C (OFF): Ofis ləvazimatları",
        "notes": f"[{BATCH_TAG}:C-OFF] Ofis anbarı (OFF) üçün Ofisait və Antaris müqayisəli lokal sınaq satınalması.",
        "items": [
            {"name": "A4 kağız (80 qr, 500 vərəq)", "unit": "paket", "qty": Decimal("10")},
            {"name": "Mavi diyircəkli qələm", "unit": "ədəd", "qty": Decimal("30")},
            {"name": "Şəffaf yapışqan lent (skoç)", "unit": "rulon", "qty": Decimal("8")},
            {"name": "A4 arxiv qovluğu", "unit": "ədəd", "qty": Decimal("12")},
        ],
        "invites": [
            {
                "supplier_key": "ofisait",
                "line_indices": [0, 1, 2, 3],
                "prices": ["7.43", "1.24", "0.24", "3.66"],
                "lead_days": 2,
                "note": "NÜMUNƏ / LOKAL SINAQ QİYMƏTİ (ofisait.az kataloq istinadı + 18% ƏDV — real təklif/alış deyil)",
            },
            {
                "supplier_key": "antaris",
                "line_indices": [0, 1, 2, 3],
                "prices": ["11.90", "1.70", "0.70", "3.30"],
                "lead_days": 2,
                "note": "NÜMUNƏ / LOKAL SINAQ QİYMƏTİ (antaris.az kataloq istinadı, ƏDV daxil — real təklif/alış deyil)",
            },
        ],
        "awards": [
            {"line_index": 0, "supplier_key": "ofisait"},
            {"line_index": 1, "supplier_key": "ofisait"},
            {"line_index": 2, "supplier_key": "ofisait"},
            {"line_index": 3, "supplier_key": "antaris"},
        ],
    },
]


def _inspect_party_deps(party: Party) -> dict:
    roles = list(party.roles.order_by("role").values_list("role", flat=True))
    deps: dict[str, int] = {}
    for rel in Party._meta.related_objects:
        if rel.related_model._meta.app_label == "parties" and rel.related_model.__name__ == "PartyRole":
            continue
        accessor = rel.get_accessor_name()
        cnt = getattr(party, accessor).count()
        if cnt:
            deps[f"{rel.related_model.__name__}.{rel.field.name}"] = cnt
    ct = ContentType.objects.get_for_model(Party)
    ar_cnt = ApprovalRequest.objects.filter(entity_type=ct, entity_id=party.pk).count()
    if ar_cnt:
        deps["ApprovalRequest"] = ar_cnt
    audit_entity_cnt = AuditLog.objects.filter(entity_type=ct, entity_id=party.pk).count()
    if audit_entity_cnt:
        deps["AuditLog.entity"] = audit_entity_cnt
    return {
        "id": party.pk,
        "legal_name": party.legal_name,
        "brand_name": party.brand_name,
        "tax_id": party.tax_id,
        "status": party.status,
        "roles": roles,
        "legacy_resident_company_id": party.legacy_resident_company_id,
        "deps": deps,
    }


def _reconcile_old_suppliers() -> dict:
    delete_outcomes = []
    retire_outcomes = []
    with transaction.atomic():
        for pid in DELETE_IDS:
            party = Party.objects.filter(pk=pid).first()
            if party is None:
                delete_outcomes.append({"id": pid, "outcome": "already_deleted"})
                continue
            info = _inspect_party_deps(party)
            if (
                info["roles"] == [PartyRoleCode.SUPPLIER]
                and info["legacy_resident_company_id"] is None
                and info["deps"] == {}
            ):
                party.delete()
                delete_outcomes.append(
                    {"id": pid, "outcome": "deleted", "legal_name": info["legal_name"], "roles": info["roles"]}
                )
            else:
                delete_outcomes.append(
                    {"id": pid, "outcome": "preserved_difference", "snapshot": info}
                )

        for pid in RETIRE_IDS:
            party = Party.objects.filter(pk=pid).first()
            if party is None:
                retire_outcomes.append({"id": pid, "outcome": "missing"})
                continue
            info = _inspect_party_deps(party)
            if (
                info["roles"] == [PartyRoleCode.SUPPLIER]
                and info["legacy_resident_company_id"] is None
            ):
                changed = party.status != PartyStatus.INACTIVE
                if changed:
                    party.status = PartyStatus.INACTIVE
                    party.save(update_fields=["status"])
                retire_outcomes.append(
                    {
                        "id": pid,
                        "outcome": "marked_inactive" if changed else "already_inactive",
                        "legal_name": party.legal_name,
                        "status": party.status,
                        "roles": info["roles"],
                        "deps": info["deps"],
                    }
                )
            else:
                retire_outcomes.append(
                    {"id": pid, "outcome": "preserved_difference", "snapshot": info}
                )
    return {"deleted": delete_outcomes, "retired": retire_outcomes}


def _pick_actors():
    User = get_user_model()
    supply_actor = (
        User.objects.filter(username="desk", is_active=True).first()
        or next(
            (
                u
                for u in User.objects.filter(is_active=True).order_by("id")
                if user_has_permission(u, "supply.head")
                and user_has_permission(u, "procurement.edit")
                and user_has_permission(u, "warehouse.edit")
            ),
            None,
        )
    )
    mgmt_actor = (
        User.objects.filter(username="manager", is_active=True).first()
        or next(
            (
                u
                for u in User.objects.filter(is_active=True).order_by("id")
                if u.role == "management" and user_has_permission(u, "approval.decide")
            ),
            None,
        )
    )
    if supply_actor is None or mgmt_actor is None:
        raise RuntimeError("Gözlənilən lokal test istifadəçiləri (desk / manager) tapılmadı.")
    return supply_actor, mgmt_actor


def _ensure_verified_suppliers(supply_actor) -> dict[str, Party]:
    by_key: dict[str, Party] = {}
    with transaction.atomic():
        for spec in VERIFIED_SUPPLIERS:
            existing = (
                Party.objects.filter(
                    roles__role=PartyRoleCode.SUPPLIER,
                    tax_id__iexact=spec["tax_id"],
                )
                .order_by("id")
                .first()
            )
            party = ProcurementService.create_or_update_supplier(
                actor=supply_actor,
                party=existing,
                legal_name=spec["legal_name"],
                brand_name=spec["brand_name"],
                tax_id=spec["tax_id"],
                contact_email=spec["contact_email"],
                contact_phone=spec["contact_phone"],
                notes=spec["notes"],
                status=PartyStatus.ACTIVE,
            )
            by_key[spec["key"]] = party
    return by_key


def _ensure_warehouses() -> dict[str, Warehouse]:
    rep, _ = Warehouse.objects.get_or_create(code="REP", defaults={"name": "Təmir-tikinti"})
    cln, _ = Warehouse.objects.get_or_create(code="CLN", defaults={"name": "Təmizlik"})
    off, off_created = Warehouse.objects.get_or_create(
        code="OFF", defaults={"name": "Ofis ləvazimatları"}
    )
    if not off_created and not (off.name or "").strip():
        off.name = "Ofis ləvazimatları"
        off.save(update_fields=["name"])
    return {"REP": rep, "CLN": cln, "OFF": off}


def _ensure_sku(spec: dict, wh: Warehouse, actor) -> SKU:
    existing = (
        SKU.objects.filter(name=spec["name"], unit=spec["unit"])
        .order_by("id")
        .first()
    )
    if existing is not None:
        ensure_sku_warehouse(sku=existing, warehouse=wh, reorder_level=0)
        return existing
    return create_sku(
        name=spec["name"],
        unit=spec["unit"],
        reorder_level=0,
        warehouses=[{"warehouse": wh, "reorder_level": 0}],
        actor=actor,
    )


def _run_purchase(spec: dict, *, wh: Warehouse, suppliers: dict[str, Party], supply_actor, mgmt_actor) -> dict:
    tag_marker = f"[{BATCH_TAG}:{spec['key']}]"
    skus = [_ensure_sku(item, wh, supply_actor) for item in spec["items"]]

    pr = PurchaseRequest.objects.filter(notes__contains=tag_marker).order_by("id").first()
    if pr is None:
        pr = ProcurementService.create_manual_pr(
            actor=supply_actor,
            title=spec["title"],
            notes=spec["notes"],
            lines=[
                {"sku_id": sku.pk, "description": sku.name, "qty": item["qty"]}
                for sku, item in zip(skus, spec["items"], strict=True)
            ],
        )

    pr_lines = list(pr.lines.select_related("sku").order_by("id"))
    rfq = pr.rfqs.order_by("id").first()
    if rfq is None:
        rfq = ProcurementService.create_rfq_from_pr(pr, actor=supply_actor)

    quotes_by_sup: dict[str, object] = {}
    for inv_spec in spec["invites"]:
        sup = suppliers[inv_spec["supplier_key"]]
        inv = (
            rfq.invitations.filter(supplier_party=sup, is_active=True)
            .prefetch_related("lines")
            .order_by("id")
            .first()
        )
        if inv is None:
            inv = ProcurementService.invite_supplier_to_rfq(
                rfq,
                supplier_party=sup,
                line_specs=[
                    {"pr_line_id": pr_lines[idx].pk, "qty": pr_lines[idx].qty}
                    for idx in inv_spec["line_indices"]
                ],
                actor=supply_actor,
                dispatch_channel=RFQDispatchChannel.MANUAL,
                dispatch_ref=f"{BATCH_TAG}-{spec['key']}-{sup.pk}",
                mark_dispatched=True,
            )
        quote = (
            rfq.quotes.filter(supplier_party=sup)
            .prefetch_related("lines")
            .order_by("id")
            .first()
        )
        if quote is None:
            responses = []
            for pos, line_idx in enumerate(inv_spec["line_indices"]):
                ln = pr_lines[line_idx]
                responses.append(
                    {
                        "pr_line_id": ln.pk,
                        "response_status": "quoted",
                        "unit_price": inv_spec["prices"][pos],
                        "qty": str(ln.qty),
                        "vat_rate": "0.18",
                        "price_includes_vat": True,
                        "lead_time_days": inv_spec["lead_days"],
                        "notes": inv_spec["note"],
                    }
                )
            quote = ProcurementService.add_rfq_quote_lines(
                rfq,
                supplier_party=sup,
                actor=supply_actor,
                invitation=inv,
                notes=inv_spec["note"],
                line_responses=responses,
            )
        quotes_by_sup[inv_spec["supplier_key"]] = quote

    # Line awards (skip any PR line already awarded actively)
    existing_awarded_line_ids = set(
        pr.line_awards.filter(is_active=True).values_list("pr_line_id", flat=True)
    )
    missing_awards = []
    for aw_spec in spec["awards"]:
        ln = pr_lines[aw_spec["line_index"]]
        if ln.pk in existing_awarded_line_ids:
            continue
        q = quotes_by_sup[aw_spec["supplier_key"]]
        ql = q.lines.get(pr_line_id=ln.pk)
        missing_awards.append({"pr_line_id": ln.pk, "quote_line_id": ql.pk, "qty": str(ln.qty)})
    if missing_awards:
        ProcurementService.award_pr_lines(pr, missing_awards, actor=supply_actor)

    # Single Management approval + PO issuance if any active awards remain unissued
    if pr.line_awards.filter(is_active=True, po_line__isnull=True).exists():
        ProcurementService.create_pos_from_awards(pr, actor=supply_actor)
        ct = ContentType.objects.get_for_model(PurchaseRequest)
        pending_reqs = list(
            ApprovalRequest.objects.filter(
                workflow_code="procurement.commitment",
                entity_type=ct,
                entity_id=pr.pk,
                status=ApprovalStatus.PENDING,
            ).order_by("id")
        )
        for req in pending_reqs:
            ApprovalService.decide(
                req,
                approved=True,
                decided_by=mgmt_actor,
                comment=f"[{BATCH_TAG}:{spec['key']}] Yerli sınaq təsdiqi",
            )
        ProcurementService.create_pos_from_awards(pr, actor=supply_actor)

    pos = list(pr.purchase_orders.select_related("supplier_party").order_by("id"))
    for po in pos:
        if po.status != POStatus.RECEIVED:
            ProcurementService.receive_po(
                po,
                warehouse=wh,
                actor=supply_actor,
                operation_key=f"{BATCH_TAG}-{spec['key']}-PO{po.pk}-R1",
                receive_mode="full",
            )
        po.refresh_from_db()
    pr.refresh_from_db()

    ct = ContentType.objects.get_for_model(PurchaseRequest)
    approvals = list(
        ApprovalRequest.objects.filter(
            workflow_code="procurement.commitment",
            entity_type=ct,
            entity_id=pr.pk,
        )
        .order_by("id")
        .values("id", "status", "payload")
    )
    return {
        "key": spec["key"],
        "warehouse": wh.code,
        "pr": pr.code,
        "pr_status": pr.status,
        "rfq": rfq.code,
        "quotes": [
            {
                "id": q.pk,
                "supplier": q.supplier_party.display_name,
                "legal_name": q.supplier_party.legal_name,
                "lines": [
                    {
                        "sku": ql.pr_line.sku.code if ql.pr_line.sku_id else "",
                        "name": ql.pr_line.description,
                        "qty": str(ql.qty),
                        "unit": ql.unit,
                        "unit_price": str(ql.unit_price),
                        "line_total": str(quote_line_amounts(ql)["gross"]),
                    }
                    for ql in q.lines.select_related("pr_line__sku").order_by("id")
                ],
            }
            for q in rfq.quotes.select_related("supplier_party").order_by("id")
        ],
        "approvals": [
            {
                "id": a["id"],
                "status": a["status"],
                "amount": (a["payload"] or {}).get("amount"),
                "currency": (a["payload"] or {}).get("currency"),
            }
            for a in approvals
        ],
        "pos": [
            {
                "code": po.code,
                "status": po.status,
                "supplier": po.supplier_party.display_name,
                "legal_name": po.supplier_party.legal_name,
                "tax_id": po.supplier_party.tax_id,
                "receipt_ops": list(
                    GoodsReceiptOperation.objects.filter(po=po)
                    .order_by("id")
                    .values_list("operation_key", flat=True)
                ),
            }
            for po in pos
        ],
    }


def _snapshot_balances() -> dict:
    out = {}
    for wh in Warehouse.objects.order_by("code"):
        rows = []
        for s in Stock.objects.filter(warehouse=wh).select_related("sku").order_by("sku__code"):
            rows.append(
                {
                    "sku_code": s.sku.code,
                    "name": s.sku.name,
                    "unit": s.sku.unit,
                    "quantity": str(s.quantity),
                    "reserved": str(s.reserved_quantity),
                }
            )
        out[wh.code] = rows
    return out


def main() -> None:
    if getattr(settings, "CP_ENV", "development") == "production":
        raise SystemExit("Blocked in production environment.")

    before_balances = _snapshot_balances()
    cleanup_report = _reconcile_old_suppliers()
    supply_actor, mgmt_actor = _pick_actors()
    suppliers = _ensure_verified_suppliers(supply_actor)
    warehouses = _ensure_warehouses()

    purchase_reports = [
        _run_purchase(
            spec,
            wh=warehouses[spec["warehouse_code"]],
            suppliers=suppliers,
            supply_actor=supply_actor,
            mgmt_actor=mgmt_actor,
        )
        for spec in PURCHASES
    ]
    after_balances = _snapshot_balances()

    report = {
        "batch_tag": BATCH_TAG,
        "actors": {
            "supply_warehouse": f"{supply_actor.username} (role={supply_actor.role})",
            "management_approver": f"{mgmt_actor.username} (role={mgmt_actor.role})",
        },
        "cleanup": cleanup_report,
        "verified_suppliers": [
            {
                "id": p.pk,
                "display_name": p.display_name,
                "legal_name": p.legal_name,
                "tax_id": p.tax_id,
                "status": p.status,
            }
            for p in suppliers.values()
        ],
        "warehouses": {
            code: {"id": w.pk, "code": w.code, "name": w.name}
            for code, w in warehouses.items()
        },
        "purchases": purchase_reports,
        "balances_before": before_balances,
        "balances_after": after_balances,
        "counts": {
            "skus": SKU.objects.count(),
            "prs": PurchaseRequest.objects.count(),
            "pos": PurchaseOrder.objects.count(),
            "receipt_ops": GoodsReceiptOperation.objects.count(),
            "stock_movements": StockMovement.objects.count(),
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

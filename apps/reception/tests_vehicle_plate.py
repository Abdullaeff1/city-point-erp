"""Optional vehicle registration plate: individual entry, Excel import, journal and export."""

import re
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from apps.accounts.models import Role
from apps.rbac.services import seed_rbac_catalog
from apps.reception.guest_list_import import (
    guest_list_template_response,
    parse_guest_list_file,
    resolve_guest_rows,
)
from apps.reception.models import GuestVisit, VisitorType, VisitStatus
from apps.reception.services import ReceptionService
from apps.residents.models import ResidentCompany

User = get_user_model()

HEADER = ["Ad", "Soyad", "Şirkət", "Tarix"]


class _Base:
    def _setup_common(self):
        seed_rbac_catalog()
        self.today = timezone.localdate()
        self.company = ResidentCompany.objects.create(name="Plate Co", slug="plate-co", status="active")
        self.vtype, _ = VisitorType.objects.get_or_create(
            code="courier", defaults={"name": "Kuryer", "sort_order": 10}
        )
        self.user = User.objects.create_user(
            username="rec-plate", email="rec-plate@test.az", password="pass12345", role=Role.RECEPTION
        )
        self.client = Client()
        self.client.force_login(self.user)

    def _walk_in_payload(self, first="Plate", last="Guest", **extra):
        data = {
            "first_name": first,
            "last_name": last,
            "company": self.company.pk,
            "visit_type": self.vtype.pk,
            "notes": "",
        }
        data.update(extra)
        return data

    def _journal(self):
        return self.client.get(reverse("erp:reception") + f"?date={self.today.isoformat()}")

    @staticmethod
    def _journal_plates(response):
        """visit pk -> text of the "Avtomobil nömrəsi" cell of its journal row."""
        panel = response.content.decode().split('id="journal-panel"', 1)[1]
        plates = {}
        for row in re.finditer(r'<tr class="[^"]*" data-guest-detail="(\d+)".*?</tr>', panel, re.S):
            cell = re.search(r'data-col="vehicle-plate"[^>]*>(.*?)</td>', row.group(0), re.S)
            plates[int(row.group(1))] = cell.group(1).strip() if cell else None
        return plates


def _xlsx(rows, name="qonaqlar.xlsx"):
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    book.save(buffer)
    buffer.seek(0)
    buffer.name = name
    return buffer


class IndividualEntryTests(_Base, TestCase):
    def setUp(self):
        self._setup_common()

    def test_form_shows_independent_option_with_hidden_plate_field(self):
        page = self.client.get(reverse("erp:reception"))
        self.assertContains(page, "Avtomobillə gəlib")
        self.assertContains(page, "Avtomobilin dövlət qeydiyyat nişanı")
        self.assertContains(page, 'id="walk-in-vehicle-wrap" hidden')
        self.assertContains(page, 'name="arrived_by_vehicle"')
        # independent from the ID-document option
        self.assertContains(page, 'id="id_id_document_held"')

    def test_guest_with_plate_keeps_it_on_the_visit_and_in_the_journal(self):
        res = self.client.post(
            reverse("erp:reception"),
            self._walk_in_payload(arrived_by_vehicle="on", vehicle_plate="10-ys-508"),
        )
        self.assertEqual(res.status_code, 302)
        visit = GuestVisit.objects.get(guest__first_name="Plate")
        self.assertEqual(visit.vehicle_plate, "10-YS-508")
        self.assertEqual(self._journal_plates(self._journal())[visit.pk], "10-YS-508")

    def test_guest_without_plate_is_registered(self):
        res = self.client.post(reverse("erp:reception"), self._walk_in_payload())
        self.assertEqual(res.status_code, 302)
        visit = GuestVisit.objects.get(guest__first_name="Plate")
        self.assertEqual(visit.status, VisitStatus.INSIDE)
        self.assertEqual(visit.vehicle_plate, "")
        self.assertEqual(self._journal_plates(self._journal())[visit.pk], "—")

    def test_option_selected_but_plate_left_blank_is_allowed(self):
        res = self.client.post(
            reverse("erp:reception"), self._walk_in_payload(arrived_by_vehicle="on", vehicle_plate="  ")
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(GuestVisit.objects.get(guest__first_name="Plate").vehicle_plate, "")

    def test_clearing_the_option_discards_hidden_plate_value(self):
        res = self.client.post(
            reverse("erp:reception"), self._walk_in_payload(vehicle_plate="99-ZZ-999")
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(GuestVisit.objects.get(guest__first_name="Plate").vehicle_plate, "")

    def test_too_long_plate_is_rejected_without_creating_a_visit(self):
        res = self.client.post(
            reverse("erp:reception"),
            self._walk_in_payload(arrived_by_vehicle="on", vehicle_plate="A" * 40),
        )
        self.assertEqual(res.status_code, 200)
        self.assertFalse(GuestVisit.objects.exists())

    def test_returning_guest_can_arrive_in_a_different_vehicle(self):
        first = ReceptionService.register_walk_in(
            fin_code="AA1234567",
            first_name="Qayıdan",
            last_name="Qonaq",
            company=self.company,
            visit_type=self.vtype,
            actor=self.user,
            vehicle_plate="10-YS-508",
        )
        ReceptionService.check_out_visit(first, actor=self.user, id_returned=True)
        second = ReceptionService.register_walk_in(
            fin_code="AA1234567",
            first_name="Qayıdan",
            last_name="Qonaq",
            company=self.company,
            visit_type=self.vtype,
            actor=self.user,
            vehicle_plate="77-AB-123",
        )
        self.assertEqual(first.guest_id, second.guest_id)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.vehicle_plate, "10-YS-508")
        self.assertEqual(second.vehicle_plate, "77-AB-123")

    def test_edit_dialog_sets_and_clears_plate(self):
        visit = ReceptionService.register_walk_in(
            fin_code="",
            first_name="Düzəliş",
            last_name="Qonaq",
            company=self.company,
            visit_type=self.vtype,
            actor=self.user,
        )
        url = reverse("erp:reception_visit_update", args=[visit.pk])
        payload = self._walk_in_payload(first="Düzəliş", last="Qonaq")
        self.client.post(url, {**payload, "arrived_by_vehicle": "on", "vehicle_plate": "AZ 123 BC"})
        visit.refresh_from_db()
        self.assertEqual(visit.vehicle_plate, "AZ 123 BC")
        self.client.post(url, {**payload, "vehicle_plate": "AZ 123 BC"})  # option cleared
        visit.refresh_from_db()
        self.assertEqual(visit.vehicle_plate, "")


class HeaderRecognitionTests(TestCase):
    def _plates(self, header):
        rows = [
            HEADER + [header],
            ["Aysel", "Bir", "Plate Co", "02.01.2026", "10-YS-508"],
        ]
        return [row["vehicle_plate"] for row in parse_guest_list_file(_xlsx(rows))]

    def test_supported_headers(self):
        for header in (
            "Avtomobil nömrəsi",
            "Avtomobil nomresi",
            "Avtomobil №",
            "Avtomobil No",
            "Avtomobilin dövlət qeydiyyat nişanı",
            "Dövlət qeydiyyat nişanı",
            "Maşın nömrəsi",
            "Masin nomresi",
            "AVTOMOBİL NÖMRƏSİ",
            "Qeydiyyat nişanı",
            "Plate",
        ):
            with self.subTest(header=header):
                self.assertEqual(self._plates(header), ["10-YS-508"])

    def test_vehicle_word_alone_in_a_header_is_not_a_plate_column(self):
        make, plate = "Avtomobil markası", "Avtomobil nömrəsi"
        base = ["Aysel Bir", "Plate Co", "02.01.2026"]
        for order in ((make, plate), (plate, make)):
            with self.subTest(order=order):
                cells = {make: "Toyota Camry", plate: "10-YS-508"}
                rows = [["Ad Soyad", "Şirkət", "Tarix", *order], [*base, *(cells[h] for h in order)]]
                parsed = parse_guest_list_file(_xlsx(rows))
                self.assertEqual([p["vehicle_plate"] for p in parsed], ["10-YS-508"])
        model_only = [
            ["Ad Soyad", "Şirkət", "Tarix", "Vehicle model"],
            [*base, "Toyota Camry"],
            ["Kamran İki", "Plate Co", "02.01.2026", "BMW 520"],
        ]
        parsed = parse_guest_list_file(_xlsx(model_only))
        self.assertEqual([p["vehicle_plate"] for p in parsed], ["", ""])

    def test_explicit_short_aliases_still_work(self):
        for header in ("DQN", "dqn", "Plate"):
            with self.subTest(header=header):
                self.assertEqual(self._plates(header), ["10-YS-508"])

    def test_nv_header_of_the_pass_list_is_recognized(self):
        for header in ("N/V", "NV", "N / V", "Nəqliyyat vasitəsi"):
            with self.subTest(header=header):
                self.assertEqual(self._plates(header), ["10-YS-508"])

    def test_unknown_header_is_recognized_by_plate_shape(self):
        rows = [
            ["Say", "Ad Soyad", "Şirkət", "Tarix", "Nömrə", "Telefon"],
            [1, "Aysel Bir", "Plate Co", "02.01.2026", "10-AS-290", "0501234567"],
            [2, "Kamran İki", "Plate Co", "02.01.2026", "77YH221", "0551112233"],
            [3, "Nigar Üç", "Plate Co", "02.01.2026", "77- ye-261", ""],
            [4, "Orxan Dörd", "Plate Co", "02.01.2026", None, ""],
        ]
        parsed = parse_guest_list_file(_xlsx(rows))
        resolved = resolve_guest_rows(
            parsed, companies=ResidentCompany.objects.none(), scheduled_for=timezone.localdate()
        )
        self.assertEqual(
            [r["vehicle_plate"] for r in resolved], ["10-AS-290", "77-YH-221", "77-YE-261", ""]
        )
        self.assertEqual(parsed[0]["phone"], "0501234567")  # the phone column is not taken

    def test_column_without_plate_shaped_values_is_not_guessed(self):
        rows = [
            ["Ad Soyad", "Şirkət", "Tarix", "Kod"],
            ["Aysel Bir", "Plate Co", "02.01.2026", "A1"],
            ["Kamran İki", "Plate Co", "02.01.2026", "B2"],
        ]
        self.assertEqual([r["vehicle_plate"] for r in parse_guest_list_file(_xlsx(rows))], ["", ""])

    def test_azerbaijani_plate_is_written_in_standard_form_anywhere_it_is_typed(self):
        from apps.reception.models import normalize_vehicle_plate

        for raw, expected in (
            ("10-YS-508", "10-YS-508"),
            ("77YH221", "77-YH-221"),
            ("77- YE-261", "77-YE-261"),
            ("10 ys 508", "10-YS-508"),
            ("10–ys–508", "10-YS-508"),  # en dash
            ("B 1234 XY", "B 1234 XY"),  # foreign: untouched
            ("00123", "00123"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_vehicle_plate(raw), expected)

    def test_pass_list_layout_with_merged_cells(self):
        """Real "Buraxılış" sheet: merged company cells, N/V column, one merged date."""
        book = Workbook()
        sheet = book.active
        sheet.append(["Say", "Adı/Soyad, Atasının adı", "Təmsil etdiyi təşkilatın adı", None, None, None, None,
                      "Struktur bölmə (BFB)", None, None, "N/V", "    Gün/Saat", None, None])
        sheet.append([None] * 14)
        sheet.append([1, "Faiq Hüseynov", "Unicapital", None, None, None, None, None, None, None,
                      "10-AS-290", timezone.localdate(), None, "14:30"])
        sheet.append([2, "Vüqar Namazov", None, None, None, None, None, None, None, None, "77YH221"])
        sheet.append([3, "Fəxri Səttarov", "INNO", None, None, None, None, None, None, None, None])
        sheet.merge_cells("C1:G1")
        sheet.merge_cells("L3:M5")
        for row in (3, 4, 5):
            sheet.merge_cells(f"C{row}:G{row}")
        buffer = BytesIO()
        book.save(buffer)
        buffer.seek(0)
        buffer.name = "buraxilis.xlsx"
        parsed = parse_guest_list_file(buffer)
        self.assertEqual([p["first_name"] for p in parsed], ["Faiq", "Vüqar", "Fəxri"])
        self.assertEqual([p["vehicle_plate"] for p in parsed], ["10-AS-290", "77YH221", ""])
        self.assertTrue(all(p["scheduled_for"] == timezone.localdate() for p in parsed))

    def test_telephone_number_header_is_not_a_plate(self):
        rows = [HEADER + ["Telefon nömrəsi"], ["Aysel", "Bir", "Plate Co", "02.01.2026", "0501234567"]]
        parsed = parse_guest_list_file(_xlsx(rows))[0]
        self.assertEqual(parsed["vehicle_plate"], "")
        self.assertEqual(parsed["phone"], "0501234567")

    def test_plate_is_read_as_text_and_keeps_leading_zeros_and_foreign_format(self):
        rows = [
            HEADER + ["Avtomobil nömrəsi"],
            ["A", "Bir", "Plate Co", "02.01.2026", "00123"],
            ["B", "İki", "Plate Co", "02.01.2026", "b 1234 xy"],
            ["C", "Üç", "Plate Co", "02.01.2026", 4567],
            ["D", "Dörd", "Plate Co", "02.01.2026", None],
        ]
        parsed = parse_guest_list_file(_xlsx(rows))
        resolved = resolve_guest_rows(
            parsed, companies=ResidentCompany.objects.none(), scheduled_for=timezone.localdate()
        )
        self.assertEqual([r["vehicle_plate"] for r in resolved], ["00123", "B 1234 XY", "4567", ""])

    def test_sample_template_has_plate_column_and_round_trips(self):
        sheet = load_workbook(BytesIO(guest_list_template_response().content)).active
        self.assertEqual(sheet.cell(1, 6).value, "Avtomobil nömrəsi")
        self.assertEqual(sheet.cell(2, 6).value, "10-YS-508")
        self.assertEqual(sheet.cell(3, 6).number_format, "@")  # typed plates stay text
        buffer = BytesIO(guest_list_template_response().content)
        buffer.name = "qonaq-siyahisi.xlsx"
        self.assertEqual(parse_guest_list_file(buffer)[0]["vehicle_plate"], "10-YS-508")

    def test_over_long_plate_marks_row_as_error(self):
        parsed = parse_guest_list_file(
            _xlsx([HEADER + ["Avtomobil nömrəsi"], ["A", "Bir", "Plate Co", "02.01.2026", "X" * 40]])
        )
        company = ResidentCompany.objects.create(name="Plate Co", slug="plate-co", status="active")
        rows = resolve_guest_rows(
            parsed,
            companies=ResidentCompany.objects.filter(pk=company.pk),
            scheduled_for=timezone.localdate(),
        )
        self.assertIn("Avtomobil nömrəsi", rows[0]["error"])


class BulkImportFlowTests(_Base, TestCase):
    PLATES = {
        "Aysel": "10-YS-508",
        "Kamran": "10-YS-508",  # shared vehicle
        "Nigar": "",  # blank
        "Orxan": "00123",
        "Leyla": "B 1234 XY",  # foreign format with spaces
    }

    def setUp(self):
        self._setup_common()
        self.day = self.today.strftime("%d.%m.%Y")

    def _upload(self, rows):
        return self.client.post(
            reverse("erp:reception_guest_list_preview"),
            {"guest_list": _xlsx(rows), "list_date": self.today.isoformat()},
        )

    def _group_rows(self):
        return [HEADER + ["Avtomobil nömrəsi"]] + [
            [name, "Qrup", "Plate Co", self.day, plate or None] for name, plate in self.PLATES.items()
        ]

    def _plates_by_name(self):
        return {
            v.guest.first_name: v.vehicle_plate
            for v in GuestVisit.objects.filter(list_import__isnull=False).select_related("guest")
        }

    def _journal_by_name(self):
        by_pk = self._journal_plates(self._journal())
        return {
            v.guest.first_name: by_pk[v.pk]
            for v in GuestVisit.objects.filter(list_import__isnull=False).select_related("guest")
        }

    def test_preview_shows_each_plate_beside_its_guest(self):
        page = self.client.get(self._upload(self._group_rows()).url)
        html = page.content.decode()
        items = re.findall(r'<li class="empty-pad".*?</li>', html, re.S)
        self.assertEqual(len(items), len(self.PLATES))
        for item in items:
            name = re.search(r"<strong>(\w+)", item).group(1)
            plate = re.search(r"data-preview-plate>(.*?)</span>", item)
            expected = self.PLATES[name].upper()
            self.assertEqual(plate.group(1) if plate else "", expected, name)

    def test_plates_survive_saving_check_in_and_page_refresh(self):
        self.client.get(self._upload(self._group_rows()).url)
        saved = self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "save"})
        self.assertEqual(saved.status_code, 302)

        expected = {name: plate.upper() for name, plate in self.PLATES.items()}
        self.assertEqual(self._plates_by_name(), expected)
        shown = {name: plate or "—" for name, plate in expected.items()}
        self.assertEqual(self._journal_by_name(), shown)

        batch = GuestVisit.objects.filter(list_import__isnull=False).first().list_import
        self.client.post(reverse("erp:reception_guest_list_check_in", args=[batch.pk]))
        self.assertFalse(
            GuestVisit.objects.filter(list_import=batch).exclude(status=VisitStatus.INSIDE).exists()
        )
        self.assertEqual(self._plates_by_name(), expected)
        self.assertEqual(self._journal_by_name(), shown)
        self.assertEqual(self._journal_by_name(), shown)  # second request = refresh

    def test_single_check_in_from_journal_keeps_the_saved_plate(self):
        self.client.get(self._upload(self._group_rows()).url)
        self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "save"})
        visit = GuestVisit.objects.select_related("guest").get(guest__first_name="Orxan")
        res = self.client.post(
            reverse("erp:reception_status", args=[visit.pk]), {"action": "checkin"}
        )
        self.assertEqual(res.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, VisitStatus.INSIDE)
        self.assertEqual(visit.vehicle_plate, "00123")
        self.assertEqual(self._journal_plates(self._journal())[visit.pk], "00123")

    def test_older_excel_without_plate_column_still_imports(self):
        rows = [HEADER, ["Köhnə", "Fayl", "Plate Co", self.day], ["İkinci", "Fayl", "Plate Co", self.day]]
        page = self.client.get(self._upload(rows).url)
        self.assertNotContains(page, "data-preview-plate")
        saved = self.client.post(reverse("erp:reception_guest_list_confirm"), {"action": "save"})
        self.assertEqual(saved.status_code, 302)
        visits = GuestVisit.objects.filter(list_import__isnull=False)
        self.assertEqual(visits.count(), 2)
        self.assertEqual({v.vehicle_plate for v in visits}, {""})
        self.assertEqual(set(self._journal_plates(self._journal()).values()), {"—"})


class JournalLayoutAndExportTests(_Base, TestCase):
    def setUp(self):
        self._setup_common()
        self.with_plate = ReceptionService.register_walk_in(
            fin_code="",
            first_name="Nömrəli",
            last_name="Qonaq",
            company=self.company,
            visit_type=self.vtype,
            actor=self.user,
            vehicle_plate="10-YS-508",
        )
        self.without_plate = ReceptionService.register_walk_in(
            fin_code="",
            first_name="Nömrəsiz",
            last_name="Qonaq",
            company=self.company,
            visit_type=self.vtype,
            actor=self.user,
        )

    def test_journal_plate_column_replaces_access_and_stays_on_one_line(self):
        html = self._journal().content.decode()
        head = html.split("<thead>", 1)[1].split("</thead>", 1)[0]
        labels = re.findall(r"<th[^>]*>(.*?)</th>", head, re.S)
        labels = [label.strip() for label in labels]
        self.assertNotIn("Access", labels)
        self.assertNotIn("Keçid", labels)
        self.assertEqual(labels.count("Avtomobil №"), 1)
        # takes the old Access slot: right after "Vəsiqə", before "Qeyd"
        self.assertEqual(labels[labels.index("Vəsiqə") + 1], "Avtomobil №")
        self.assertEqual(labels[labels.index("Avtomobil №") + 1], "Qeyd")
        row = re.search(
            rf'<tr class="[^"]*" data-guest-detail="{self.with_plate.pk}".*?</tr>', html, re.S
        ).group(0)
        cells = re.findall(r"<td[^>]*>.*?</td>", row, re.S)
        plate_cell = next(cell for cell in cells if 'data-col="vehicle-plate"' in cell)
        self.assertIn("cp-cell-clip", plate_cell)  # journal CSS: nowrap + ellipsis
        self.assertIn("10-YS-508", plate_cell)
        # header and cell counts match (colspan of the empty-state row stays correct)
        self.assertEqual(len(cells), len(labels))

    def test_export_contains_plate_column(self):
        res = self.client.get(
            reverse("erp:reception_export") + f"?range=today&date={self.today.isoformat()}"
        )
        sheet = load_workbook(BytesIO(res.content)).active
        header_row = next(r for r in range(1, 12) if sheet.cell(r, 1).value == "№")
        self.assertEqual(sheet.cell(header_row, 3).value, "Seriya №")
        self.assertEqual(sheet.cell(header_row, 4).value, "Avtomobil №")
        plates = {
            sheet.cell(r, 2).value: sheet.cell(r, 4).value
            for r in range(header_row + 1, sheet.max_row + 1)
            if sheet.cell(r, 2).value
        }
        self.assertEqual(plates["Nömrəli Qonaq"], "10-YS-508")
        self.assertEqual(plates["Nömrəsiz Qonaq"], "—")

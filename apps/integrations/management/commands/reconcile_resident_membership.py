"""Cari rezident üzvlüyünün dry-run uzlaşdırması (bazaya YAZMIR, AxTrax-a yalnız SELECT).

Mənbələr:
  --source mirror  ERP-dəki AxTrax güzgüsü (sonuncu uğurlu sinxron) — default
  --source live    canlı AxTrax MSSQL (yalnız oxuma; əlçatmaz ola bilər)
  --source file    --file ilə ixrac JSON-u
"""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.integrations import axtrax_membership as m
from apps.residents.membership import current_resident_companies


class Command(BaseCommand):
    help = "Cari rezident üzvlüyünün read-only müqayisəsi (dry-run)."

    def add_arguments(self, parser):
        parser.add_argument("--source", choices=("mirror", "live", "file"), default="mirror")
        parser.add_argument("--file", help="--source file üçün AxTrax ixrac JSON yolu")

    def handle(self, *args, **opts):
        source = opts["source"]
        validation_note = ""
        if source == "live":
            from apps.integrations.axtrax_mssql import fetch_people_payload

            try:
                payload = fetch_people_payload()
            except Exception as exc:  # noqa: BLE001
                raise CommandError(f"Canlı AxTrax oxunmadı (dəyişiklik edilmədi): {exc}") from exc
            try:
                snapshot = m.validate_payload(payload, live=True)
                validation_note = "doğrulama: KEÇDİ"
            except m.PeopleSyncValidationError as exc:
                snapshot = m.snapshot_from_payload(payload)
                validation_note = f"doğrulama: UĞURSUZ ({exc}) — tətbiq edilməzdi"
        elif source == "file":
            if not opts.get("file"):
                raise CommandError("--source file üçün --file lazımdır.")
            from apps.integrations.axtrax_people_sync import load_export

            snapshot = m.snapshot_from_payload(load_export(Path(opts["file"])))
            validation_note = "fayl ixracı (üzvlük yalnız təzə ixracdan tətbiq olunar)"
        else:
            snapshot = m.snapshot_from_mirror()
            validation_note = "canlı mənbə OXUNMUR — ERP-dəki son təsdiqlənmiş güzgü"

        result = m.build_decisions(snapshot)
        buckets = m.summarize(result)
        out = self.stdout.write

        out("=== DRY-RUN (bazaya heç nə yazılmadı) ===")
        out(f"Mənbə: {snapshot.source} · {validation_note}")
        out(f"Departament iyerarxiyası məlumdur: {'bəli' if snapshot.hierarchy_known else 'xeyr'}")
        listed_now = current_resident_companies().count()
        out(f"ERP-də hazırda cari siyahıda: {listed_now}")
        out("")
        out(f"1) Qaydaya uyğun (mənbədə var + ≥1 aktiv əməkdaş): {len(buckets[m.BUCKET_QUALIFIES])}")
        out(f"2) AxTrax-da var, 0 əməkdaş: {len(buckets[m.BUCKET_ZERO])}")
        for d in buckets[m.BUCKET_ZERO]:
            out(
                f"   - #{d.company.pk} {d.company.name} (dept {','.join(map(str, d.dept_ids))}, "
                f"təyin edilmiş {d.evidence.assigned_employees}, aktiv {d.evidence.enabled_employees})"
            )
        out(f"3) ERP-də var, AxTrax-da yoxdur: {len(buckets[m.BUCKET_ABSENT])}")
        for d in buckets[m.BUCKET_ABSENT]:
            out(f"   - #{d.company.pk} {d.company.name}")
        out(f"4) AxTrax-da uyğun, ERP-də yoxdur: {len(result['missing_in_erp'])}")
        for dept in result["missing_in_erp"]:
            out(f"   - dept {dept.department_id} {dept.name} ({len(dept.enabled)} aktiv əməkdaş)")
        out(f"5) Qeyri-müəyyən (birləşdirilməyib, yoxlama tələb edir): {len(result['ambiguities'])}")
        for item in result["ambiguities"]:
            who = item.get("company") or item.get("department")
            label = getattr(who, "name", "?")
            out(f"   - [{item['kind']}] {label}: {item['detail']}")
        current_after = sum(1 for d in result["decisions"] if d.eligible)
        out("")
        out(f"Nəticə (tətbiq olunsa) cari rezident sayı: {current_after}")
        changes_in = [
            d for d in result["decisions"] if d.eligible and not d.company.is_current_resident
        ]
        changes_out = [
            d for d in result["decisions"] if not d.eligible and d.company.is_current_resident
        ]
        out(f"Siyahıya qayıdardı: {len(changes_in)} · siyahıdan çıxardı: {len(changes_out)}")

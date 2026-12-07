from django.core.management.base import BaseCommand

from apps.property.ventilation import import_floor2_plan


class Command(BaseCommand):
    help = (
        "Import packaged Floor-2 ventilation base + 72 fancoil placements. "
        "Idempotent: does not duplicate devices or overwrite placement_edited rows."
    )

    def handle(self, *args, **options):
        result = import_floor2_plan()
        self.stdout.write(
            self.style.SUCCESS(
                "Floor-2 ventilation import: "
                f"plan={result['plan_id']} floor={result['floor_id']} "
                f"created={result['created_devices']} updated={result['updated_devices']} "
                f"skipped_edited={result['skipped_edited']} total={result['total_devices']}"
            )
        )

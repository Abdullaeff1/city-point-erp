from collections import Counter

from apps.property.models import Building, Floor, VentilationDevice, VentilationFloorPlan
from apps.property.ventilation import import_floor2_plan

building = Building.objects.get(code="CP")
floor = Floor.objects.get(building=building, code="F02")
print("BEFORE")
print("building", building.id, building.code, building.name)
print("floor", floor.id, floor.code, floor.name)
print("plans", VentilationFloorPlan.objects.filter(floor=floor).count())
print("devices", VentilationDevice.objects.filter(floor_plan__floor=floor).count())

result = import_floor2_plan(building=building)
print("IMPORT", result)

devices = VentilationDevice.objects.filter(floor_plan_id=result["plan_id"], is_active=True)
counts = Counter(devices.values_list("section", flat=True))
print("AFTER")
print("total", devices.count())
print("left", counts.get("left", 0))
print("centre", counts.get("centre", 0))
print("right", counts.get("right", 0))
print("edited", devices.filter(placement_edited=True).count())
print("sample66", list(devices.filter(display_label="66").values_list("equipment_code", "x", "y")))

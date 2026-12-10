from pathlib import Path
import json
import numpy as np
from PIL import Image

root = Path(r"D:\city point system\artifacts\ventilation-floor-2")
base = Image.open(root / "base.png").convert("RGB")
devs = json.load(open(root / "devices.json", encoding="utf-8"))["devices"]
out = root / "browser-verify"
out.mkdir(exist_ok=True)

samples = {
    "156": "left",
    "71": "centre",
    "421": "right",
    "169": "left-seam",
    "66": "centre-rightish",
    "416": "right-seam",
}
by_id = {d["id"]: d for d in devs}
for sid, tag in samples.items():
    d = by_id[sid]
    x, y = int(d["x"]), int(d["y"])
    r = 40
    crop = base.crop((max(0, x - r), max(0, y - r), min(base.width, x + r), min(base.height, y + r)))
    crop.save(out / f"base-around-{sid}.png")
    a = np.array(crop)
    white = ((a[:, :, 0] > 245) & (a[:, :, 1] > 245) & (a[:, :, 2] > 245)).mean()
    blue = ((a[:, :, 2] > a[:, :, 0] + 30) & (a[:, :, 2] > a[:, :, 1] + 20) & (a[:, :, 2] > 100)).mean()
    print(sid, tag, f"white={white:.3f}", f"blue={blue:.3f}", "pos", x, y)

for name, x0 in [("seam-LC", 688), ("seam-CR", 1917)]:
    crop = base.crop((x0 - 80, 200, x0 + 80, 700))
    crop.save(out / f"{name}-tall.png")
    print(name, crop.size)

full = base.copy()
full.thumbnail((1600, 600))
full.save(out / "full-floor-base.png")
print("base size", base.size)

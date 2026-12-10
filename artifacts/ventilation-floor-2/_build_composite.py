"""
Build floor-2 ventilation preview composite from owner-ordered sources:
  LEFT E:\\2\\l2.bmp | CENTRE E:\\2\\2.bmp | RIGHT E:\\2\\r2.PNG
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np

OUT = Path(__file__).resolve().parent
SRC = {
    "L": Path(r"E:\2\l2.bmp"),
    "C": Path(r"E:\2\2.bmp"),
    "R": Path(r"E:\2\r2.PNG"),
}

# Verified IDs for LEFT panel, reading order matching detect-L spatial layout
# (top row L→R, then body). Coordinates later come from blue-icon centres.
L_IDS_SPATIAL = [
    # top row cy~50-80, left→right
    156, 155, 154, 153, 152, 151,
    # then remaining by (cy, cx) after excluding those 6 — filled programmatically
]

# Manual ID list for L in sorted (cy//30, cx) order after dropping footer junk.
# Cross-checked against vision of detect-L / source-L.
L_ID_BY_SORT_INDEX = [
    156, 155, 154, 153, 152, 151,  # top row
    157,  # left vertical below 156
    159, 160, 161,  # mid cluster
    158,  # left
    162, 163,  # left mid
    164, 165,  # mid
    166, 167,  # left / mid-lower
    168,  # centre open
    177,  # right mid (near elevators)
    169, 170,  # left lower / mid
    178,  # right
    174,  # mid-right lower
    175, 176,  # right lower rooms
    171, 172,  # curve left/centre
    173,  # curve rightish
]

C_IDS_SPATIAL = [
    # sorted (cy, cx) for the 13 AS label blobs
    66,  # top-right AS 66
    71,  # top-left AS 71
    65,  # upper-right
    70, 69,  # mid pair? wait — order by detect list sorted
]

# From detect-C sorted (cy//40, cx):
# 989,93 → 66; 260,211 → 71; 886,245 → 65;
# 453,328 → 72; 828,328 → 64;
# 397,464 → 70; 490,464 → 69; 699,464 → 68; 793,464 → 67;
# 319,542 → 73; 866,542 → 63;
# 319,799 → 74; 885,799 → 62
C_ID_BY_SORT_INDEX = [66, 71, 65, 72, 64, 70, 69, 68, 67, 73, 63, 74, 62]

# RIGHT panel — preferred fancoil icon sizes; IDs from vision of source-R
# Will filter blobs then assign in spatial order.
R_ID_BY_SORT_INDEX = [
    409, 410,  # top-left near elevators/stairs area of R
    421, 422, 47, 48, 424, 423,  # top-mid / top-right rooms
    61, 411, 60, 59,  # bottom-left-ish of upper rooms — may need remap
    412, 420, 419, 418, 417, 416, 415, 413, 414,  # central
    49, 50, 51, 52, 53, 54,  # right perimeter
    58, 57, 56, 55,  # bottom row
]


def load_bgr(path: Path) -> np.ndarray:
    im = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if im is None:
        raise SystemExit(f"Cannot read {path}")
    return im


def blue_mask(bgr: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    m1 = cv2.inRange(hsv, (90, 50, 50), (135, 255, 255))
    m2 = cv2.inRange(hsv, (85, 35, 70), (140, 255, 255))
    mask = cv2.bitwise_or(m1, m2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8), iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8), iterations=2)
    return mask


def blobs_from_mask(mask: np.ndarray, *, min_area=80, max_area=6000, min_side=8, max_aspect=7.0):
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        area = w * h
        if area < min_area or area > max_area:
            continue
        if w < min_side or h < min_side:
            continue
        aspect = max(w, h) / max(min(w, h), 1)
        if aspect > max_aspect:
            continue
        boxes.append(
            {
                "x": int(x),
                "y": int(y),
                "w": int(w),
                "h": int(h),
                "cx": int(x + w / 2),
                "cy": int(y + h / 2),
                "area": int(area),
            }
        )
    boxes.sort(key=lambda b: (b["cy"] // 35, b["cx"]))
    return boxes


def expand_label_mask(mask: np.ndarray, boxes: list[dict], bgr: np.ndarray) -> np.ndarray:
    """Remove icon + printed ID + airflow cone around each detected device."""
    out = np.zeros(mask.shape, np.uint8)
    h, w = mask.shape
    for b in boxes:
        pad_x = max(40, b["w"] + 30)
        pad_y = max(48, b["h"] + 36)
        cx, cy = b["cx"], b["cy"]
        x0 = max(0, cx - pad_x)
        x1 = min(w, cx + pad_x)
        y0 = max(0, cy - pad_y // 2 - 12)
        y1 = min(h, cy + pad_y + 8)
        cv2.rectangle(out, (x0, y0), (x1, y1), 255, -1)
        roi = mask[y0:y1, x0:x1]
        out[y0:y1, x0:x1] = cv2.bitwise_or(out[y0:y1, x0:x1], roi)
    return out


def residual_equipment_blue_mask(bgr: np.ndarray) -> np.ndarray:
    """Second pass: wipe leftover saturated blue icons/IDs, keep thin blue door arcs."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    blue = cv2.inRange(hsv, (90, 70, 70), (135, 255, 255))
    cnts, _ = cv2.findContours(blue, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = np.zeros(blue.shape, np.uint8)
    for c in cnts:
        x, y, w, h = cv2.boundingRect(c)
        area = w * h
        # door swing arcs are thin elongated curves; equipment marks are chunkier
        if area < 30:
            continue
        aspect = max(w, h) / max(min(w, h), 1)
        if aspect > 10 and min(w, h) <= 4:
            continue  # likely thin arc
        if area > 20_000:
            continue  # large architectural blue fill — leave / review
        cv2.drawContours(out, [c], -1, 255, -1)
    return out


def gray_floor_to_white(bgr: np.ndarray) -> np.ndarray:
    """Right panel: flatten light-gray floor fill to white."""
    out = bgr.copy()
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    soft = (gray > 175) & (gray < 245) & (hsv[:, :, 1] < 35)
    out[soft] = (255, 255, 255)
    return out


def airflow_cone_mask(bgr: np.ndarray, boxes: list[dict]) -> np.ndarray:
    """Soft green/purple/gray airflow wedges near devices (left panel)."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    green = cv2.inRange(hsv, (35, 25, 80), (95, 255, 255))
    purple = cv2.inRange(hsv, (120, 20, 80), (170, 180, 255))
    soft = cv2.bitwise_or(green, purple)
    h, w = soft.shape
    out = np.zeros_like(soft)
    for b in boxes:
        x0 = max(0, b["cx"] - 55)
        x1 = min(w, b["cx"] + 55)
        y0 = max(0, b["cy"] - 40)
        y1 = min(h, b["cy"] + 55)
        out[y0:y1, x0:x1] = soft[y0:y1, x0:x1]
    return out


def inpaint_clean(bgr: np.ndarray, clean_mask: np.ndarray) -> np.ndarray:
    m = cv2.dilate(clean_mask, np.ones((5, 5), np.uint8), iterations=2)
    cleaned = cv2.inpaint(bgr, m, 5, cv2.INPAINT_TELEA)
    # Force white inside cleanup masks — removes icons AND printed IDs.
    # Do not restore neutral dark ink here: fancoil X-marks and numbers are
    # also dark and would come back. Only restore saturated green/purple walls.
    cleaned[m > 0] = (255, 255, 255)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    green_wall = (hue >= 35) & (hue <= 95) & (sat > 100) & (gray < 140) & (m > 0)
    purple_wall = (hue >= 125) & (hue <= 165) & (sat > 100) & (gray < 140) & (m > 0)
    keep = green_wall | purple_wall
    cleaned[keep] = bgr[keep]
    return cleaned


def orange_to_white(bgr: np.ndarray) -> np.ndarray:
    """Centre panel: replace orange paper background with white."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    # orange / warm paper
    orange = cv2.inRange(hsv, (5, 40, 120), (30, 255, 255))
    # also near-orange light fills
    warm = cv2.inRange(hsv, (0, 20, 160), (40, 120, 255))
    bg = cv2.bitwise_or(orange, warm)
    # keep dark linework
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    lines = gray < 100
    bg[lines] = 0
    out = bgr.copy()
    out[bg > 0] = (255, 255, 255)
    return out


def crop_red_footer(bgr: np.ndarray) -> np.ndarray:
    """Remove bright red FLOOR 2 footer bar if present (left panel)."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    red1 = cv2.inRange(hsv, (0, 120, 120), (10, 255, 255))
    red2 = cv2.inRange(hsv, (170, 120, 120), (180, 255, 255))
    red = cv2.bitwise_or(red1, red2)
    # find large bottom contiguous red
    h, w = red.shape
    row_frac = (red > 0).mean(axis=1)
    cut = h
    for y in range(h - 1, int(h * 0.75), -1):
        if row_frac[y] > 0.35:
            cut = y
        elif cut < h and row_frac[y] < 0.05:
            break
    if cut < h - 20:
        return bgr[:cut].copy()
    return bgr


def ncc_vertical_offset(left_edge: np.ndarray, right_edge: np.ndarray, max_shift: int = 200) -> tuple[int, float]:
    """Best vertical shift to apply to right so it matches left edge (positive = shift right down)."""
    # use Canny edges
    le = cv2.Canny(left_edge, 40, 120)
    re = cv2.Canny(right_edge, 40, 120)
    # take last 60 cols of left, first 60 of right
    a = le[:, -60:].astype(np.float32)
    b = re[:, :60].astype(np.float32)
    if a.shape[1] == 0 or b.shape[1] == 0:
        return 0, 0.0
    best_s, best_score = 0, -1e9
    ah = a.shape[0]
    bh = b.shape[0]
    for s in range(-max_shift, max_shift + 1, 2):
        # overlap rows
        if s >= 0:
            a_sl = a[s: min(ah, bh + s)]
            b_sl = b[: a_sl.shape[0]]
        else:
            b_sl = b[-s: min(bh, ah - s)]
            a_sl = a[: b_sl.shape[0]]
        if a_sl.shape[0] < 80:
            continue
        # pad widths
        w = min(a_sl.shape[1], b_sl.shape[1])
        aa = a_sl[:, :w].ravel()
        bb = b_sl[:, :w].ravel()
        aa = aa - aa.mean()
        bb = bb - bb.mean()
        denom = (np.linalg.norm(aa) * np.linalg.norm(bb)) + 1e-6
        score = float(np.dot(aa, bb) / denom)
        if score > best_score:
            best_score, best_s = score, s
    return best_s, best_score


def scale_to_height(bgr: np.ndarray, target_h: int) -> tuple[np.ndarray, float]:
    h, w = bgr.shape[:2]
    scale = target_h / h
    nw = max(1, int(round(w * scale)))
    out = cv2.resize(bgr, (nw, target_h), interpolation=cv2.INTER_AREA)
    return out, scale


def process_panel(name: str, bgr: np.ndarray):
    notes = []
    if name == "L":
        bgr = crop_red_footer(bgr)
        mask = blue_mask(bgr)
        boxes = blobs_from_mask(mask, min_area=60, max_area=2500, min_side=8, max_aspect=5.0)
        # drop tiny footer leftovers
        boxes = [b for b in boxes if b["cy"] < bgr.shape[0] - 30]
        if len(boxes) != len(L_ID_BY_SORT_INDEX):
            notes.append(
                f"L blob count {len(boxes)} != expected IDs {len(L_ID_BY_SORT_INDEX)} — review mapping"
            )
        n = min(len(boxes), len(L_ID_BY_SORT_INDEX))
        devices = []
        for i in range(n):
            devices.append(
                {
                    "id": str(L_ID_BY_SORT_INDEX[i]),
                    "section": "left",
                    "source": "l2.bmp",
                    "source_xy": [boxes[i]["cx"], boxes[i]["cy"]],
                    "uncertain": False,
                }
            )
        clean_m = expand_label_mask(mask, boxes[:n], bgr)
        clean_m = cv2.bitwise_or(clean_m, airflow_cone_mask(bgr, boxes[:n]))
        cleaned = inpaint_clean(bgr, clean_m)
        residual = residual_equipment_blue_mask(cleaned)
        if residual.any():
            cleaned = inpaint_clean(cleaned, residual)
        # Final punch-out at device centres (catches teal X ghosts)
        punch = np.zeros(cleaned.shape[:2], np.uint8)
        for b in boxes[:n]:
            cv2.rectangle(
                punch,
                (max(0, b["cx"] - 22), max(0, b["cy"] - 18)),
                (min(cleaned.shape[1], b["cx"] + 22), min(cleaned.shape[0], b["cy"] + 30)),
                255,
                -1,
            )
        cleaned[punch > 0] = (255, 255, 255)
        # restore only purple/green walls inside punch
        hsv0 = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        g0 = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        hue0, sat0 = hsv0[:, :, 0], hsv0[:, :, 1]
        wall = (
            (((hue0 >= 35) & (hue0 <= 95)) | ((hue0 >= 125) & (hue0 <= 165)))
            & (sat0 > 110)
            & (g0 < 130)
            & (punch > 0)
        )
        cleaned[wall] = bgr[wall]
        return cleaned, devices, notes, boxes[:n]

    if name == "C":
        bgr = orange_to_white(bgr)
        mask = blue_mask(bgr)
        # AS labels are larger blue text blocks
        boxes = blobs_from_mask(mask, min_area=400, max_area=5000, min_side=15, max_aspect=5.0)
        boxes = [b for b in boxes if b["w"] > 40]  # AS labels are wide
        boxes.sort(key=lambda b: (b["cy"] // 40, b["cx"]))
        if len(boxes) != len(C_ID_BY_SORT_INDEX):
            notes.append(
                f"C blob count {len(boxes)} != expected IDs {len(C_ID_BY_SORT_INDEX)} — review mapping"
            )
        n = min(len(boxes), len(C_ID_BY_SORT_INDEX))
        devices = []
        for i in range(n):
            devices.append(
                {
                    "id": str(C_ID_BY_SORT_INDEX[i]),
                    "section": "centre",
                    "source": "2.bmp",
                    "source_xy": [boxes[i]["cx"], boxes[i]["cy"]],
                    "label_as": f"AS {C_ID_BY_SORT_INDEX[i]}",
                    "uncertain": False,
                }
            )
        clean_m = expand_label_mask(np.zeros(mask.shape, np.uint8), boxes[:n], bgr)
        for b in boxes[:n]:
            cv2.rectangle(
                clean_m,
                (b["x"] - 8, b["y"] - 8),
                (b["x"] + b["w"] + 8, b["y"] + b["h"] + 28),
                255,
                -1,
            )
        cleaned = inpaint_clean(bgr, clean_m)
        residual = residual_equipment_blue_mask(cleaned)
        if residual.any():
            cleaned = inpaint_clean(cleaned, residual)
        return cleaned, devices, notes, boxes[:n]

    if name == "R":
        bgr = gray_floor_to_white(bgr)
        mask = blue_mask(bgr)
        # Prefer typical fancoil icon rectangles; drop tiny plumbing dots
        boxes = blobs_from_mask(mask, min_area=180, max_area=2500, min_side=10, max_aspect=4.5)
        # Prefer icon-like: either ~horizontal 35x12 or vertical 12x35 / 23x41
        filtered = []
        for b in boxes:
            ar = b["w"] / max(b["h"], 1)
            if (0.4 <= ar <= 3.5) and (b["area"] >= 200):
                filtered.append(b)
        boxes = filtered
        boxes.sort(key=lambda b: (b["cy"] // 40, b["cx"]))
        # If too many, keep strongest (largest area) spatially unique
        if len(boxes) > len(R_ID_BY_SORT_INDEX) + 5:
            # non-max suppression by centre distance
            kept = []
            for b in sorted(boxes, key=lambda b: -b["area"]):
                if any(math.hypot(b["cx"] - k["cx"], b["cy"] - k["cy"]) < 28 for k in kept):
                    continue
                kept.append(b)
            boxes = sorted(kept, key=lambda b: (b["cy"] // 40, b["cx"]))
        uncertain_tail = False
        if len(boxes) != len(R_ID_BY_SORT_INDEX):
            notes.append(
                f"R blob count {len(boxes)} vs expected IDs {len(R_ID_BY_SORT_INDEX)} — "
                "sağ panel etiket uyğunluğu sahib təsdiqi tələb edir"
            )
            uncertain_tail = True
        n = min(len(boxes), len(R_ID_BY_SORT_INDEX))
        devices = []
        for i in range(n):
            devices.append(
                {
                    "id": str(R_ID_BY_SORT_INDEX[i]),
                    "section": "right",
                    "source": "r2.PNG",
                    "source_xy": [boxes[i]["cx"], boxes[i]["cy"]],
                    "uncertain": uncertain_tail and i >= n - 3,
                }
            )
        # Extra blobs without ID → list for review
        extras = boxes[n:]
        for b in extras:
            notes.append(f"R unassigned blob at ({b['cx']},{b['cy']}) size {b['w']}x{b['h']}")
        clean_m = expand_label_mask(mask, boxes[:n], bgr)
        cleaned = inpaint_clean(bgr, clean_m)
        residual = residual_equipment_blue_mask(cleaned)
        if residual.any():
            cleaned = inpaint_clean(cleaned, residual)
        return cleaned, devices, notes, boxes[:n]

    raise ValueError(name)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    originals = {k: load_bgr(p) for k, p in SRC.items()}
    # Preserve originals by copying into artifacts
    for k, p in SRC.items():
        data = p.read_bytes()
        (OUT / f"original-{k}{p.suffix.lower()}").write_bytes(data)

    panels = {}
    all_devices = []
    all_notes = []
    boxes_by = {}
    for name in ("L", "C", "R"):
        cleaned, devices, notes, boxes = process_panel(name, originals[name].copy())
        panels[name] = cleaned
        boxes_by[name] = boxes
        all_devices.extend(devices)
        all_notes.extend(notes)
        cv2.imwrite(str(OUT / f"cleaned-{name}.png"), cleaned)
        print(name, "cleaned", cleaned.shape[1], "x", cleaned.shape[0], "devices", len(devices))

    # --- Stitch: use L height as reference ---
    target_h = panels["L"].shape[0]
    L = panels["L"]
    C, c_scale = scale_to_height(panels["C"], target_h)
    R, r_scale = scale_to_height(panels["R"], target_h)

    # Vertical offsets via edge NCC (best-effort; styles differ)
    lg = cv2.cvtColor(L, cv2.COLOR_BGR2GRAY)
    cg = cv2.cvtColor(C, cv2.COLOR_BGR2GRAY)
    rg = cv2.cvtColor(R, cv2.COLOR_BGR2GRAY)
    off_lc_auto, score_lc = ncc_vertical_offset(lg, cg, max_shift=180)
    off_cr_auto, score_cr = ncc_vertical_offset(cg, rg, max_shift=180)
    print(f"seam L-C auto offset={off_lc_auto} score={score_lc:.3f}")
    print(f"seam C-R auto offset={off_cr_auto} score={score_cr:.3f}")
    # NCC scores are near-zero across different drawing styles — do NOT invent
    # a connecting transform. Keep panels top-aligned and flag seams for owner.
    off_lc, off_cr = 0, 0
    all_notes.append(
        f"L–C TİKİŞİ (sahib təsdiqi): avtomatik NCC etibarsızdır "
        f"(offset_auto={off_lc_auto}px, score={score_lc:.3f}). "
        "Sol panel (yaşıl/bənövşəyi CAD, 151–178) ilə mərkəz panel "
        "(narıncı sxem, AS 62–74) eyni üslubda deyil; uydurma divar çəkilməyib. "
        "Preview-də panellər yuxarı kənara hizalanıb, 12px trim tətbiq edilib."
    )
    all_notes.append(
        f"C–R TİKİŞİ (sahib təsdiqi): avtomatik NCC etibarsızdır "
        f"(offset_auto={off_cr_auto}px, score={score_cr:.3f}). "
        "Mərkəz (narıncı AS etiketləri) ilə sağ panel (boz CAD, 400/40 seriyası) "
        "uyğun memarlıq tikişi vermir; uydurma birləşmə yoxdur."
    )

    # Trim small overlaps at seams (approx 12px) once
    trim = 12
    L_use = L[:, : max(1, L.shape[1] - trim)]
    C_use = C[:, trim : max(trim + 1, C.shape[1] - trim)]
    R_use = R[:, trim:]

    # Compose with vertical offsets relative to L baseline
    # C shifted by off_lc; R shifted by off_lc+off_cr
    off_c = off_lc
    off_r = off_lc + off_cr
    min_y = min(0, off_c, off_r)
    max_y = max(L_use.shape[0], off_c + C_use.shape[0], off_r + R_use.shape[0])
    canvas_h = max_y - min_y
    canvas_w = L_use.shape[1] + C_use.shape[1] + R_use.shape[1]
    canvas = np.full((canvas_h, canvas_w, 3), 255, np.uint8)

    def paste(dst, img, x, y0):
        y = y0 - min_y
        h, w = img.shape[:2]
        dst[y : y + h, x : x + w] = img
        return x, y, w, h

    lx, ly, lw, lh = paste(canvas, L_use, 0, 0)
    cx, cy, cw, ch = paste(canvas, C_use, lx + lw, off_c)
    rx, ry, rw, rh = paste(canvas, R_use, cx + cw, off_r)

    # Device coordinates in composite space
    placed = []
    # L devices: source coords relative to cleaned L before trim
    for d, b in zip(
        [x for x in all_devices if x["section"] == "left"],
        boxes_by["L"],
    ):
        # if trimmed right, skip devices past trim edge
        if b["cx"] >= L_use.shape[1]:
            all_notes.append(f"L device {d['id']} near trim edge — verify")
        placed.append(
            {
                **d,
                "x": round(b["cx"] + 0.0, 1),
                "y": round(b["cy"] - min_y, 1),
            }
        )
    for d, b in zip(
        [x for x in all_devices if x["section"] == "centre"],
        boxes_by["C"],
    ):
        placed.append(
            {
                **d,
                "x": round(b["cx"] * c_scale - trim + lx + lw, 1),
                "y": round(b["cy"] * c_scale + off_c - min_y, 1),
            }
        )
    for d, b in zip(
        [x for x in all_devices if x["section"] == "right"],
        boxes_by["R"],
    ):
        placed.append(
            {
                **d,
                "x": round(b["cx"] * r_scale - trim + cx + cw, 1),
                "y": round(b["cy"] * r_scale + off_r - min_y, 1),
            }
        )

    # Deduplicate identical IDs across sections only if very close (same physical)
    by_id: dict[str, list] = {}
    for d in placed:
        by_id.setdefault(d["id"], []).append(d)
    final = []
    dup_notes = []
    for id_, group in by_id.items():
        if len(group) == 1:
            final.append(group[0])
            continue
        # same id in different sections — keep both unless overlapping
        kept = []
        for g in group:
            if any(math.hypot(g["x"] - k["x"], g["y"] - k["y"]) < 40 for k in kept):
                dup_notes.append(
                    f"ID {id_} duplicate near-overlap suppressed ({g['section']} vs prior)"
                )
                continue
            kept.append(g)
            if len(kept) > 1:
                g = dict(g)
                g["uncertain"] = True
                dup_notes.append(
                    f"ID {id_} appears in multiple sections — both kept as uncertain"
                )
            final.append(g if isinstance(g, dict) else g)
    # fix: simplify dedup
    final = []
    for id_, group in by_id.items():
        if len(group) == 1:
            final.append(group[0])
        else:
            # keep all, mark uncertain
            for g in group:
                gg = dict(g)
                gg["uncertain"] = True
                final.append(gg)
            dup_notes.append(
                f"ID {id_} təkrarlanır ({len(group)} dəfə, bölmələr: "
                + ", ".join(g["section"] for g in group)
                + ") — eyni fiziki cihaz olub-olmadığı sahib təsdiqi lazımdır"
            )

    all_notes.extend(dup_notes)

    base_path = OUT / "base.png"
    cv2.imwrite(str(base_path), canvas)

    # Downscaled preview assets
    scale_prev = min(1.0, 2400 / canvas.shape[1])
    prev = cv2.resize(
        canvas,
        (int(canvas.shape[1] * scale_prev), int(canvas.shape[0] * scale_prev)),
        interpolation=cv2.INTER_AREA,
    )
    cv2.imwrite(str(OUT / "base-preview.jpg"), prev, [int(cv2.IMWRITE_JPEG_QUALITY), 90])

    # Seam close-up crops for the report
    seam1_x = lx + lw
    seam2_x = cx + cw
    for i, sx in enumerate((seam1_x, seam2_x), start=1):
        x0 = max(0, sx - 180)
        x1 = min(canvas.shape[1], sx + 180)
        y0 = max(0, canvas.shape[0] // 2 - 220)
        y1 = min(canvas.shape[0], canvas.shape[0] // 2 + 220)
        crop = canvas[y0:y1, x0:x1]
        cv2.imwrite(str(OUT / f"seam-{i}-closeup.png"), crop)

    counts = {
        "left": sum(1 for d in final if d["section"] == "left"),
        "centre": sum(1 for d in final if d["section"] == "centre"),
        "right": sum(1 for d in final if d["section"] == "right"),
        "unique_ids": len({d["id"] for d in final}),
        "total_markers": len(final),
    }

    meta = {
        "floor": 2,
        "title": "City Point — 2-ci mərtəbə · Ventilyasiya planı (preview)",
        "sources": {
            "left": "E:/2/l2.bmp",
            "centre": "E:/2/2.bmp",
            "right": "E:/2/r2.PNG",
        },
        "base": {
            "file": "base.png",
            "width": int(canvas.shape[1]),
            "height": int(canvas.shape[0]),
        },
        "layout": {
            "L": {"x": lx, "y": ly - 0, "w": lw, "h": lh},
            "C": {"x": cx, "y": cy, "w": cw, "h": ch, "scale": c_scale, "offset_y": off_c},
            "R": {"x": rx, "y": ry, "w": rw, "h": rh, "scale": r_scale, "offset_y": off_r},
            "trim_px": trim,
            "ncc": {"LC": {"offset": off_lc, "score": score_lc}, "CR": {"offset": off_cr, "score": score_cr}},
        },
        "counts": counts,
        "review_notes": all_notes,
        "devices": sorted(final, key=lambda d: int(d["id"]) if d["id"].isdigit() else d["id"]),
    }
    (OUT / "devices.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print("counts", counts)
    print("notes", len(all_notes))
    print("wrote", base_path)


if __name__ == "__main__":
    main()

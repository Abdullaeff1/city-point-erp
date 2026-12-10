"""Detect blue fancoil icons and inspect seam edges for floor-2 sources."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

OUT = Path(__file__).resolve().parent
SOURCES = {
    "L": Path(r"E:\2\l2.bmp"),
    "C": Path(r"E:\2\2.bmp"),
    "R": Path(r"E:\2\r2.PNG"),
}


def detect_blue_icons(bgr: np.ndarray, name: str):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask1 = cv2.inRange(hsv, (90, 60, 60), (135, 255, 255))
    mask2 = cv2.inRange(hsv, (85, 40, 80), (140, 255, 255))
    mask = cv2.bitwise_or(mask1, mask2)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    mask = cv2.morphologyEx(
        mask,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)),
        iterations=2,
    )
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    h, w = bgr.shape[:2]
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        area = bw * bh
        if area < 40 or area > 8000:
            continue
        if bw < 6 or bh < 6:
            continue
        aspect = max(bw, bh) / max(min(bw, bh), 1)
        if aspect > 8 and min(bw, bh) < 8:
            continue
        boxes.append(
            {
                "x": int(x),
                "y": int(y),
                "w": int(bw),
                "h": int(bh),
                "cx": int(x + bw / 2),
                "cy": int(y + bh / 2),
                "area": int(area),
            }
        )
    ann = bgr.copy()
    for i, b in enumerate(boxes):
        cv2.rectangle(
            ann,
            (b["x"], b["y"]),
            (b["x"] + b["w"], b["y"] + b["h"]),
            (0, 0, 255),
            2,
        )
        cv2.putText(
            ann,
            str(i),
            (b["x"], max(12, b["y"] - 4)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.4,
            (0, 0, 255),
            1,
        )
    cv2.imwrite(str(OUT / f"detect-{name}.jpg"), ann, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    cv2.imwrite(str(OUT / f"mask-{name}.png"), mask)
    return boxes, mask


def edge_strip(gray: np.ndarray, side: str, width: int = 80) -> np.ndarray:
    h, w = gray.shape
    if side == "right":
        return gray[:, w - width :]
    if side == "left":
        return gray[:, :width]
    raise ValueError(side)


def main():
    report = {}
    images = {}
    for name, path in SOURCES.items():
        bgr = cv2.imread(str(path))
        if bgr is None:
            raise SystemExit(f"Cannot read {path}")
        images[name] = bgr
        boxes, _mask = detect_blue_icons(bgr, name)
        print(name, "size", bgr.shape[1], bgr.shape[0], "blue_blobs", len(boxes))
        for b in sorted(boxes, key=lambda b: (b["cy"] // 40, b["cx"])):
            print(f"  {name} #{boxes.index(b):02d} cx={b['cx']:4d} cy={b['cy']:4d} {b['w']}x{b['h']}")
        report[name] = {
            "width": int(bgr.shape[1]),
            "height": int(bgr.shape[0]),
            "blue_blobs": boxes,
        }

    # Save edge strips for visual seam review
    for pair, left_key, right_key in [("LC", "L", "C"), ("CR", "C", "R")]:
        left = images[left_key]
        right = images[right_key]
        lg = cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
        rg = cv2.cvtColor(right, cv2.COLOR_BGR2GRAY)
        ls = edge_strip(lg, "right", 100)
        rs = edge_strip(rg, "left", 100)
        # normalize heights for side-by-side
        h = max(ls.shape[0], rs.shape[0])

        def pad(img, hh):
            if img.shape[0] == hh:
                return img
            canvas = np.full((hh, img.shape[1]), 255, np.uint8)
            canvas[: img.shape[0]] = img
            return canvas

        combo = np.hstack([pad(ls, h), np.full((h, 8), 128, np.uint8), pad(rs, h)])
        cv2.imwrite(str(OUT / f"seam-edges-{pair}.png"), combo)
        print("wrote seam-edges", pair, combo.shape)

    (OUT / "detect-report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print("wrote detect-report.json")


if __name__ == "__main__":
    main()

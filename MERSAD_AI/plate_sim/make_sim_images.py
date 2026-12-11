#!/usr/bin/env python3
"""Plate simulation: make SYNTHETIC car photos with fictional Yemeni-style plates, plus truth.csv.

    python plate_sim/make_sim_images.py OUT_FOLDER

Deterministic (seeded). No real people, no real plates, no real cameras.
Each image is a rear view of a car on a 1280x720 frame. The plate is drawn at one of four
distances (plate width about 520, 260, 130 or 68 px), with one of six conditions (clean,
perspective angle, blur, motion, night, glare). Some far and very far shots are also saved at
640x360 (downscaled) to test small camera frames.

Three plate styles:
  ar       Arabic governorate name + digits, white plate (for example "12345  عدن")
  latin    Latin governorate name + digits, yellow plate (for example "ADEN 12345")
  capital  Arabic capital name (صنعاء or عدن) + 5 digits, white plate with a blue frame

truth.csv holds the expected plate text and the true plate box (x1, y1, x2, y2) in image pixels,
so the runner can check both where the plate is and what it reads.
These are SYNTHETIC images. They show whether the pipeline behaves as expected on these
conditions. They do NOT prove accuracy on real camera footage."""
import csv, os, random, sys

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, features

ARABIC_FONTS = [
    os.environ.get("PLATE_SIM_FONT", ""),            # optional override: any TrueType font with Arabic glyphs
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
LATIN_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]
AR_GOVS = ["عدن", "صنعاء", "تعز", "حضرموت", "الحديدة", "إب", "ذمار", "لحج", "مأرب", "أبين"]
CAPITALS = ["صنعاء", "عدن"]
LATIN_GOVS = ["ADEN", "SANAA", "TAIZ", "HODEIDAH", "IBB", "DHAMAR", "HADRAMOUT", "LAHJ", "MARIB", "ABYAN"]

STYLES = ["ar", "latin", "capital"]
DISTANCES = {"near": 1.0, "mid": 0.5, "far": 0.25, "vfar": 0.13}
CONDITIONS = ["clean", "angle", "blur", "motion", "night", "glare"]
SMALL_FRAME_CASES = {("far", "clean"), ("far", "blur"), ("vfar", "clean"), ("vfar", "blur")}
FRAME_W, FRAME_H = 1280, 720
PLATE_W, PLATE_H = 520, 150


def font(paths, size):
    """A real TrueType font only. The bitmap default font cannot shape Arabic, so a fallback would
    silently produce broken plates; stop instead."""
    for p in paths:
        if p and os.path.exists(p):
            return ImageFont.truetype(p, size)
    raise SystemExit("No TrueType font found for plate text (install fonts-noto-core or set PLATE_SIM_FONT).")


def plate_img(style, digits, gov):
    """Return the plate picture (BGR) and its text. Text is drawn with Pillow; Arabic needs raqm."""
    bg = {"ar": (250, 250, 245), "latin": (245, 235, 150), "capital": (250, 250, 245)}[style]
    im = Image.new("RGB", (PLATE_W, PLATE_H), bg)
    d = ImageDraw.Draw(im)
    d.rectangle([3, 3, PLATE_W - 4, PLATE_H - 4], outline=(10, 10, 10), width=6)
    if style == "capital":
        d.rectangle([12, 12, PLATE_W - 13, PLATE_H - 13], outline=(20, 60, 170), width=4)
    if style == "latin":
        txt, paths, kw = f"{gov} {digits}", LATIN_FONTS, {}
    else:
        kw = {"direction": "rtl", "language": "ar"} if features.check("raqm") else {}
        txt, paths = f"{digits}  {gov}", ARABIC_FONTS
    size = 88
    f = font(paths, size)
    while size > 30 and d.textlength(txt, font=f, **kw) > PLATE_W - 40:
        size -= 4
        f = font(paths, size)
    d.text((PLATE_W // 2, PLATE_H // 2), txt, font=f, fill=(10, 10, 10), anchor="mm", **kw)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def scene(plate, rnd, scale):
    """Car rear view on a 1280x720 frame. Returns the frame and the plate corners (4 x 2 float)."""
    W, H = FRAME_W, FRAME_H
    bg = np.full((H, W, 3), 95, np.uint8)
    bg[: H // 3] = (170, 150, 120)
    cv2.rectangle(bg, (0, H // 3), (W, H), (80, 80, 82), -1)
    col = rnd.choice([(40, 40, 45), (200, 200, 205), (60, 30, 25), (30, 60, 30), (120, 120, 125)])
    cx, cy = W // 2 + rnd.randint(-80, 80), int(H * 0.52)
    cv2.rectangle(bg, (cx - 330, cy - 230), (cx + 330, cy + 150), col, -1)
    cv2.rectangle(bg, (cx - 250, cy - 200), (cx + 250, cy - 90), (25, 25, 30), -1)
    cv2.rectangle(bg, (cx - 320, cy + 30), (cx - 230, cy + 80), (30, 30, 200), -1)
    cv2.rectangle(bg, (cx + 230, cy + 30), (cx + 320, cy + 80), (30, 30, 200), -1)
    pw2, ph2 = int(PLATE_W * scale), int(PLATE_H * scale)
    pl = cv2.resize(plate, (pw2, ph2), interpolation=cv2.INTER_AREA)
    x0, y0 = cx - pw2 // 2, cy + 20
    bg[y0:y0 + ph2, x0:x0 + pw2] = pl
    corners = np.float32([[x0, y0], [x0 + pw2, y0], [x0 + pw2, y0 + ph2], [x0, y0 + ph2]])
    return bg, corners


def angle_view(img, corners, deg):
    """Tilt the whole frame like a camera looking from the side. Corners move with the picture."""
    H, W = img.shape[:2]
    src = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    k = np.tan(np.radians(deg)) * H * 0.2
    dst = np.float32([[0, k], [W, 0], [W, H], [0, H - k]])
    M = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(img, M, (W, H), borderMode=cv2.BORDER_REPLICATE)
    return out, cv2.perspectiveTransform(corners.reshape(-1, 1, 2), M).reshape(4, 2)


def variant(img, kind, seed):
    if kind == "blur":
        img = cv2.GaussianBlur(img, (0, 0), 2.2)
    elif kind == "motion":
        k = np.zeros((9, 9), np.float32)
        k[4, :] = 1 / 9
        img = cv2.filter2D(img, -1, k)
    elif kind == "night":
        img = (img.astype(np.float32) * 0.28).clip(0, 255).astype(np.uint8)
        noise = np.random.RandomState(seed).normal(0, 9, img.shape)
        img = (img + noise).clip(0, 255).astype(np.uint8)
    elif kind == "glare":
        ov = np.zeros_like(img, np.float32)
        cv2.circle(ov, (img.shape[1] // 2 + 150, img.shape[0] // 2 + 80), 160, (140, 140, 140), -1)
        img = (img.astype(np.float32) + cv2.GaussianBlur(ov, (0, 0), 60)).clip(0, 255).astype(np.uint8)
    return img


def make_case(style, digits, gov, dist, cond, rnd):
    text = f"{gov} {digits}"
    plate = plate_img(style, digits, gov)
    img, corners = scene(plate, rnd, DISTANCES[dist])
    if cond == "angle":
        img, corners = angle_view(img, corners, rnd.choice([10, 14, 18]))
    img = variant(img, cond, rnd.randint(0, 99999))
    return img, corners, text


def bbox_of(corners, W, H):
    x1, y1 = np.clip(corners[:, 0].min(), 0, W - 1), np.clip(corners[:, 1].min(), 0, H - 1)
    x2, y2 = np.clip(corners[:, 0].max(), 0, W), np.clip(corners[:, 1].max(), 0, H)
    return int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    if not features.check("raqm"):
        raise SystemExit("Pillow was built without raqm: Arabic plates would be drawn wrongly. Stop.")
    out = os.path.abspath(sys.argv[1])
    img_dir = os.path.join(out, "images")
    os.makedirs(img_dir, exist_ok=True)
    rnd = random.Random(2026)
    rows = []
    idx = 0
    for style in STYLES:
        for dist in DISTANCES:
            for cond in CONDITIONS:
                idx += 1
                if style == "capital":
                    gov = rnd.choice(CAPITALS)
                elif style == "latin":
                    gov = rnd.choice(LATIN_GOVS)
                else:
                    gov = rnd.choice(AR_GOVS)
                digits = str(rnd.randint(10000, 99999))
                img, corners, text = make_case(style, digits, gov, dist, cond, rnd)
                base = f"{idx:03d}_{style}_{dist}_{cond}"
                H, W = img.shape[:2]
                name = f"{base}_{W}.jpg"
                cv2.imwrite(os.path.join(img_dir, name), img, [cv2.IMWRITE_JPEG_QUALITY, 90])
                rows.append([name, style, text, dist, cond, W, *bbox_of(corners, W, H)])
                if (dist, cond) in SMALL_FRAME_CASES:
                    small = cv2.resize(img, (640, 360), interpolation=cv2.INTER_AREA)
                    sc = corners * np.float32([640.0 / W, 360.0 / H])
                    name2 = f"{base}_640.jpg"
                    cv2.imwrite(os.path.join(img_dir, name2), small, [cv2.IMWRITE_JPEG_QUALITY, 90])
                    rows.append([name2, style, text, dist, cond, 640, *bbox_of(sc, 640, 360)])
    with open(os.path.join(out, "truth.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "style", "plate_text", "distance", "condition", "frame_w", "x1", "y1", "x2", "y2"])
        w.writerows(rows)
    print(f"wrote {len(rows)} synthetic images to {img_dir}; truth in {os.path.join(out, 'truth.csv')}")
    print(f"raqm (Arabic shaping) available: {features.check('raqm')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

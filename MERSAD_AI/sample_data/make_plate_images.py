#!/usr/bin/env python3
"""Generate SYNTHETIC test photos of car rear ends with a license plate (fictional plate numbers),
plus labels.csv for  measure_accuracy.py. Deterministic (seeded). No real people or real plates.

    python sample_data/make_plate_images.py [out_folder]      (default: sample_data/plates)

Needs Pillow + OpenCV + numpy. Arabic text needs Pillow with raqm (the normal Windows wheel has it).
These are SYNTHETIC images: they test that the pipeline runs and reads clean plates under blur,
angle, night and low resolution. They do NOT prove accuracy on real cameras: use real photos for that."""
import csv, os, random, sys
import cv2, numpy as np
from PIL import Image, ImageDraw, ImageFont, features

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = [
    r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\tahomabd.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf", "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
GOVS = ["عدن", "صنعاء", "تعز", "حضرموت", "الحديدة", "إب", "ذمار", "لحج", "مأرب", "أبين"]


def font(size):
    for p in FONTS:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def plate_img(gov, digits, w=520, h=150):
    im = Image.new("RGB", (w, h), (250, 250, 245))
    d = ImageDraw.Draw(im)
    d.rectangle([3, 3, w - 4, h - 4], outline=(10, 10, 10), width=6)
    kw = {"direction": "rtl", "language": "ar"} if features.check("raqm") else {}
    txt = f"{digits}  {gov}"
    size = 88
    f = font(size)
    while size > 30 and d.textlength(txt, font=f, **kw) > w - 40:   # long governorate names must fit inside the plate
        size -= 4
        f = font(size)
    d.text((w // 2, h // 2), txt, font=f, fill=(10, 10, 10), anchor="mm", **kw)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def scene(plate, rnd, W=1280, H=720, scale=1.0):
    bg = np.full((H, W, 3), 95, np.uint8)
    bg[: H // 3] = (170, 150, 120)
    cv2.rectangle(bg, (0, H // 3), (W, H), (80, 80, 82), -1)
    col = rnd.choice([(40, 40, 45), (200, 200, 205), (60, 30, 25), (30, 60, 30), (120, 120, 125)])
    cx, cy = W // 2 + rnd.randint(-80, 80), int(H * 0.52)
    cv2.rectangle(bg, (cx - 330, cy - 230), (cx + 330, cy + 150), col, -1)
    cv2.rectangle(bg, (cx - 250, cy - 200), (cx + 250, cy - 90), (25, 25, 30), -1)
    cv2.rectangle(bg, (cx - 320, cy + 30), (cx - 230, cy + 80), (30, 30, 200), -1)
    cv2.rectangle(bg, (cx + 230, cy + 30), (cx + 320, cy + 80), (30, 30, 200), -1)
    ph, pw = plate.shape[:2]
    pw2, ph2 = int(pw * scale), int(ph * scale)
    pl = cv2.resize(plate, (pw2, ph2))
    x0, y0 = cx - pw2 // 2, cy + 20
    bg[y0:y0 + ph2, x0:x0 + pw2] = pl
    return bg, (x0, y0, pw2, ph2)


def persp(img, box, deg):
    x, y, w, h = box
    H, W = img.shape[:2]
    s = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    k = np.tan(np.radians(deg)) * h * 0.6
    d = np.float32([[0, k], [W, 0], [W, H], [0, H - k]])
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(s, d), (W, H), borderMode=cv2.BORDER_REPLICATE)


def variant(img, kind, rnd):
    if kind == "blur":
        img = cv2.GaussianBlur(img, (0, 0), 2.2)
    elif kind == "motion":
        k = np.zeros((9, 9), np.float32); k[4, :] = 1 / 9
        img = cv2.filter2D(img, -1, k)
    elif kind == "night":
        img = (img.astype(np.float32) * 0.28).clip(0, 255).astype(np.uint8)
        img = (img + np.random.RandomState(rnd.randint(0, 9999)).normal(0, 9, img.shape)).clip(0, 255).astype(np.uint8)
    elif kind == "glare":
        ov = np.zeros_like(img, np.float32)
        cv2.circle(ov, (img.shape[1] // 2 + 150, img.shape[0] // 2 + 80), 160, (140, 140, 140), -1)
        img = (img.astype(np.float32) + cv2.GaussianBlur(ov, (0, 0), 60)).clip(0, 255).astype(np.uint8)
    return img


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "plates")
    os.makedirs(out, exist_ok=True)
    rnd = random.Random(2026)
    kinds = ["clean", "clean", "angle", "blur", "motion", "night", "glare", "small"]
    rows = []
    veh = []
    vf = os.path.join(HERE, "vehicles.csv")           # same plates as the vehicles register, so a photo of a wanted car raises the alert
    if os.path.exists(vf):
        with open(vf, encoding="utf-8-sig") as f:
            veh = [(r[1], r[0]) for r in list(csv.reader(f))[1:]]
    for i in range(48):
        if veh:
            gov, digits = veh[i % len(veh)]
        else:
            gov, digits = GOVS[i % len(GOVS)], str(rnd.randint(10000, 99999))
        kind = kinds[i % len(kinds)]
        pl = plate_img(gov, digits)
        sc, box = scene(pl, rnd, scale=0.55 if kind == "small" else 1.0)
        if kind == "angle":
            sc = persp(sc, box, rnd.choice([12, 18, 24]))
        sc = variant(sc, kind, rnd)
        name = f"{i + 1:02d}_{kind}.jpg"
        cv2.imwrite(os.path.join(out, name), sc, [cv2.IMWRITE_JPEG_QUALITY, 90])
        rows.append((name, f"{gov} {digits}"))
    with open(os.path.join(out, "labels.csv"), "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    print(f"wrote {len(rows)} images + labels.csv to {out}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Measure MERSAD plate detection + OCR accuracy on YOUR OWN real photos.

No invented numbers: this runs the exact live pipeline (find_plate_quads ->
perspective/padded crop -> read_plate with the real EasyOCR models) over a
folder of labeled photos and reports what it actually got right and wrong.

Usage:
    python measure_accuracy.py path/to/photos [--labels labels.csv]

Labeling (either):
  * Rename each photo so the expected plate comes first, e.g. "عدن 12345_01.jpg"
    (the part before the first "_" or the extension is the expected text), or
  * provide --labels labels.csv with rows: filename,expected plate

Then read the summary honestly: it is measured on exactly the photos you gave,
nothing more. Field accuracy on other cameras/conditions may differ.
"""
import argparse, csv, os, sys, time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.environ.setdefault("MERSAD_DATA_DIR", os.path.join(BASE, ".measure_data"))

import cv2  # noqa: E402
import mersad_live as M  # noqa: E402
import registry as R  # noqa: E402

IMG_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".webp")


def load_labels(folder, labels_csv):
    pairs = []
    if labels_csv:
        with open(labels_csv, encoding="utf-8-sig") as f:
            for row in csv.reader(f):
                if len(row) >= 2 and row[0].strip():
                    pairs.append((row[0].strip(), row[1].strip()))
        return pairs
    for fn in sorted(os.listdir(folder)):
        if fn.lower().endswith(IMG_EXT):
            stem = os.path.splitext(fn)[0]
            expected = stem.split("_")[0].strip()
            if expected:
                pairs.append((fn, expected))
    return pairs


def main():
    ap = argparse.ArgumentParser(description="Measure plate detection + OCR accuracy on your own photos")
    ap.add_argument("folder", help="folder with labeled photos")
    ap.add_argument("--labels", help="optional CSV: filename,expected plate")
    ap.add_argument("--plate-model", help="optional trained YOLO plate detector .pt (same as live --plate-model)")
    a = ap.parse_args()

    pairs = load_labels(a.folder, a.labels)
    if not pairs:
        print("No labeled photos found. Rename photos like 'عدن 12345_01.jpg' or pass --labels labels.csv")
        return 2

    print("Loading EasyOCR (models must be downloaded once via setup.bat / prefetch.py)...")
    import easyocr
    easy_dir = M.resolve_resource_path(os.path.join("models", "easyocr"))
    reader = easyocr.Reader(["ar", "en"], gpu=False, model_storage_directory=easy_dir)
    yolo = None
    if a.plate_model:
        from ultralytics import YOLO
        yolo = YOLO(a.plate_model)

    rows, det_ok, ocr_ok, dig_ok = [], 0, 0, 0
    t0 = time.time()
    for fn, expected in pairs:
        path = os.path.join(a.folder, fn)
        img = cv2.imread(path)
        if img is None:
            rows.append((fn, expected, " unreadable image file ", "", ""))
            continue
        quads = M.find_plate_quads(img, yolo)
        got, conf, crop_ok = "", 0.0, False
        best = (0.0, None)
        for (x, y, w, h, pts) in quads:
            crop = M.warp_plate_crop(img, pts) if pts is not None else M._pad_crop(img, x, y, w, h)
            d, c = M.read_plate(reader, crop)
            if d and c > best[0]:
                best = (c, d)
        if best[1]:
            got, conf = best[1], best[0]
        exp_norm, got_norm = R.norm_plate(expected), R.norm_plate(got)
        exp_dig, got_dig = R.split_plate(exp_norm)[0], R.split_plate(got_norm)[0]
        detected = bool(quads)
        det_ok += detected
        exact = bool(got_norm) and got_norm == exp_norm
        digits = bool(got_dig) and got_dig == exp_dig
        ocr_ok += exact
        dig_ok += digits
        verdict = "EXACT" if exact else ("digits-ok" if digits else ("detected-no-read" if detected else "NOT-DETECTED"))
        rows.append((fn, expected, verdict, got or "-", f"{conf:.2f}" if got else "-"))
        print(f"  {fn:40s} expected={expected:18s} {verdict:18s} got={got or '-':18s} conf={conf:.2f}" if got else
              f"  {fn:40s} expected={expected:18s} {verdict}")

    n = len(pairs)
    print()
    print(f"Measured on {n} of YOUR photos in {time.time() - t0:.0f}s (real pipeline, no invented numbers):")
    print(f"  plate detected in image : {det_ok}/{n} ({100.0 * det_ok / n:.0f}%)")
    print(f"  full plate exact match  : {ocr_ok}/{n} ({100.0 * ocr_ok / n:.0f}%)")
    print(f"  digits correct          : {dig_ok}/{n} ({100.0 * dig_ok / n:.0f}%)")
    print()
    print("These numbers describe only the photos you provided. More photos (day/night/")
    print("angled/motion) from YOUR cameras give a truer picture. No accuracy is claimed beyond them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

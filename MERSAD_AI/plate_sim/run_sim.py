#!/usr/bin/env python3
"""Plate simulation runner: run the live plate candidate search and the live plate reader on the
synthetic images, then score them against the known plate box and text (from truth.csv).

    python plate_sim/run_sim.py --repo DIR_WITH_mersad_live --images IMG_DIR --truth truth.csv \
        --out OUT_DIR --label after [--no-ocr]

The code measured is the code in --repo (so the same runner can score an older commit).
Scores written to OUT_DIR: results.json (per image, plus summary) and results.txt (short summary).

Counts, per image:
  candidate  the search returned at least one plate candidate (same meaning as the earlier check)
  found      a candidate covers at least half of the true plate box (the plate was really located)
  exact      the reader's full plate text equals the expected text (governorate + digits)
  digits     the reader's digits equal the expected digits
No threshold is changed here: the save threshold and the unconfirmed threshold stay as the live code sets them."""
import argparse, csv, hashlib, json, os, sys, tempfile, time

ap = argparse.ArgumentParser(description="Run plate detection and reading on synthetic images and score them")
ap.add_argument("--repo", required=True, help="folder that holds mersad_live.py (the code to measure)")
ap.add_argument("--images", required=True)
ap.add_argument("--truth", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--label", required=True)
ap.add_argument("--no-ocr", action="store_true", help="only run the candidate search")
a = ap.parse_args()
# The runner changes folder below, so every path given on the command line is made absolute first.
a.repo, a.images, a.truth, a.out = (os.path.abspath(p) for p in (a.repo, a.images, a.truth, a.out))

REPO = a.repo
os.environ["MERSAD_DATA_DIR"] = tempfile.mkdtemp(prefix="plate_sim_data_")
os.chdir(os.environ["MERSAD_DATA_DIR"])
sys.path.insert(0, REPO)

import cv2  # noqa: E402
import mersad_live as M  # noqa: E402
import registry as R  # noqa: E402

os.makedirs(a.out, exist_ok=True)
code_hash = hashlib.sha256(open(os.path.join(REPO, "mersad_live.py"), "rb").read()).hexdigest()[:12]
print(f"[{a.label}] measuring {os.path.join(REPO, 'mersad_live.py')} (sha256 {code_hash})")

reader, ocr_status = None, "not run (candidate search only)"
if not a.no_ocr:
    try:
        import easyocr
        reader = easyocr.Reader(["ar", "en"], gpu=False, verbose=False)
        ocr_status = "EasyOCR loaded (ar + en)"
    except Exception as e:  # the workflow reports this; it does not stop the run
        ocr_status = f"not run: reader did not load ({type(e).__name__})"
print(f"[{a.label}] OCR: {ocr_status}")

with open(a.truth, encoding="utf-8-sig") as f:
    truth = list(csv.DictReader(f))

rows, t0 = [], time.time()
for t in truth:
    path = os.path.join(a.images, t["file"])
    img = cv2.imread(path)
    row = {"file": t["file"], "style": t["style"], "distance": t["distance"], "condition": t["condition"],
           "frame_w": int(t["frame_w"]), "expected": t["plate_text"]}
    if img is None:
        row.update(error="unreadable image", candidate=False, found=False, exact=None, digits=None, read="")
        rows.append(row)
        continue
    x1, y1, x2, y2 = (int(t[k]) for k in ("x1", "y1", "x2", "y2"))
    t_area = max(1, (x2 - x1) * (y2 - y1))
    ts = time.time()
    quads = M.find_plate_quads(img, None)
    best_cover = 0.0
    for (x, y, w, h, _pts) in quads:
        ix = max(0, min(x + w, x2) - max(x, x1))
        iy = max(0, min(y + h, y2) - max(y, y1))
        best_cover = max(best_cover, ix * iy / float(t_area))
    got, conf = "", 0.0
    if reader is not None:
        for (x, y, w, h, pts) in quads:
            crop = M.warp_plate_crop(img, pts) if pts is not None else M._pad_crop(img, x, y, w, h)
            d, c = M.read_plate(reader, crop)
            if d and c > conf:
                got, conf = d, c
    exp_n, got_n = R.norm_plate(t["plate_text"]), R.norm_plate(got)
    exp_d, got_d = R.split_plate(exp_n)[0], R.split_plate(got_n)[0]
    row.update(
        candidate=bool(quads),
        found=best_cover >= 0.5,
        cover=round(best_cover, 2),
        read=got,
        conf=round(conf, 2),
        exact=(bool(got_n) and got_n == exp_n) if reader is not None else None,
        digits=(bool(got_d) and got_d == exp_d) if reader is not None else None,
        secs=round(time.time() - ts, 2),
    )
    rows.append(row)
    flag = "EXACT" if row["exact"] else ("digits" if row["digits"] else ("found" if row["found"] else "missed"))
    print(f"  {t['file']:34s} cands={len(quads)} {flag:7s} read={got or '-'}")
total_secs = time.time() - t0


def tally(sub):
    n = len(sub)
    out = {"n": n, "candidate": sum(r["candidate"] for r in sub), "found": sum(r["found"] for r in sub)}
    if reader is not None:
        out["exact"] = sum(bool(r["exact"]) for r in sub)
        out["digits"] = sum(bool(r["digits"]) for r in sub)
    return out


summary = {"all": tally(rows)}
for key in ("distance", "condition", "style", "frame_w"):
    groups = sorted({str(r[key]) for r in rows})
    summary[key] = {g: tally([r for r in rows if str(r[key]) == g]) for g in groups}

with open(os.path.join(a.out, "results.json"), "w", encoding="utf-8") as f:
    json.dump({"label": a.label, "code_sha256_12": code_hash, "ocr": ocr_status, "summary": summary,
               "rows": rows, "seconds": round(total_secs, 1)}, f, ensure_ascii=False, indent=1)


def line(name, s):
    txt = f"{name:14s} images {s['n']:3d} | plate candidate {s['candidate']:3d} | plate located {s['found']:3d}"
    if "exact" in s:
        txt += f" | full text exact {s['exact']:3d} | digits {s['digits']:3d}"
    return txt


lines = [f"Run: {a.label} (code {code_hash}), {total_secs:.0f}s", f"OCR: {ocr_status}", ""]
lines.append(line("ALL", summary["all"]))
for key in ("distance", "condition", "style", "frame_w"):
    lines.append("")
    for g, s in summary[key].items():
        lines.append(line(f"{key}={g}", s))
with open(os.path.join(a.out, "results.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
print("\n".join(lines))

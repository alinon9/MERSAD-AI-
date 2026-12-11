#!/usr/bin/env python3
"""Compare two plate simulation runs image by image.

    python plate_sim/compare.py before/results.json after/results.json

Prints the totals of both runs and lists which images got better or worse (plate located, full text
exact, digits). Nothing is changed by this script."""
import json, sys


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    before, after = load(sys.argv[1]), load(sys.argv[2])
    b_rows = {r["file"]: r for r in before["rows"]}
    a_rows = {r["file"]: r for r in after["rows"]}
    files = [r["file"] for r in before["rows"] if r["file"] in a_rows]
    out = []
    out.append(f"Before: code {before['code_sha256_12']} | OCR: {before['ocr']}")
    out.append(f"After:  code {after['code_sha256_12']} | OCR: {after['ocr']}")
    out.append("")
    bs, asum = before["summary"]["all"], after["summary"]["all"]
    out.append(f"{'':16s}{'before':>8s}{'after':>8s}")
    for key, label in (("n", "images"), ("candidate", "candidate"), ("found", "plate located"),
                       ("exact", "full text exact"), ("digits", "digits")):
        if key in bs and key in asum:
            out.append(f"{label:16s}{bs[key]:8d}{asum[key]:8d}")
    out.append("")
    for field, label in (("found", "plate located"), ("exact", "full text exact"), ("digits", "digits")):
        better = [f for f in files if b_rows[f].get(field) is not True and a_rows[f].get(field) is True]
        worse = [f for f in files if b_rows[f].get(field) is True and a_rows[f].get(field) is not True]
        if b_rows[files[0]].get(field) is None and not better and not worse:
            continue
        out.append(f"{label}: better after {len(better)}, worse after {len(worse)}")
        for f in better:
            out.append(f"  + {f}")
        for f in worse:
            out.append(f"  - {f}")
    text = "\n".join(out) + "\n"
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

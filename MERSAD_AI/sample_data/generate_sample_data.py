#!/usr/bin/env python3
"""Regenerate the Murssad SAMPLE DATA files (fully FICTIONAL, deterministic).

    python sample_data/generate_sample_data.py

Writes next to this script:
  vehicles.csv   60 fictional vehicles (normal / watch / wanted / stolen)   -> dashboard "سجل المركبات" import
  persons.csv    12 fictional people (consent=yes, no faces)               -> dashboard "سجل الأشخاص" import
  sightings.csv  21 days of plate sightings on CAM1-CAM3 (commuters, trucks, noise, 3 planted anomalies)
  feedback.csv   operator confirm/dismiss decisions (what the learning loop reads)
Plates and names are invented. Nothing here is a real person or a real registration."""
import csv, os, random

HERE = os.path.dirname(os.path.abspath(__file__))
rnd = random.Random(2026)
GOVS = ["عدن", "صنعاء", "تعز", "حضرموت", "الحديدة", "إب", "ذمار", "لحج", "مأرب", "أبين"]
GOV_NORM = {"إب": "اب", "الحديدة": "الحديده", "مأرب": "مارب"}   # how the app stores them (AR_NORM)
MODELS = [("تويوتا هايلكس", "pickup"), ("تويوتا لاندكروزر", "suv"), ("نيسان باترول", "suv"), ("هيونداي أكسنت", "car"),
          ("تويوتا كورولا", "car"), ("كيا سيراتو", "car"), ("ميتسوبيشي L200", "pickup"), ("إيسوزو شاحنة", "truck"),
          ("مرسيدس شاحنة", "truck"), ("تويوتا كوستر", "bus"), ("هوندا دراجة", "motorcycle")]
COLORS = ["أبيض", "أسود", "فضي", "رمادي", "أحمر", "أزرق", "ذهبي"]
OWNERS = ["مالك تجريبي %d" % i for i in range(1, 61)]


def write(name, header, rows):
    with open(os.path.join(HERE, name), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f); w.writerow(header); w.writerows(rows)


def main():
    plates, seen = [], set()
    while len(plates) < 60:
        g = GOVS[len(plates) % len(GOVS)]
        n = str(rnd.randint(10000, 99999)) if len(plates) % 4 else str(rnd.randint(1000, 9999))
        if (g, n) not in seen:
            seen.add((g, n)); plates.append((g, n))
    # status plan (index -> status): spread so the first 48 (used for the photo set) contain every kind
    status = {i: "عادية" for i in range(60)}
    for i in (2, 11, 20, 33): status[i] = "مطلوبة"
    for i in (5, 27, 41): status[i] = "مسروقة"
    for i in (8, 16, 30, 44): status[i] = "مراقبة"
    rows = []
    for i, (g, n) in enumerate(plates):
        m, vt = MODELS[i % len(MODELS)]
        vtype = {"truck": "شاحنة", "bus": "حافلة", "motorcycle": "دراجة", "pickup": "سيارة", "suv": "سيارة", "car": "سيارة"}[vt]
        note = {"مطلوبة": "بيانات تجريبية: سجل مطلوب", "مسروقة": "بيانات تجريبية: بلاغ سرقة", "مراقبة": "بيانات تجريبية: مراقبة"}.get(status[i], "بيانات تجريبية")
        rows.append([n, g, m, COLORS[i % len(COLORS)], vtype, OWNERS[i], status[i], note])
    write("vehicles.csv", ["رقم اللوحة", "المحافظة", "اسم السيارة (الطراز)", "اللون", "النوع", "اسم المالك", "الحالة", "ملاحظات"], rows)

    people = [("سالم تجريبي", "P-001", "متطوع", "عادي"), ("ناصر تجريبي", "P-002", "متطوع", "عادي"), ("ياسر تجريبي", "P-003", "موظف", "عادي"),
              ("علي تجريبي", "P-004", "موظف", "عادي"), ("فهد تجريبي", "P-005", "زائر", "عادي"), ("خالد تجريبي", "P-006", "زائر", "مراقب"),
              ("ماجد تجريبي", "P-007", "متطوع", "عادي"), ("سعيد تجريبي", "P-008", "موظف", "عادي"), ("وليد تجريبي", "P-009", "زائر", "مراقب"),
              ("جمال تجريبي", "P-010", "زائر", "مطلوب"), ("هاني تجريبي", "P-011", "متطوع", "عادي"), ("رامي تجريبي", "P-012", "موظف", "عادي")]
    write("persons.csv", ["الاسم", "الرقم المرجعي", "الفئة", "الحالة", "موافقة (نعم/لا)", "ملاحظات"],
          [[n, r, c, s, "نعم", "شخص خيالي للتجربة فقط، بدون صورة وجه"] for n, r, c, s in people])

    # --- sightings: relative time (hours_ago) so import always lands inside the model's 90-day window ---
    stored = lambda i: f"{GOV_NORM.get(plates[i][0], plates[i][0])}-{plates[i][1]}"
    commuters = list(range(0, 14))          # CAM1 -> CAM2 in the morning, back in the evening
    trucks = [i for i in range(60) if MODELS[i % len(MODELS)][1] == "truck"] or [7, 18, 29]
    out = []
    for day in range(21, 0, -1):
        weekend = (day % 7) in (5, 6)
        base = day * 24.0
        for i in commuters:
            if weekend or rnd.random() < 0.12: continue
            m = base - rnd.choice((7, 8)) - rnd.random() * 0.7
            out.append((m, "CAM1", stored(i), round(rnd.uniform(.82, .98), 2), "car", "اقتراب نسبي في الإطار"))
            out.append((m - rnd.uniform(.12, .25), "CAM2", stored(i), round(rnd.uniform(.8, .97), 2), "car", "CAM1 ➔ CAM2"))
            e = base - rnd.choice((16, 17, 18)) - rnd.random() * 0.7
            out.append((e, "CAM2", stored(i), round(rnd.uniform(.8, .97), 2), "car", "ابتعاد نسبي في الإطار"))
            out.append((e - rnd.uniform(.12, .25), "CAM1", stored(i), round(rnd.uniform(.8, .97), 2), "car", "CAM2 ➔ CAM1"))
        for i in trucks:
            if weekend or rnd.random() < 0.4: continue
            t = base - rnd.randint(9, 14) - rnd.random()
            out.append((t, "CAM1", stored(i), .9, "truck", "اقتراب نسبي في الإطار"))
            out.append((t - rnd.uniform(.2, .5), "CAM3", stored(i), .88, "truck", "CAM1 ➔ CAM3"))
        for h in range(6, 21):                # background traffic, busier at peaks
            k = 6 if h in (7, 8, 16, 17) else 3
            for _ in range(rnd.randint(1, k)):
                i = rnd.randint(14, 59)
                out.append((base - h - rnd.random(), rnd.choice(("CAM1", "CAM2", "CAM3")), stored(i), round(rnd.uniform(.7, .97), 2),
                            rnd.choices(("car", "bus", "motorcycle", "truck"), (85, 5, 5, 5))[0], "اقتراب نسبي في الإطار"))
    # planted anomalies (these should surface in the insights "unusual" list / conflicts)
    out.append((50.0, "CAM1", stored(3), .95, "car", "اقتراب نسبي في الإطار"))          # cloned plate: CAM1 then CAM3 25 s later
    out.append((50.0 - 25 / 3600, "CAM3", stored(3), .94, "car", "CAM1 ➔ CAM3"))
    out.append((30.0, "CAM2", stored(52), .91, "truck", "عبور ليلي"))                     # truck at 03:xx style night hour
    out.append((3.0, "CAM3", stored(55), .9, "car", "اقتراب نسبي في الإطار"))
    # wanted / stolen plates seen live (feeds alerts history)
    for i, h in ((2, 20.0), (5, 12.5), (20, 6.2)):
        out.append((h, "CAM2", stored(i), .93, "car", "اقتراب نسبي في الإطار"))
    out.sort(key=lambda r: -r[0])
    write("sightings.csv", ["hours_ago", "cam", "plate", "conf", "vclass", "direction"], [[f"{r[0]:.4f}", *r[1:]] for r in out])

    fb = []
    low = [r for r in out if r[3] < .75][:15]
    for r in low: fb.append([f"{r[0]:.4f}", r[1], r[2], "dismiss", "عامل تجريبي"])      # operator said: false read
    for i, h in ((2, 20.0), (5, 12.5), (20, 6.2)): fb.append([f"{h:.4f}", "CAM2", stored(i), "confirm", "عامل تجريبي"])
    write("feedback.csv", ["hours_ago", "cam", "plate", "action", "who"], fb)
    print(f"vehicles={len(rows)} persons={len(people)} sightings={len(out)} feedback={len(fb)}")


if __name__ == "__main__":
    main()

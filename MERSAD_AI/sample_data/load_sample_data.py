#!/usr/bin/env python3
"""Load the SAMPLE data into Murssad (vehicles, persons, sightings, operator feedback) and train the learning model.

STOP Murssad first (the program must not be running), then:

    python sample_data/load_sample_data.py                 # into the same data folder the program uses
    python sample_data/load_sample_data.py --data-dir D    # into a separate throw-away folder D (safest for a first try)
    python sample_data/load_sample_data.py --clear         # remove ONLY the sample sightings again and retrain

What it does (all through the program's own code, so audit log and validation apply):
  1. vehicles.csv, persons.csv  -> same importer as the dashboard "استيراد" button
  2. sightings.csv              -> table sightings with src='sample' (shifted so the newest is a few hours old)
  3. feedback.csv               -> operator confirm/dismiss decisions (dismissed reads are excluded from training)
  4. trains the learning model and prints what it learned (n, corridors, top anomalies)
Sample sightings are tagged src='sample': they train the model like live ones, can be removed with --clear,
and are never mixed up with real camera sightings. Vehicles/persons you import stay (delete from the dashboard)."""
import argparse, csv, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)


def rd(name):
    with open(os.path.join(HERE, name), encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))[1:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", help="data folder (default: the program's own folder)")
    ap.add_argument("--clear", action="store_true", help="remove the sample sightings and retrain")
    a = ap.parse_args()
    if a.data_dir:
        os.makedirs(a.data_dir, exist_ok=True)
        os.environ["MERSAD_DATA_DIR"] = os.path.abspath(a.data_dir)
    os.chdir(APP)
    sys.path.insert(0, APP)
    import mersad_live as M          # initialises the database exactly like the program does
    db, lock, R, INS = M.db, M.DBL, M.R, M.INS
    print("data folder:", M.APPDIR)
    if INS is None:
        print("Learning module is off (see log). Aborting."); return 1
    if a.clear:
        with lock:
            n = db.execute("DELETE FROM sightings WHERE src='sample'").rowcount
            f = db.execute("DELETE FROM feedback WHERE who='sample'").rowcount; db.commit()
        print("removed sample sightings:", n, "and sample feedback rows:", f); print("train:", INS.train()); return 0
    with lock:
        if db.execute("SELECT COUNT(*) FROM sightings WHERE src='sample'").fetchone()[0]:
            print("Sample sightings are already loaded. Run with --clear first to reload."); return 1
    for kind, fn in (("vehicles", "vehicles.csv"), ("persons", "persons.csv")):
        with open(os.path.join(HERE, fn), "rb") as f:
            r = R.import_file(kind, fn, f.read(), "sample-loader")
        print(f"{kind}: added={r.get('added')} updated={r.get('updated')} skipped={r.get('skipped')} errors={r.get('errors')} warnings={r.get('warnings')}")
        if not r.get("ok"): return 1
    now = time.time()
    s_rows = rd("sightings.csv")
    newest = min(float(r[0]) for r in s_rows)
    shift = 2.0 - newest                      # newest sighting becomes 2 hours old
    ins = [(now - (float(h) + shift) * 3600, cam, plate, float(conf), vc, "sample", d) for h, cam, plate, conf, vc, d in s_rows]
    with lock:
        db.executemany("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction) VALUES(?,?,?,?,?,?,?)", ins); db.commit()
    print("sightings loaded:", len(ins))
    ok = 0
    for h, cam, plate, act, _who in rd("feedback.csv"):
        ok += bool(R.record_feedback(ts=now - (float(h) + shift) * 3600, plate=plate, cam=cam, action=act, who="sample"))
    print("feedback rows recorded:", ok)
    res = INS.train(); print("train:", res)
    s = INS.summary()
    print("model:", {k: s.get(k) for k in ("type", "model_type", "n", "trained") if k in s})
    for t in (s.get("top") or [])[:5]:
        print("  unusual:", t.get("plate"), t.get("cam"), "score", t.get("score"), "-", (t.get("why") or "")[:80])
    print("Done. Start Murssad and open the Insights tab. Remove the sample sightings any time with --clear.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

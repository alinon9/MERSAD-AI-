#!/usr/bin/env python3
"""MERSAD AI - live prototype v3.5 (lightweight, CPU only).
Camera -> vehicles/trucks (YOLOv8n) -> plates (OCR) | faces (consenting volunteers only)
-> pattern/trend analysis, path tracking & anomaly learning -> dashboard + Telegram alerts + SHA-256 audit log.

  python mersad_live.py --source 0                          # webcam
  python mersad_live.py --source http://PHONE_IP:8080/video # phone as IP camera
  python mersad_live.py --source rtsp://user:pass@IP/stream # surveillance camera
  python mersad_live.py --source 0 --source 1 --cam CAM1,CAM2 # multi-camera in one process
  python mersad_live.py --trucks-only --truck-curfew 22-5   # only trucks; alert if 22:00-05:00
  python mersad_live.py --host 0.0.0.0                      # enable LAN/phone access
  python mersad_live.py --no-window                         # headless (dashboard only)
  python mersad_live.py --no-telegram-listener              # disable getUpdates polling in secondary process
  python mersad_live.py --verify                            # check audit chain & evidence files

P1 (exhibition fix round):
- Plates: perspective correction (warpPerspective) when 4 corners are found, padding around the
  plate crop, vehicle imgsz raised to 640 (CLI --imgsz), a second OCR pass with adaptiveThreshold
  preprocessing on low confidence, and Yemeni plate format validation (registry.validate_plate_format)
  rejecting clearly partial reads. NOTE: no dedicated plate-detector model is available offline, so
  the OpenCV rectangle search is still the plate detector — that item remains OPEN.
- Learning: operator feedback loop (registry.feedback) excluding dismissed sightings from training;
  training filters by OCR confidence and dedups burst reads; camera codes persisted; model saved to
  disk and reloaded at startup; cold-start retrain at 50 sightings; train() serialized by a lock.
- Faces: enrollment consistency check (each sample vs the first) + minimum face size; re-enrollment
  replaces old samples; match margin between 1st and 2nd person; quarantine list/unquarantine endpoint;
  unmatched faces blurred in the live view too; FACE MATCH dispatch requires documented human
  confirmation (verified=true).
- Cameras/server: RTSP open/read timeouts, parallel camera opening at startup, auth rate limiting
  (server.py), and 'Telegram not configured' distinguished from network failure (no auto-retry).
"""
import argparse, collections, hashlib, json, logging, logging.handlers, os, re, secrets, shutil, socket, sqlite3, stat, sys, threading, time, urllib.error, urllib.request, uuid, webbrowser, zipfile

BUNDLE_DIR = os.path.abspath(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))))
INSTALL_DIR = os.path.abspath(
    os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
)


def _is_dir_writable(dir_path):
    """Return True if dir_path is not PyInstaller _MEIPASS temp dir and current user can create/delete files in it."""
    if not dir_path:
        return False
    abs_d = os.path.abspath(dir_path)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and os.path.abspath(meipass) == abs_d:
        return False
    try:
        os.makedirs(abs_d, exist_ok=True)
        probe = os.path.join(abs_d, f".mersad_write_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}")
        with open(probe, "wb") as pf:
            pf.write(b"ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def _default_user_data_dir():
    """Return OS-standard per-user persistent application data directory when install directory is read-only."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.abspath(os.path.join(base, "MERSAD_AI"))
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.abspath(os.path.join(base, "mersad_ai"))


def resolve_writable_appdir(preferred_dir=None, explicit_env=None):
    """Resolve persistent writable data directory (Stage 5d):
    - Never uses temporary _MEIPASS directory for database, keys, secrets, or evidence.
    - If MERSAD_DATA_DIR is explicitly set in environment, uses it directly (preserving fail-closed security tests).
    - Otherwise uses preferred_dir (INSTALL_DIR) if writable by current user, or falls back to per-user app data dir."""
    env_dir = explicit_env if explicit_env is not None else os.environ.get("MERSAD_DATA_DIR")
    if env_dir:
        return os.path.abspath(env_dir)
    cand = os.path.abspath(preferred_dir or INSTALL_DIR)
    if _is_dir_writable(cand):
        return cand
    fallback = _default_user_data_dir()
    os.makedirs(fallback, exist_ok=True)
    return fallback


def resolve_resource_path(rel_path):
    """Resolve a read-only resource or model path across APPDIR, INSTALL_DIR, and BUNDLE_DIR (Stage 5d)."""
    for base in (APPDIR, INSTALL_DIR, BUNDLE_DIR):
        if base:
            cand = os.path.join(base, rel_path)
            if os.path.exists(cand):
                return cand
    return os.path.join(APPDIR, rel_path)


APPDIR = resolve_writable_appdir()
os.makedirs(APPDIR, exist_ok=True)
if not os.environ.get("MERSAD_DATA_DIR"):
    os.environ["MERSAD_DATA_DIR"] = APPDIR
os.chdir(APPDIR)

# Record which Telegram env vars were pre-set in the OS environment BEFORE load_cfg() runs (P1-G)
_PREEXISTING_ENV = {
    env: os.environ.get(env, "")
    for env in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_PATROL_CHAT_ID")
    if os.environ.get(env)
}
_SECRETS_FILE = ".mersad_secrets.json"

import cv2, numpy as np
from server import bus, start_server
import notify as _notify_mod
from notify import send_alert, start_listener, _redact as redact_url, UncertainDeliveryError
import registry as R
import rasd as _rasd
import test_entries as TE  # TEST-ONLY sample entries (local folder, label تجريبي, no matching or alerts)


def _setup_logging(max_bytes=2_000_000, backup_count=3):
    logger = logging.getLogger("mersad")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    try:
        fh = logging.handlers.RotatingFileHandler(
            os.path.join(APPDIR, "mersad.log"), maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(fh)
    except OSError:
        pass
    return logger


logger = _setup_logging()

# P2-M: Pin OpenCV Zoo models to an immutable commit hash and verify SHA-256 digests
# MODEL-FIX 2026-12-01: the previous pin 0d61067727e22ed9fa2f7ef5ce81dac7a8d0fb8a no longer
# exists upstream (history rewrite) so both raw URLs 404'd in Windows build #49. New pin is the
# zoo default-branch HEAD 2026-10-20 (merge PR #315). The SHA-256 values below are the Git-LFS
# object ids of the files at that pin (verified by download); the old pinned hashes did not
# match the actual file contents.
ZOO_COMMIT = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
ZOO = f"https://github.com/opencv/opencv_zoo/raw/{ZOO_COMMIT}/models/"
MODELS = {
    "yunet.onnx": ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "sface.onnx": ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx"
}
MODEL_SHA256 = {
    "yunet.onnx": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    "sface.onnx": "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
}
MODEL_MIN_BYTES = {
    "yunet.onnx": 200_000,
    "sface.onnx": 30_000_000,
    "yolov8n.pt": 6_000_000
}
YOLO_RELEASE_VERSION = "v8.3.0"
YOLO_MODEL_URL = f"https://github.com/ultralytics/assets/releases/download/{YOLO_RELEASE_VERSION}/yolov8n.pt" 
FONT, COS_T = cv2.FONT_HERSHEY_SIMPLEX, 0.363        # SFace cosine threshold
VCLS = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}   # Default COCO classes
VCLS_NAMES = {"car": "car", "automobile": "car", "sedan": "car", "suv": "car", "van": "car",
              "motorcycle": "motorcycle", "motorbike": "motorcycle", "bus": "bus", "truck": "truck", "lorry": "truck"}
AR = {
    "NEW PLATE (first sighting)": "لوحة غير مسجّلة (أول رصد)",
    "UNUSUAL HOUR (learned pattern)": "ساعة غير معتادة (نمط متعلَّم)",
    "TRUCK IN RESTRICTED HOURS": "شاحنة في ساعات المنع",
    "VEHICLE: WANTED": "مركبة مطلوبة",
    "VEHICLE: STOLEN": "مركبة مسروقة",
    "POSSIBLE MATCH (visual check)": "تطابق محتمل — تحقق بصري (أحرف متعارضة/ملتبسة أو مسافة تحرير)",
    "ANOMALY (learned pattern)": "شذوذ مكتشف بالتعلّم الآلي",
    "ROUTE ANOMALY (impossible transit)": "اشتباه تعارض مسار مكاني-زماني معاير (يتطلب مراجعة)",
    "ROUTE NOTICE (uncalibrated)": "ملاحظة مسار للعلم (حد افتراضي غير معاير)",
    "VEHICLE: EXPIRED": "ترخيص منتهي",
    "VEHICLE: WATCH": "مركبة تحت المراقبة",
    "FACE MATCH (demo watchlist)": "تطابق وجه محتمل (قائمة تجريبية) - يتطلب تحققاً بشرياً"
}
AID, ENR, FH, FA, KNOWN, EVID, WHY, TRACKS, FACE_ALERT = [0], {}, {}, {}, [], {}, {}, {}, [0.45]
CONFIRM_READS = 3
VOTE_WINDOW_SEC = 10.0
ALERT_COOLDOWN_SEC = 30.0
MIN_OCR_CONF = 0.35
DISPATCH_MAX_ATTEMPTS = 5
DISPATCH_RETRY_BASE_SEC = 30.0
DISPATCH_LEASE_SEC = 45.0
# P0: operations-room (Telegram) alerts get 1 initial send + 3 retries with backoff.
# Patrol dispatches keep their own separate retry machinery (DISPATCH_MAX_ATTEMPTS above).
OPS_NOTIFY_MAX_ATTEMPTS = 4
OPS_RETRY_BACKOFF_SEC = (10.0, 30.0, 60.0)
# P0: a face match counts as "the same observed event" as a plate sighting when it
# happened on the same camera within this many seconds before the plate was confirmed.
FACE_LINK_WINDOW_SEC = 10.0
# P1: plate accuracy — vehicle detection input size (was 480; 640 resolves small/far plates better)
# and the OCR confidence below which a second pass with different preprocessing is tried.
YOLO_IMGSZ = 640
OCR_SECOND_PASS_CONF = 0.55
PLATE_CROP_PAD_FRAC = 0.10  # P1: padding added around the plate crop (helps OCR on tight boxes)
# P1: face enrollment/matching guards.
FACE_MARGIN = 0.08          # minimum cosine gap between the best and 2nd-best person, else ambiguous
MIN_ENROLL_FACE_AREA = 2500  # minimum face box area (px^2, ~50x50) accepted for enrollment
ENROLL_CONSISTENCY_MIN = 0.55  # minimum cosine similarity of each enrollment sample vs the first
# P1: RTSP open/read timeouts (ms) for _open_camera; 0 means "let OpenCV decide".
RTSP_TIMEOUT_MS = 8000
FACE_DET_MAX_W = 960  # YuNet cost grows with pixels (4K ~580 ms, 1080p ~140 ms on 1 core); detect on <=960 px wide copy, map boxes back to full-res
# P1: the FACE MATCH alert message. Dispatch to patrol is blocked for this message unless a human
# confirmed the match (verified=true); see decide()/alert_info().
FACE_MATCH_MSG = "FACE MATCH (demo watchlist)"
# WANTED: alert message when a sighted plate is persistently linked to a wanted person
# (person_plate_links). Unlike FACE MATCH it is raised from the plate path in register(),
# and it is dispatchable by the operator like a VEHICLE: WANTED alert (no verified gate).
WANTED_PERSON_VEHICLE_MSG = "WANTED PERSON VEHICLE"
WANTED_HIT = {}                        # plate -> {"person_id","name","ref","link_id"} of the latest wanted hit
_WANTED_PLATE_ALERT_TS = {}            # (person_id, plate) -> last wanted-alert ts (ALERT_COOLDOWN_SEC)
RECENT_FACE_MATCHES = []               # list of (ts, cam, person_id, name, score); pruned on write
_FACE_MATCH_LOCK = threading.Lock()
MIN_RETENTION_DAYS = 7.0
OFFLINE_ALERT_SEC = 10.0
RECONNECT_BASE_SEC = 0.5
RECONNECT_MAX_SEC = 15.0
MAX_RECONNECT_ATTEMPTS = 3
CAMERA_STALL_SEC = 2.0
STOP_MAIN_EVENT = threading.Event()
SESSION_ID = "sess-" + uuid.uuid4().hex[:8]
PROCESS_OWNER_ID = f"pid:{os.getpid()}:{SESSION_ID}"

DB_PATH = os.path.join(APPDIR, "mersad.db")
db = sqlite3.connect(DB_PATH, timeout=15.0, check_same_thread=False)
DBL = threading.RLock()
_DISPATCH_LOCK = threading.Lock()
_IN_FLIGHT_DISPATCH = set()
pseud = R.pseud


def chain_hash(prev, i, ts, action, ref):
    return hashlib.sha256(f"{prev}|{i}|{ts}|{action}|{ref}".encode("utf-8")).hexdigest()


def _log_in_tx(conn, action, ref=""):
    """Insert an audit record inside an already-active BEGIN IMMEDIATE transaction + interprocess lock (P0-E)."""
    r = conn.execute("SELECT i, hash FROM audit ORDER BY i DESC LIMIT 1").fetchone()
    i, prev = (r[0] + 1, r[1]) if r else (0, "0" * 64)
    ts = time.time()
    clean_ref = redact_url(ref)
    conn.execute("INSERT INTO audit VALUES(?,?,?,?,?,?)",
                 (i, ts, action, clean_ref, prev, chain_hash(prev, i, ts, action, clean_ref)))
    return i


def log(action, ref=""):
    """Atomically append a tamper-evident SHA-256 record to audit across threads and OS processes (P0-E)."""
    clean_ref = redact_url(ref)
    R.run_atomic_tx(db, DBL, lambda conn: _log_in_tx(conn, action, clean_ref), db_path=DB_PATH)
    logger.info("AUDIT [%s] %s", action, clean_ref)


R.init(db, DBL, log, lambda: refresh_known(), db_path=DB_PATH)
try:
    import insights as INS
    INS.init(db, DBL)
except Exception as e:
    INS = None
    logger.warning("Learning module off: %s", e)
    print("Learning module off:", e)


HIGH = ("VEHICLE: WANTED", "VEHICLE: STOLEN", FACE_MATCH_MSG, WANTED_PERSON_VEHICLE_MSG, "ROUTE ANOMALY (impossible transit)")
MID = ("VEHICLE: EXPIRED", "VEHICLE: WATCH", "TRUCK IN RESTRICTED HOURS", "ANOMALY (learned pattern)", "POSSIBLE MATCH (visual check)")
INFO_ONLY = ("ROUTE NOTICE (uncalibrated)",)
NO_DISPATCH_MSGS = ("ROUTE NOTICE (uncalibrated)", "POSSIBLE MATCH (visual check)")


def is_no_dispatch_msg(msg):
    """Derive whether an alert type forbids direct patrol dispatch from its message type (survives restarts, P1-F)."""
    return str(msg or "") in INFO_ONLY or str(msg or "") in NO_DISPATCH_MSGS


def _sync_alerts_from_db(reset_stuck_in_flight=False):
    """Synchronize bus.alerts and bus.failed_dispatches from SQLite across processes (P0-E, P1-F, P0-B).
    P0-B upgrades:
    - Never resets an 'in_flight' alert unless its lease has ACTUALLY expired ((now - dispatch_started_ts) >= DISPATCH_LEASE_SEC).
    - Normalizes legacy/unscheduled confirmed alerts (where dispatched=0 and next_retry_ts<=0) without ever re-sending 'sent' alerts."""
    now = time.time()
    with R.interprocess_db_lock(DB_PATH):
        R.migrate_db(db, DBL)

        def _sync_tx(conn):
            changed = False
            if reset_stuck_in_flight:
                expired = conn.execute(
                    "SELECT id, COALESCE(dispatch_owner,''), COALESCE(dispatch_started_ts,0) FROM alerts "
                    "WHERE status='confirm' AND COALESCE(dispatched,0)=0 AND dispatch_status='in_flight' "
                    "AND (? - COALESCE(dispatch_started_ts, 0)) >= ?",
                    (now, DISPATCH_LEASE_SEC)
                ).fetchall()
                for exp_id, exp_owner, exp_ts in expired:
                    cur = conn.execute(
                        "UPDATE alerts SET dispatch_status='pending', dispatch_started_ts=0, dispatch_owner='', next_retry_ts=? "
                        "WHERE id=? AND status='confirm' AND COALESCE(dispatched,0)=0 AND dispatch_status='in_flight' "
                        "AND COALESCE(dispatch_started_ts,0)=?",
                        (now, exp_id, exp_ts)
                    )
                    if cur.rowcount == 1:
                        _log_in_tx(conn, "dispatch lease expired recovered", f"id={exp_id} prev_owner={exp_owner} started_ts={exp_ts:.1f}")
                        changed = True

            # P0-B item 6: Normalize legacy confirmed rows that were never sent and lack a valid next_retry_ts
            legacy_rows = conn.execute(
                "SELECT id, msg, COALESCE(dispatch_status,''), COALESCE(dispatch_attempts,0), COALESCE(next_retry_ts,0) "
                "FROM alerts WHERE status='confirm' AND COALESCE(dispatched,0)=0 AND COALESCE(dispatch_status,'') NOT IN ('sent','in_flight','uncertain')"
            ).fetchall()
            for lid, lmsg, ldst, latt, lnext in legacy_rows:
                if is_no_dispatch_msg(lmsg):
                    continue
                att_i = int(latt or 0)
                nxt_f = float(lnext or 0.0)
                if ldst in ("", "not_required"):
                    conn.execute(
                        "UPDATE alerts SET dispatch_status='pending', next_retry_ts=? WHERE id=? AND COALESCE(dispatched,0)=0",
                        (now if nxt_f <= 0 else nxt_f, lid)
                    )
                    changed = True
                elif ldst == "pending" and nxt_f <= 0 and att_i < DISPATCH_MAX_ATTEMPTS:
                    conn.execute(
                        "UPDATE alerts SET next_retry_ts=? WHERE id=? AND dispatch_status='pending' AND COALESCE(dispatched,0)=0",
                        (now, lid)
                    )
                    changed = True
                elif ldst == "failed" and nxt_f <= 0 and att_i < DISPATCH_MAX_ATTEMPTS:
                    backoff = DISPATCH_RETRY_BASE_SEC * max(1, att_i)
                    conn.execute(
                        "UPDATE alerts SET next_retry_ts=? WHERE id=? AND dispatch_status='failed' AND COALESCE(dispatched,0)=0",
                        (now + backoff, lid)
                    )
                    changed = True
            return changed

        R.run_atomic_tx(db, DBL, _sync_tx, db_path=DB_PATH)

        mx = db.execute("SELECT COALESCE(MAX(id), 0) FROM alerts").fetchone()[0]
        AID[0] = max(AID[0], int(mx or 0))
        rows = db.execute(
            "SELECT id, msg, subject, ref, detail, cam, ts_str, img, status, dispatched, "
            "COALESCE(dispatch_status,'not_required'), COALESCE(repeat_count,1), COALESCE(notify_status,'pending') "
            "FROM alerts WHERE status='pending' ORDER BY id ASC"
        ).fetchall()
        f_rows = db.execute(
            "SELECT id, msg, subject, ref, detail, cam, ts_str, img, COALESCE(dispatch_status,'failed'), "
            "COALESCE(dispatch_attempts,0), COALESCE(next_retry_ts,0), COALESCE(last_error,''), COALESCE(dispatch_owner,'') "
            "FROM alerts WHERE status='confirm' AND COALESCE(dispatched,0)=0 "
            "AND COALESCE(dispatch_status,'failed') IN ('pending','in_flight','failed','uncertain') ORDER BY id DESC"
        ).fetchall()
    bus.alerts[:] = []
    for aid, msg, subj, ref, det, cam, ts_str, img, st, disp, dst, rep_cnt, n_st in rows:
        al = {
            "id": aid, "msg": msg, "subject": subj, "ref": ref, "detail": det or "", "cam": cam, "ts": ts_str,
            "img": img, "dispatch_status": dst, "repeat_count": int(rep_cnt or 1),
            "notify_status": n_st, "info_only": is_no_dispatch_msg(msg)
        }
        bus.alerts.append(al)
        if img:
            ev_p = os.path.join("evidence", img)
            if os.path.exists(ev_p):
                EVID[aid] = ev_p
    bus.failed_dispatches[:] = [
        {"id": r[0], "msg": r[1], "subject": r[2], "ref": r[3], "detail": r[4] or "", "cam": r[5], "ts": r[6], "img": r[7],
         "dispatch_status": r[8], "attempts": r[9], "next_retry_ts": r[10], "last_error": r[11], "dispatch_owner": r[12]}
        for r in f_rows
    ]


def _is_evidence_archivable(conn, bname):
    """Return (archivable: bool, reason: str) for an evidence image filename (P1-E).
    Strictly forbids archiving or deleting original evidence belonging to:
    - Any pending alert (status == 'pending'), OR
    - Any confirmed alert whose patrol dispatch has not completed (status == 'confirm' and dispatch_status != 'sent')."""
    if not bname:
        return False, "empty_filename"
    alert_rows = conn.execute(
        "SELECT id, status, COALESCE(dispatch_status,''), COALESCE(dispatched,0) FROM alerts WHERE img=?",
        (bname,)
    ).fetchall()
    for aid, st, dst, disp in alert_rows:
        if st == "pending":
            return False, f"alert_pending:id={aid}"
        if st == "confirm" and (dst != "sent" and int(disp or 0) != 1):
            return False, f"alert_dispatch_incomplete:id={aid}:status={dst}"
    return True, "ok"


def _recover_interrupted_archives():
    """Safely recover interrupted archive operations without ever deleting active or unverified evidence (P1-E):
    1) Never recovers based solely on a matching file in evidence_archive/: requires an active/recorded archive op
       in evidence_archive_ops or audit ('evidence archived').
    2) Strictly verifies that the alert associated with the evidence allows archiving (_is_evidence_archivable).
    3) Inspects realpath containment, forbids symlinks on both source and destination, and verifies SHA-256 of both files.
    4) On any ambiguity, unlogged copy, active alert, or hash discrepancy: preserves the original file in evidence/
       and records an 'archive recovery conflict' entry in the audit log for human review."""
    os.makedirs("evidence", exist_ok=True)
    if not os.path.isdir("evidence_archive"):
        return
    ev_root = os.path.realpath("evidence")
    arch_root = os.path.realpath("evidence_archive")

    with R.interprocess_db_lock(DB_PATH):
        R.migrate_db(db, DBL)
        ev_rows = {
            str(r[0]).partition(" sha256=")[0].strip(): str(r[0]).partition(" sha256=")[2].strip().split()[0]
            for r in db.execute("SELECT ref FROM audit WHERE action='evidence'").fetchall()
            if " sha256=" in str(r[0])
        }
        arch_logged = {
            str(r[0]).partition(" sha256=")[0].strip(): str(r[0]).partition(" sha256=")[2].strip().split()[0]
            for r in db.execute("SELECT ref FROM audit WHERE action='evidence archived'").fetchall()
            if " sha256=" in str(r[0])
        }
        conflict_logged = {
            str(r[0]).partition(" ")[0].strip()
            for r in db.execute("SELECT ref FROM audit WHERE action='archive recovery conflict'").fetchall()
        }
        op_rows = {
            r[0]: {"arch_rel": r[1], "sha256": r[2], "status": r[3], "who": r[4]}
            for r in db.execute("SELECT orig_rel, arch_rel, sha256, status, who FROM evidence_archive_ops").fetchall()
        }

    candidate_bnames = set()
    for fname in os.listdir("evidence_archive"):
        if fname.endswith(".jpg") and not fname.endswith(".part"):
            candidate_bnames.add(fname)
    for orig_r, op_info in op_rows.items():
        if op_info["status"] in ("in_progress", "logged"):
            candidate_bnames.add(os.path.basename(orig_r))

    for fname in sorted(candidate_bnames):
        orig_rel = f"evidence/{fname}"
        arch_rel = f"evidence_archive/{fname}"
        exp_h = ev_rows.get(orig_rel)
        op_info = op_rows.get(orig_rel)

        # 1. Symlink and path traversal check on both paths
        orig_is_link = os.path.lexists(orig_rel) and os.path.islink(orig_rel)
        arch_is_link = os.path.lexists(arch_rel) and os.path.islink(arch_rel)
        if orig_is_link or arch_is_link:
            if orig_rel not in conflict_logged:
                log("archive recovery conflict", f"{orig_rel} archive={arch_rel} reason=symlink_detected")
                conflict_logged.add(orig_rel)
            continue

        real_orig = os.path.realpath(orig_rel)
        real_arch = os.path.realpath(arch_rel)
        if os.path.commonpath([ev_root, real_orig]) != ev_root or os.path.commonpath([arch_root, real_arch]) != arch_root:
            if orig_rel not in conflict_logged:
                log("archive recovery conflict", f"{orig_rel} archive={arch_rel} reason=path_outside_root")
                conflict_logged.add(orig_rel)
            continue

        # 2. Must correspond to a known evidence record in audit
        if not exp_h:
            if orig_rel not in conflict_logged:
                log("archive recovery conflict", f"{orig_rel} archive={arch_rel} reason=no_evidence_audit_record")
                conflict_logged.add(orig_rel)
            continue

        # 3. Check if an archive operation was legitimately started/logged
        has_legit_op = bool(
            (op_info and op_info["status"] in ("in_progress", "logged", "completed") and op_info["sha256"] == exp_h)
            or (orig_rel in arch_logged and arch_logged[orig_rel] == exp_h)
        )
        if not has_legit_op:
            # Copy in evidence_archive/ appeared outside archive_old_evidence -> keep original and flag conflict!
            if orig_rel not in conflict_logged:
                log("archive recovery conflict", f"{orig_rel} archive={arch_rel} reason=uninitiated_external_archive_copy")
                conflict_logged.add(orig_rel)
            continue

        # 4. Check alert eligibility (never delete original if alert is pending or dispatch incomplete!)
        with R.interprocess_db_lock(DB_PATH):
            archivable, elig_reason = _is_evidence_archivable(db, fname)
        if not archivable:
            def _mark_abort(conn):
                conn.execute("UPDATE evidence_archive_ops SET status='conflict_active_alert' WHERE orig_rel=?", (orig_rel,))
                if orig_rel not in conflict_logged:
                    _log_in_tx(conn, "archive recovery conflict", f"{orig_rel} archive={arch_rel} reason={elig_reason}")
                    conflict_logged.add(orig_rel)
            R.run_atomic_tx(db, DBL, _mark_abort, db_path=DB_PATH)
            continue

        # 5. Check if process crashed before destination copy completed
        if not os.path.isfile(arch_rel):
            if os.path.isfile(orig_rel) and op_info and op_info["status"] == "in_progress":
                def _rb_pre(conn):
                    conn.execute("UPDATE evidence_archive_ops SET status='rolled_back_pre_copy' WHERE orig_rel=?", (orig_rel,))
                    _log_in_tx(conn, "archive recovery rolled back", f"{orig_rel} reason=interrupted_before_copy")
                R.run_atomic_tx(db, DBL, _rb_pre, db_path=DB_PATH)
            continue

        # 6. Verify SHA-256 of destination (and original if still present on disk)
        with open(arch_rel, "rb") as af:
            arch_h = hashlib.sha256(af.read()).hexdigest()
        orig_exists = os.path.isfile(orig_rel)
        orig_h = None
        if orig_exists:
            with open(orig_rel, "rb") as of:
                orig_h = hashlib.sha256(of.read()).hexdigest()

        if arch_h != exp_h or (orig_exists and orig_h != exp_h):
            def _mark_hash_conflict(conn):
                conn.execute("UPDATE evidence_archive_ops SET status='conflict_hash_mismatch' WHERE orig_rel=?", (orig_rel,))
                if orig_rel not in conflict_logged:
                    _log_in_tx(
                        conn,
                        "archive recovery conflict",
                        f"{orig_rel} archive={arch_rel} reason=hash_mismatch exp={exp_h[:12]} orig={(orig_h or 'none')[:12]} arch={arch_h[:12]}"
                    )
                    conflict_logged.add(orig_rel)
            R.run_atomic_tx(db, DBL, _mark_hash_conflict, db_path=DB_PATH)
            continue

        # 7. Valid interrupted archive of an eligible resolved alert with verified SHA-256 -> complete recovery!
        need_audit_log = orig_rel not in arch_logged
        need_op_complete = bool(op_info and op_info["status"] != "completed")
        if need_audit_log or orig_exists or need_op_complete:
            def _complete_rec(conn):
                if orig_rel not in arch_logged:
                    _log_in_tx(conn, "evidence archived", f"{orig_rel} archive={arch_rel} sha256={arch_h} by=startup_recovery")
                conn.execute(
                    "UPDATE evidence_archive_ops SET status='completed', completed_ts=? WHERE orig_rel=?",
                    (time.time(), orig_rel)
                )
            R.run_atomic_tx(db, DBL, _complete_rec, db_path=DB_PATH)
            if orig_exists:
                try: os.remove(orig_rel)
                except OSError as _e:
                    logger.debug("_recover_interrupted_archives: suppressed OSError: %s", _e)


_sync_alerts_from_db(reset_stuck_in_flight=True)
_recover_interrupted_archives()


def archive_old_evidence(retention_days=None, who="system", _allow_test_override=False):
    """Reversible, crash-safe evidence archiving (P1-H, P1-E):
    - Journals each archive operation in evidence_archive_ops before copying so _recover_interrupted_archives
      can distinguish legitimate interrupted archives from external/unlogged copies.
    - Strictly excludes evidence belonging to pending alerts or confirmed alerts with incomplete patrol dispatch.
    - Verifies realpath containment, forbids symlinks, checks SHA-256 before and after copy, and enforces >= 7d floor."""
    cfg_days = float(DEFAULTS.get("evidence_retention_days", 30))
    if os.path.exists("mersad_config.json"):
        try:
            cfg_days = float(json.load(open("mersad_config.json", encoding="utf-8")).get("evidence_retention_days", 30))
        except Exception as _e:
            logger.debug("archive_old_evidence: suppressed Exception: %s", _e)
    raw_days = float(retention_days if retention_days is not None else cfg_days)
    if raw_days <= 0:
        return {"archived": 0, "files": [], "skipped_active": 0}
    eff_days = raw_days if _allow_test_override else max(MIN_RETENTION_DAYS, raw_days)
    cutoff = time.time() - eff_days * 86400.0

    os.makedirs("evidence", exist_ok=True)
    os.makedirs("evidence_archive", exist_ok=True)
    ev_root = os.path.realpath("evidence")
    arch_root = os.path.realpath("evidence_archive")

    with R.interprocess_db_lock(DB_PATH):
        R.migrate_db(db, DBL)
        ev_rows = db.execute("SELECT ts, ref FROM audit WHERE action='evidence' ORDER BY i ASC").fetchall()
        already_arch = {
            str(r[0]).partition(" sha256=")[0].strip()
            for r in db.execute("SELECT ref FROM audit WHERE action IN ('evidence archived', 'evidence purged')").fetchall()
        }

    archived_files = []
    skipped_active = 0
    for ts, ref in ev_rows:
        if ts > cutoff or " sha256=" not in str(ref):
            continue
        rel_path, _, rest = str(ref).partition(" sha256=")
        rel_path = rel_path.strip()
        exp_hash = rest.strip().split()[0]
        bname = os.path.basename(rel_path)
        if rel_path in already_arch or not bname.endswith(".jpg") or "/" in rel_path[len("evidence/"):] or ".." in rel_path:
            continue

        with R.interprocess_db_lock(DB_PATH):
            archivable, _ = _is_evidence_archivable(db, bname)
        if not archivable:
            skipped_active += 1
            continue

        if os.path.islink(rel_path) or not os.path.isfile(rel_path):
            continue
        real_src = os.path.realpath(rel_path)
        if os.path.commonpath([ev_root, real_src]) != ev_root:
            continue
        with open(real_src, "rb") as ef:
            actual_hash = hashlib.sha256(ef.read()).hexdigest()
        if actual_hash != exp_hash:
            continue

        arch_rel = f"evidence_archive/{bname}"
        if os.path.lexists(arch_rel) and os.path.islink(arch_rel):
            continue
        real_dst = os.path.realpath(arch_rel)
        if os.path.commonpath([arch_root, real_dst]) != arch_root:
            continue

        # Stage 1: Record 'in_progress' in evidence_archive_ops before touching evidence_archive/
        def _start_op(conn):
            ok_elig, _ = _is_evidence_archivable(conn, bname)
            if not ok_elig:
                return False
            conn.execute(
                """INSERT INTO evidence_archive_ops(orig_rel, arch_rel, sha256, started_ts, completed_ts, who, status)
                   VALUES(?, ?, ?, ?, 0, ?, 'in_progress')
                   ON CONFLICT(orig_rel) DO UPDATE SET arch_rel=excluded.arch_rel, sha256=excluded.sha256,
                     started_ts=excluded.started_ts, completed_ts=0, who=excluded.who, status='in_progress'""",
                (rel_path, arch_rel, actual_hash, time.time(), str(who))
            )
            return True

        if not R.run_atomic_tx(db, DBL, _start_op, db_path=DB_PATH):
            skipped_active += 1
            continue

        tmp_dst = real_dst + f".part.{os.getpid()}"
        try:
            # Stage 2: Copy via temp file, verify SHA-256, and atomically replace destination
            shutil.copy2(real_src, tmp_dst)
            with open(tmp_dst, "rb") as af:
                copied_hash = hashlib.sha256(af.read()).hexdigest()
            if copied_hash != exp_hash:
                try: os.remove(tmp_dst)
                except OSError as _e:
                    logger.debug("archive_old_evidence: suppressed OSError: %s", _e)
                R.run_atomic_tx(
                    db, DBL,
                    lambda c: c.execute("UPDATE evidence_archive_ops SET status='failed_copy_hash' WHERE orig_rel=?", (rel_path,)),
                    db_path=DB_PATH
                )
                continue
            os.replace(tmp_dst, real_dst)

            # Stage 3: Re-check eligibility and record 'evidence archived' in audit + status='logged'
            def _log_op(conn):
                ok_elig, _ = _is_evidence_archivable(conn, bname)
                if not ok_elig:
                    conn.execute("UPDATE evidence_archive_ops SET status='aborted_active_alert' WHERE orig_rel=?", (rel_path,))
                    return False
                _log_in_tx(conn, "evidence archived", f"{rel_path} archive={arch_rel} sha256={actual_hash} retention_days={eff_days} by={who}")
                conn.execute("UPDATE evidence_archive_ops SET status='logged' WHERE orig_rel=?", (rel_path,))
                return True

            if not R.run_atomic_tx(db, DBL, _log_op, db_path=DB_PATH):
                try: os.remove(real_dst)
                except OSError as _e:
                    logger.debug("archive_old_evidence: suppressed OSError: %s", _e)
                skipped_active += 1
                continue

            # Stage 4: Remove original file and mark operation 'completed'
            os.remove(real_src)
            R.run_atomic_tx(
                db, DBL,
                lambda c: c.execute("UPDATE evidence_archive_ops SET status='completed', completed_ts=? WHERE orig_rel=?", (time.time(), rel_path)),
                db_path=DB_PATH
            )
            archived_files.append(rel_path)
            already_arch.add(rel_path)
        except OSError:
            if os.path.exists(tmp_dst):
                try: os.remove(tmp_dst)
                except OSError as _e:
                    logger.debug("archive_old_evidence: suppressed OSError: %s", _e)
    return {"archived": len(archived_files), "files": archived_files, "skipped_active": skipped_active, "retention_days": eff_days}


def purge_archived_evidence(archive_retention_days=90, who="system", _allow_test_override=False):
    """Final irreversible deletion of already-archived evidence files after archive_retention_days (P1-H)."""
    eff_days = float(archive_retention_days) if _allow_test_override else max(30.0, float(archive_retention_days))
    cutoff = time.time() - eff_days * 86400.0
    if not os.path.isdir("evidence_archive"):
        return {"purged": 0, "files": []}
    arch_root = os.path.realpath("evidence_archive")
    with R.interprocess_db_lock(DB_PATH):
        arch_rows = db.execute("SELECT ts, ref FROM audit WHERE action='evidence archived' ORDER BY i ASC").fetchall()
        already_purged = {
            str(r[0]).partition(" sha256=")[0].strip()
            for r in db.execute("SELECT ref FROM audit WHERE action='evidence purged'").fetchall()
        }
    purged = []
    for ts, ref in arch_rows:
        if ts > cutoff or " sha256=" not in str(ref):
            continue
        orig_rel = str(ref).partition(" ")[0].strip()
        if orig_rel in already_purged:
            continue
        bname = os.path.basename(orig_rel)
        with R.interprocess_db_lock(DB_PATH):
            archivable, _ = _is_evidence_archivable(db, bname)
        if not archivable:
            continue
        arch_rel = f"evidence_archive/{bname}"
        exp_hash = str(ref).partition(" sha256=")[2].strip().split()[0]
        if os.path.islink(arch_rel) or not os.path.isfile(arch_rel):
            continue
        real_arch = os.path.realpath(arch_rel)
        if os.path.commonpath([arch_root, real_arch]) != arch_root:
            continue
        with open(real_arch, "rb") as af:
            actual_h = hashlib.sha256(af.read()).hexdigest()
        if actual_h != exp_hash:
            continue
        try:
            os.remove(real_arch)
            log("evidence purged", f"{orig_rel} archive={arch_rel} sha256={actual_h} by={who}")
            purged.append(orig_rel)
            already_purged.add(orig_rel)
        except OSError as _e:
            logger.debug("purge_archived_evidence: suppressed OSError: %s", _e)
    return {"purged": len(purged), "files": purged}


def verify():
    """Verify both the SHA-256 audit hash chain AND the physical integrity of active and archived evidence files (P1-H, P1-E).
    - Active evidence: must exist in evidence/ (not a symlink) with matching SHA-256.
    - Archived evidence: must have an 'evidence archived' record AND exist in evidence_archive/ with matching SHA-256
      (unless also recorded in 'evidence purged')."""
    prev = "0" * 64
    with DBL:
        rows = db.execute("SELECT i, ts, action, ref, prev, hash FROM audit ORDER BY i").fetchall()
    archived_map = {}
    purged_map = {}
    for i, ts, ac, ref, p, h in rows:
        if p != prev or chain_hash(p, i, ts, ac, ref) != h:
            return f"TAMPERING DETECTED at record #{i}"
        if ac == "evidence archived" and " sha256=" in str(ref):
            rel_p = str(ref).partition(" ")[0].strip()
            arch_h = str(ref).partition(" sha256=")[2].strip().split()[0]
            archived_map[rel_p] = arch_h
        elif ac == "evidence purged" and " sha256=" in str(ref):
            rel_p = str(ref).partition(" ")[0].strip()
            purg_h = str(ref).partition(" sha256=")[2].strip().split()[0]
            purged_map[rel_p] = purg_h
        prev = h

    archived_ok = 0
    purged_ok = 0
    for i, ts, ac, ref, p, h in rows:
        if ac == "evidence" and " sha256=" in str(ref):
            rel_path, _, rest = str(ref).partition(" sha256=")
            rel_path = rel_path.strip()
            exp_hash = rest.strip().split()[0]
            bname = os.path.basename(rel_path)
            arch_path = f"evidence_archive/{bname}"

            if rel_path in purged_map and purged_map[rel_path] == exp_hash and rel_path in archived_map:
                purged_ok += 1
            elif rel_path in archived_map and archived_map[rel_path] == exp_hash:
                if not os.path.isfile(arch_path) or os.path.islink(arch_path):
                    return f"TAMPERING DETECTED: missing archived evidence file {arch_path} (record #{i})"
                with open(arch_path, "rb") as af:
                    arch_actual = hashlib.sha256(af.read()).hexdigest()
                if arch_actual != exp_hash:
                    return f"TAMPERING DETECTED: modified archived evidence file {arch_path} (record #{i})"
                if os.path.lexists(rel_path):
                    if os.path.islink(rel_path):
                        return f"TAMPERING DETECTED: symlink at evidence path {rel_path} (record #{i})"
                    with open(rel_path, "rb") as ef:
                        if hashlib.sha256(ef.read()).hexdigest() != exp_hash:
                            return f"TAMPERING DETECTED: modified evidence file {rel_path} (record #{i})"
                archived_ok += 1
            elif os.path.isfile(rel_path) and not os.path.islink(rel_path):
                with open(rel_path, "rb") as ef:
                    actual_hash = hashlib.sha256(ef.read()).hexdigest()
                if actual_hash != exp_hash:
                    return f"TAMPERING DETECTED: modified evidence file {rel_path} (record #{i})"
            else:
                return f"TAMPERING DETECTED: missing evidence file {rel_path} (record #{i})"
    parts = [f"{len(rows)} records"]
    if archived_ok:
        parts.append(f"{archived_ok} archived")
    if purged_ok:
        parts.append(f"{purged_ok} purged")
    return f"Audit chain OK ({', '.join(parts)})"


def blur_unmatched_faces(frame, unmatched_boxes):
    """Blur bystander/unmatched faces in evidence frames before saving to disk or sending to Telegram (P2-K)."""
    if frame is None or getattr(frame, "size", 0) == 0 or not unmatched_boxes:
        return frame
    out = frame.copy()
    H, W = out.shape[:2]
    for (x, y, bw, bh) in unmatched_boxes:
        x1, y1 = max(0, int(x)), max(0, int(y))
        x2, y2 = min(W, int(x + bw)), min(H, int(y + bh))
        if x2 > x1 + 4 and y2 > y1 + 4:
            roi = out[y1:y2, x1:x2]
            out[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (31, 31), 15)
    return out


def alert_text(msg, subject, cam, ts, extra=""):
    """What the patrol / operator sees on the phone."""
    prio = "🔴 أولوية قصوى" if msg in HIGH else "🟠 أولوية متوسطة" if msg in MID else "🔵 للعلم"
    return (f"{prio} — مرصاد AI\n{AR.get(msg, msg)}\n🔎 {subject}{extra}\n📍 {cam} · 🕒 {ts}\n"
            f"⚠️ رصد آلي، ويتطلب تأكيداً بشرياً قبل أي إجراء.")


def _make_ops_notify_callback(aid):
    """Build the on_done callback for one operations-room Telegram send (P0).
    Records the outcome in alerts.notify_status / notify_attempts, and — unlike the old code —
    schedules an automatic retry for definite failures: up to OPS_NOTIFY_MAX_ATTEMPTS total sends
    (1 initial + 3 retries) with OPS_RETRY_BACKOFF_SEC backoff via next_retry_ts.
    'not_configured' is never retried (no token/chat configured), and 'uncertain' timeouts are
    never auto-retried (the message may already have been delivered — same rule as patrol dispatch)."""
    def _on_ops_notify(ok, err_str):
        try:
            def _tx(conn):
                row = conn.execute(
                    "SELECT COALESCE(notify_attempts,0) FROM alerts WHERE id=?", (aid,)
                ).fetchone()
                attempts = int(row[0] or 0) + 1 if row else 1
                if ok:
                    status, nxt = "sent", 0.0
                elif err_str == "not_configured":
                    status, nxt = "not_configured", 0.0
                elif isinstance(err_str, str) and err_str.startswith("UNCERTAIN_TIMEOUT"):
                    status, nxt = "uncertain", 0.0
                else:
                    status = "failed"
                    nxt = 0.0
                    if attempts <= OPS_NOTIFY_MAX_ATTEMPTS - 1:
                        nxt = time.time() + OPS_RETRY_BACKOFF_SEC[attempts - 1]
                conn.execute(
                    "UPDATE alerts SET notify_status=?, notify_attempts=?, next_retry_ts=? WHERE id=?",
                    (status, attempts, nxt, aid)
                )
                if status == "failed" and nxt:
                    _log_in_tx(conn, "ops notify retry scheduled",
                               f"id={aid} attempt={attempts} retry_in={int(nxt - time.time())}s")
            R.run_atomic_tx(db, DBL, _tx, db_path=DB_PATH)
        except Exception as _e:
            logger.debug("_on_ops_notify: suppressed Exception: %s", _e)
    return _on_ops_notify


def _find_due_ops_alerts(now=None):
    """Pending alerts whose operations-room notification failed and is due for an automatic retry (P0)."""
    if now is None:
        now = time.time()
    with DBL:
        rows = db.execute(
            "SELECT id FROM alerts WHERE status='pending' AND COALESCE(notify_status,'')='failed' "
            "AND COALESCE(notify_attempts,0) < ? AND COALESCE(next_retry_ts,0) <= ? ORDER BY id ASC",
            (OPS_NOTIFY_MAX_ATTEMPTS, now)
        ).fetchall()
    return [int(r[0]) for r in rows]


def _send_ops_alert(aid):
    """Rebuild and resend one failed operations-room alert (P0). Best-effort; never raises.
    Claims the alert first (notify_status='retrying' + a 120s grace window in next_retry_ts) so
    the background loop and a manual retry can never double-send the same alert."""
    try:
        with DBL:
            row = db.execute(
                "SELECT msg, subject, cam, img, ts_str FROM alerts WHERE id=?", (int(aid),)
            ).fetchone()
        if not row:
            return False
        msg, subject, cam, img, ts_str = row
        claimed = R.run_atomic_tx(
            db, DBL,
            lambda c: c.execute(
                "UPDATE alerts SET notify_status='retrying', next_retry_ts=? WHERE id=? "
                # P1: 'not_configured' alerts may be retried manually after the operator fixes
                # the Telegram configuration (automatic retries still never touch them).
                "AND COALESCE(notify_status,'') IN ('failed','uncertain','not_configured')",
                (time.time() + 120.0, int(aid))
            ).rowcount,
            db_path=DB_PATH
        )
        if not claimed:
            return False
        no_disp = is_no_dispatch_msg(msg)
        btns = None if no_disp else [
            [("✅ تأكيد وتوجيه الدورية", f"c:{aid}"), ("📝 تسجيل فقط", f"a:{aid}")],
            [("❌ تجاهل (تحقق خاطئ)", f"d:{aid}")]
        ]
        if no_disp and msg == "POSSIBLE MATCH (visual check)":
            btns = [[("📝 تسجيل فقط", f"a:{aid}"), ("❌ تجاهل (تحقق خاطئ)", f"d:{aid}")]]
        photo = os.path.join("evidence", img) if img else None
        if photo and not os.path.exists(photo):
            photo = None
        send_alert(
            alert_text(msg, subject, cam, ts_str or ""),
            photo,
            buttons=btns,
            idempotency_key=f"ops_alert:{aid}",
            on_done=_make_ops_notify_callback(int(aid))
        )
        return True
    except Exception:
        return False


def _retry_due_ops_alerts(now=None):
    """Resend every operations-room alert whose automatic retry is due (P0). Returns attempted alert ids."""
    retried = []
    for aid in _find_due_ops_alerts(now):
        if _send_ops_alert(aid):
            retried.append(aid)
    return retried


def retry_ops_alerts(who="operator"):
    """Manually resend all pending operations-room alerts stuck at 'failed'/'uncertain' (P0).
    P1: also retries 'not_configured' alerts (the operator fixed the Telegram configuration).
    Operator-initiated: also retries alerts whose automatic attempts are exhausted."""
    with DBL:
        rows = db.execute(
            "SELECT id FROM alerts WHERE status='pending' "
            "AND COALESCE(notify_status,'') IN ('failed','uncertain','not_configured') ORDER BY id ASC"
        ).fetchall()
    retried = [int(r[0]) for r in rows if _send_ops_alert(int(r[0]))]
    if retried:
        log("ops notify manual retry", f"by {who} retried={retried}")
    return {"ok": True, "retried": retried, "count": len(retried)}


LAST_SIGHTING = [0, 0.0]  # P1: [last registered sighting rowid, ts] — links alerts to sightings for feedback


def _recent_sighting_id(now):
    """Rowid of the most recent plate sighting, when it happened within the last 5s (P1)."""
    sid, sts = LAST_SIGHTING
    return int(sid) if sid and 0.0 <= now - sts <= 5.0 else 0


def raise_alert(msg, subject, cam, frame, ref=None, extra="", detail="", unmatched_faces=None, sighting_id=None):
    """Create or deduplicate an alert atomically across threads/processes (P0-E, P1-I, P2-K).
    - Deduplicates active pending alerts by (msg, ref), incrementing repeat_count instead of spamming new alerts.
    - Uses SQLite AUTOINCREMENT for alert IDs so concurrent OS processes never collide.
    - Cleans up temporary evidence file if the DB transaction fails."""
    now = time.time()
    ts = time.strftime("%H:%M:%S", time.localtime(now))
    ref = str(ref or subject)
    no_disp = is_no_dispatch_msg(msg)

    os.makedirs("evidence", exist_ok=True)
    safe_frame = blur_unmatched_faces(frame, unmatched_faces)
    if safe_frame is None or getattr(safe_frame, "size", 0) == 0:
        safe_frame = np.zeros((120, 320, 3), dtype=np.uint8)
    now_ms = int(now * 1000)
    tmp_name = f"{now_ms}_{uuid.uuid4().hex[:10]}.jpg"
    tmp_path = f"evidence/{tmp_name}"
    cv2.imwrite(tmp_path, safe_frame)
    with open(tmp_path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()

    def _tx(conn):
        R.migrate_db(conn, DBL)
        # P1-I: Check if a pending alert already exists for the same (msg, ref)
        existing = conn.execute(
            "SELECT id, COALESCE(repeat_count, 1) FROM alerts WHERE status='pending' AND msg=? AND ref=? ORDER BY id DESC LIMIT 1",
            (msg, ref)
        ).fetchone()
        if existing:
            ex_id, ex_rep = int(existing[0]), int(existing[1] or 1) + 1
            conn.execute(
                "UPDATE alerts SET repeat_count=?, last_seen_ts=?, ts_str=? WHERE id=?",
                (ex_rep, now, ts, ex_id)
            )
            _log_in_tx(conn, "alert repeat", f"id={ex_id} count={ex_rep} {msg} {ref}")
            return (ex_id, True, ex_rep, "")

        has_tg = bool(os.getenv("TELEGRAM_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))
        init_n_status = "pending" if has_tg else "not_configured"
        cur = conn.execute(
            "INSERT INTO alerts(ts, ts_str, msg, subject, ref, detail, cam, img, status, dispatched, "
            "dispatch_status, repeat_count, last_seen_ts, notify_status, notify_attempts, sighting_id) "
            "VALUES(?,?,?,?,?,?,?,?,'pending',0,'not_required',1,?,?,0,?)",
            (now, ts, msg, subject, ref, detail or "", cam, tmp_name, now, init_n_status,
             int(sighting_id) if sighting_id else _recent_sighting_id(now))
        )
        aid = int(cur.lastrowid)
        _log_in_tx(conn, "evidence", f"{tmp_path} sha256={digest}")
        _log_in_tx(conn, "alert", f"id={aid} {msg} {ref}")
        return (aid, False, 1, tmp_name)

    try:
        aid, is_dup, rep_cnt, img_name = R.run_atomic_tx(db, DBL, _tx, db_path=DB_PATH)
    except Exception:
        if os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except OSError as _e:
                logger.debug("raise_alert: suppressed OSError: %s", _e)
        raise

    if is_dup:
        if os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except OSError as _e:
                logger.debug("raise_alert: suppressed OSError: %s", _e)
        _sync_alerts_from_db()
        bus.publish({"type": "alert_updated", "id": aid, "repeat_count": rep_cnt, "ts": ts})
        return aid

    AID[0] = max(AID[0], aid)
    EVID[aid] = tmp_path
    al = {
        "id": aid, "msg": msg, "subject": subject, "ref": ref, "detail": detail or "", "cam": cam, "ts": ts,
        "img": img_name, "dispatch_status": "not_required", "repeat_count": 1, "info_only": no_disp
    }
    _sync_alerts_from_db()
    bus.publish({"type": "alert", **al})

    btns = None if no_disp else [
        [("✅ تأكيد وتوجيه الدورية", f"c:{aid}"), ("📝 تسجيل فقط", f"a:{aid}")],
        [("❌ تجاهل (تحقق خاطئ)", f"d:{aid}")]
    ]
    if no_disp and msg == "POSSIBLE MATCH (visual check)":
        btns = [[("📝 تسجيل فقط", f"a:{aid}"), ("❌ تجاهل (تحقق خاطئ)", f"d:{aid}")]]

    send_alert(
        alert_text(msg, subject, cam, ts, extra),
        tmp_path,
        buttons=btns,
        idempotency_key=f"ops_alert:{aid}",
        on_done=_make_ops_notify_callback(aid)
    )
    return aid


def _refresh_failed_dispatches():
    _sync_alerts_from_db()
    bus.publish({"type": "failed_dispatches", "items": bus.failed_dispatches})


def _attempt_dispatch(aid, trigger="auto", is_manual=False, owner_id=None):
    """Execute one patrol dispatch attempt with an atomic SQLite lease ('in_flight' + dispatch_started_ts + dispatch_owner, P0-B).
    - Guarantees two processes/threads never own or send the same dispatch attempt simultaneously while the lease is valid.
    - Maintains lease heartbeat throughout network transmission.
    - Distinguishes uncertain timeout outcomes ('uncertain') from confirmed receipt ('sent') and definite failure ('failed')."""
    now = time.time()
    lease_owner = str(owner_id or f"{PROCESS_OWNER_ID}:att_{uuid.uuid4().hex[:6]}")

    def _claim_lease(conn):
        R.migrate_db(conn, DBL)
        row = conn.execute(
            "SELECT id, msg, subject, ref, detail, cam, ts_str, img, status, COALESCE(dispatched,0), "
            "COALESCE(dispatch_status,'pending'), COALESCE(dispatch_attempts,0), COALESCE(dispatch_started_ts,0), COALESCE(dispatch_owner,''), COALESCE(verified,0) "
            "FROM alerts WHERE id=?",
            (aid,)
        ).fetchone()
        if not row:
            return None
        _, msg, subj, ref, det, cam, ts_s, img, st, disp_int, dst, att, started_ts, prev_owner, verified = row
        if st != "confirm" or is_no_dispatch_msg(msg) or dst == "sent" or int(disp_int or 0) == 1:
            return None
        # P1: FACE MATCH dispatch requires documented human confirmation (verified=true).
        if msg == FACE_MATCH_MSG and not int(verified or 0):
            return None
        started_f = float(started_ts or 0.0)
        if dst == "in_flight" and (now - started_f) < DISPATCH_LEASE_SEC:
            return None
        if dst == "uncertain" and not is_manual:
            return None
        max_allowed = (DISPATCH_MAX_ATTEMPTS + 3) if is_manual else DISPATCH_MAX_ATTEMPTS
        if int(att or 0) >= max_allowed:
            return None
        if dst == "in_flight" and (now - started_f) >= DISPATCH_LEASE_SEC:
            _log_in_tx(conn, "dispatch lease expired recovered", f"id={aid} prev_owner={prev_owner} started_ts={started_f:.1f}")
        new_att = int(att or 0) + 1
        cur = conn.execute(
            "UPDATE alerts SET dispatch_status='in_flight', dispatch_started_ts=?, dispatch_attempts=?, dispatch_owner=? "
            "WHERE id=? AND status='confirm' AND COALESCE(dispatched,0)=0 AND COALESCE(dispatch_status,'pending')=? AND COALESCE(dispatch_started_ts,0)=?",
            (now, new_att, lease_owner, aid, dst, started_ts)
        )
        if cur.rowcount != 1:
            return None
        _log_in_tx(conn, "dispatch attempt", f"id={aid} attempt=#{new_att} owner={lease_owner} trigger={trigger} {msg} {ref}")
        return ({"id": aid, "msg": msg, "subject": subj, "ref": ref, "detail": det, "cam": cam, "ts": ts_s, "img": img}, new_att)

    claimed = R.run_atomic_tx(db, DBL, _claim_lease, db_path=DB_PATH)
    if not claimed:
        return False
    al, attempt_no = claimed

    ev_path = EVID.get(aid) or (os.path.join("evidence", al.get("img", "")) if al.get("img") else None)
    if ev_path and not os.path.exists(ev_path):
        ev_path = None

    # P0-B item 2: Renew lease heartbeat while send_alert is executing so an active slow transfer never loses its lease
    hb_stop = threading.Event()
    def _lease_heartbeat():
        interval = max(0.05, min(2.0, DISPATCH_LEASE_SEC * 0.35))
        while not hb_stop.wait(interval):
            try:
                R.run_atomic_tx(
                    db, DBL,
                    lambda c: c.execute(
                        "UPDATE alerts SET dispatch_started_ts=? WHERE id=? AND dispatch_status='in_flight' AND dispatch_owner=?",
                        (time.time(), aid, lease_owner)
                    ),
                    db_path=DB_PATH
                )
            except Exception as _e:
                logger.debug("_lease_heartbeat: suppressed Exception: %s", _e)
    hb_thread = threading.Thread(target=_lease_heartbeat, daemon=True)
    hb_thread.start()

    idem_key = f"patrol_dispatch:{aid}:att:{attempt_no}"
    is_uncertain = False
    err_detail = ""
    ok = False
    try:
        res_send = send_alert(
            f"🚓 توجيه دورية (مؤكَّد من الضابط)\n{AR.get(al['msg'], al['msg'])}\n{al['subject']}\n"
            f"الكاميرا: {al['cam']}\nالوقت: {al['ts']}\n⚠️ بلاغ مبني على رصد آلي أكّده ضابط العمليات. "
            f"تحقّق بنفسك من المركبة أو الشخص قبل أي إجراء.",
            ev_path,
            "TELEGRAM_PATROL_CHAT_ID",
            sync=True,
            idempotency_key=idem_key
        )
        if res_send == "uncertain" or (isinstance(res_send, tuple) and len(res_send) >= 2 and res_send[1] == "uncertain"):
            ok = False
            is_uncertain = True
        else:
            ok = bool(res_send)
            meta = _notify_mod.LAST_SEND_OUTCOMES.get(idem_key) or {}
            if not ok and meta.get("uncertain"):
                is_uncertain = True
                err_detail = str(meta.get("error") or "")
            elif not ok and meta.get("error") == "not_configured":
                # P1: Telegram is not configured (no token/chat id) — this is NOT a network
                # failure and must not be retried automatically (see _finalize_lease).
                err_detail = "not_configured"
    except (UncertainDeliveryError, TimeoutError, socket.timeout) as te:
        ok = False
        is_uncertain = True
        err_detail = redact_url(te)
    except Exception as ex:
        ok = False
        is_uncertain = _notify_mod._is_timeout_error(ex)
        err_detail = redact_url(ex)
    finally:
        hb_stop.set()

    final_status = ["failed"]

    def _finalize_lease(conn):
        cur_row = conn.execute(
            "SELECT COALESCE(dispatched,0), COALESCE(dispatch_status,''), COALESCE(dispatch_owner,'') FROM alerts WHERE id=?",
            (aid,)
        ).fetchone()
        if not cur_row:
            return
        cur_disp, cur_dst, cur_owner = cur_row
        # Never overwrite an alert that was already marked sent, and never allow an evicted lease owner to clobber a newer owner!
        if int(cur_disp or 0) == 1 or cur_dst == "sent":
            final_status[0] = "sent"
            return
        if cur_owner and cur_owner != lease_owner:
            final_status[0] = cur_dst
            return

        if ok and not is_uncertain:
            final_status[0] = "sent"
            conn.execute(
                "UPDATE alerts SET dispatched=1, dispatch_status='sent', dispatch_started_ts=0, dispatch_owner='', next_retry_ts=0, last_error='' WHERE id=?",
                (aid,)
            )
            _log_in_tx(conn, "dispatch sent", f"id={aid} attempt=#{attempt_no} owner={lease_owner} {al['msg']} {al['ref']}")
        elif is_uncertain:
            final_status[0] = "uncertain"
            u_msg = "نتيجة الإرسال غير محسومة بسبب انتهاء مهلة الشبكة — تحقق من وصول البلاغ للدوريات قبل الإعادة اليدوية"
            if err_detail:
                u_msg = f"{u_msg} ({err_detail[:80]})"
            conn.execute(
                "UPDATE alerts SET dispatched=0, dispatch_status='uncertain', dispatch_started_ts=0, dispatch_owner='', next_retry_ts=0, last_error=? WHERE id=?",
                (u_msg, aid)
            )
            _log_in_tx(conn, "dispatch uncertain", f"id={aid} attempt=#{attempt_no} owner={lease_owner} {al['msg']} {al['ref']}")
        elif err_detail == "not_configured":
            # P1: Telegram is not configured — mark as failed with the attempts exhausted so the
            # retry loop never retries it automatically; it stays visible in 'failed dispatches'
            # and can be retried MANUALLY after the operator configures Telegram.
            final_status[0] = "not_configured"
            conn.execute(
                "UPDATE alerts SET dispatched=0, dispatch_status='failed', dispatch_started_ts=0, dispatch_owner='', next_retry_ts=0, "
                "last_error=?, dispatch_attempts=? WHERE id=?",
                ("تيليجرام غير مهيأ (TELEGRAM_TOKEN أو TELEGRAM_PATROL_CHAT_ID مفقود) — لن تُعاد المحاولة تلقائياً؛ هيّئ تيليجرام ثم أعد الإرسال يدوياً",
                 DISPATCH_MAX_ATTEMPTS, aid)
            )
            _log_in_tx(conn, "dispatch not_configured", f"id={aid} attempt=#{attempt_no} owner={lease_owner} {al['msg']} {al['ref']}")
        else:
            final_status[0] = "failed"
            has_retries_left = attempt_no < DISPATCH_MAX_ATTEMPTS
            backoff = DISPATCH_RETRY_BASE_SEC * attempt_no
            next_ts = (time.time() + backoff) if has_retries_left else 0.0
            err_msg = (
                "تعذّر الوصول إلى قناة الدوريات (سيتم إعادة المحاولة تلقائياً)"
                if has_retries_left else "استُنفدت المحاولات التلقائية — يتطلب تدخلاً يدوياً"
            )
            conn.execute(
                "UPDATE alerts SET dispatched=0, dispatch_status='failed', dispatch_started_ts=0, dispatch_owner='', next_retry_ts=?, last_error=? WHERE id=?",
                (next_ts, err_msg, aid)
            )
            _log_in_tx(conn, "dispatch failed or skipped", f"id={aid} attempt=#{attempt_no} owner={lease_owner} retry_in={int(backoff) if has_retries_left else 0}s {al['msg']} {al['ref']}")

    def _finalize_and_sync(conn):
        _finalize_lease(conn)
        if final_status[0] == "sent":
            bus.failed_dispatches[:] = [x for x in bus.failed_dispatches if x.get("id") != aid]
        else:
            f_rows = conn.execute(
                "SELECT id, msg, subject, ref, detail, cam, ts_str, img, COALESCE(dispatch_status,'failed'), "
                "COALESCE(dispatch_attempts,0), COALESCE(next_retry_ts,0), COALESCE(last_error,''), COALESCE(dispatch_owner,'') "
                "FROM alerts WHERE status='confirm' AND COALESCE(dispatched,0)=0 "
                "AND COALESCE(dispatch_status,'failed') IN ('pending','in_flight','failed','uncertain') ORDER BY id DESC"
            ).fetchall()
            bus.failed_dispatches[:] = [
                {"id": r[0], "msg": r[1], "subject": r[2], "ref": r[3], "detail": r[4] or "", "cam": r[5], "ts": r[6], "img": r[7],
                 "dispatch_status": r[8], "attempts": r[9], "next_retry_ts": r[10], "last_error": r[11], "dispatch_owner": r[12]}
                for r in f_rows
            ]

    R.run_atomic_tx(db, DBL, _finalize_and_sync, db_path=DB_PATH)
    if final_status[0] == "sent":
        EVID.pop(aid, None)
    _refresh_failed_dispatches()
    bus.publish({"type": "dispatched", "id": aid, "ok": final_status[0] == "sent", "attempt": attempt_no,
                 "dispatch_status": final_status[0]})
    # P1: no ops-room warning when Telegram is not configured (it could not be delivered either).
    if final_status[0] not in ("sent", "not_configured") and (attempt_no == 1 or attempt_no == DISPATCH_MAX_ATTEMPTS or final_status[0] == "uncertain"):
        exhausted_note = (
            " (نتيجة غير محسومة بسبب مهلة الشبكة — راجع يدوياً!)"
            if final_status[0] == "uncertain"
            else (" (استُنفدت المحاولات التلقائية!)" if attempt_no >= DISPATCH_MAX_ATTEMPTS else "")
        )
        send_alert(
            f"⚠️ تنبيه غرفة العمليات: تعذّر تأكيد إيصال البلاغ #{aid} ({al['subject']}) إلى قروب الدوريات (المحاولة #{attempt_no}){exhausted_note}. "
            f"البلاغ محفوظ في قائمة «توجيهات لم تصل».",
            chat_env="TELEGRAM_CHAT_ID",
            sync=False,
            idempotency_key=f"ops_dispatch_warn:{aid}:{attempt_no}:{final_status[0]}"
        )
    return final_status[0] == "sent"


def dispatch(al_or_aid, trigger="auto", is_manual=False):
    """Trigger patrol dispatch in a background worker thread so decide(), Telegram listener, and camera loop never block."""
    aid = al_or_aid["id"] if isinstance(al_or_aid, dict) else int(al_or_aid)
    t = threading.Thread(target=_attempt_dispatch, args=(aid, trigger, is_manual), daemon=True)
    t.start()
    t.join(timeout=0.05)
    with DBL:
        r = db.execute("SELECT dispatched FROM alerts WHERE id=?", (aid,)).fetchone()
        return bool(r and r[0] == 1)


def retry_dispatch(aid, who="operator"):
    """Explicit manual retry policy for failed or uncertain patrol dispatches (P1-F, P0-B).
    Logs the manual retry request and executes an atomic dispatch attempt without resetting audit history."""
    now = time.time()
    with DBL:
        row = db.execute(
            "SELECT status, COALESCE(dispatched,0), COALESCE(dispatch_status,''), COALESCE(dispatch_attempts,0), COALESCE(dispatch_started_ts,0) "
            "FROM alerts WHERE id=?",
            (aid,)
        ).fetchone()
        if not row or row[0] != "confirm":
            return {"ok": False, "error": "التنبيه غير موجود أو غير مؤكّد"}
        if int(row[1] or 0) == 1 or row[2] == "sent":
            return {"ok": True, "already_sent": True, "dispatch_status": "sent"}
        if row[2] == "in_flight" and (now - float(row[4] or 0.0)) < DISPATCH_LEASE_SEC:
            return {"ok": False, "error": "توجد محاولة إرسال جارية حالياً لهذا البلاغ"}
        if int(row[3] or 0) >= DISPATCH_MAX_ATTEMPTS + 3:
            return {"ok": False, "error": "تجاوز البلاغ الحد الأقصى لمحاولات الإعادة اليدوية؛ تحقق من إعدادات تيليجرام والشبكة"}
    log("manual dispatch retry requested", f"id={aid} by {who}")
    ok = dispatch(aid, trigger=f"manual:{who}", is_manual=True)
    with DBL:
        st, att = db.execute("SELECT dispatch_status, dispatch_attempts FROM alerts WHERE id=?", (aid,)).fetchone()
    return {"ok": ok, "dispatch_status": st, "attempts": att}


def _find_due_dispatches(now=None):
    """Return list of confirmed alert IDs that are eligible for automatic dispatch or lease recovery (P0-B)."""
    if now is None:
        now = time.time()
    with DBL:
        rows = db.execute(
            "SELECT id, msg FROM alerts WHERE status='confirm' AND COALESCE(dispatched, 0) = 0 AND ("
            "  (COALESCE(dispatch_status,'pending') IN ('pending','failed') "
            "   AND COALESCE(dispatch_attempts,0) < ? "
            "   AND (COALESCE(next_retry_ts,0) <= 0 OR next_retry_ts <= ?)) "
            "  OR (dispatch_status='in_flight' AND (? - COALESCE(dispatch_started_ts,0)) >= ?)"
            ") ORDER BY id ASC",
            (DISPATCH_MAX_ATTEMPTS, now, now, DISPATCH_LEASE_SEC)
        ).fetchall()
    return [r[0] for r in rows if not is_no_dispatch_msg(r[1])]


def _dispatch_retry_loop(stop_event=None):
    """Background scheduler that:
    1) Picks up pending/failed dispatches (including attempts==0 and next_retry_ts==0, P0-B),
    2) Recovers expired in_flight leases without touching active valid leases,
    3) Periodically synchronizes alerts from SQLite across processes (P0-E) and runs scheduled archiving (P1-H)."""
    last_arch = time.time()
    while not (stop_event and stop_event.is_set()):
        try:
            now = time.time()
            _sync_alerts_from_db(reset_stuck_in_flight=False)
            due = _find_due_dispatches(now)
            for aid in due:
                if stop_event and stop_event.is_set():
                    break
                _attempt_dispatch(aid, trigger="auto_retry", is_manual=False)

            # P0: automatic retry of failed operations-room notifications (separate from patrol dispatch).
            _retry_due_ops_alerts(now)

            if now - last_arch > 3600:
                last_arch = now
                archive_old_evidence(who="periodic_scheduler")
        except Exception as e:
            logger.debug("Retry loop error: %s", e)
        time.sleep(0.25)


def decide(aid, action, who, verified=False):
    """Human decision (keyboard, dashboard, or Telegram).
    Rejects 'confirm' on INFO_ONLY / POSSIBLE MATCH alerts on the server (P1-F).
    P1: 'confirm' on a FACE MATCH alert is rejected unless verified=True (documented human
    confirmation); a confirmed/dismissed alert is recorded as operator feedback."""
    if action not in ("confirm", "ack", "dismiss") or not str(who or "").strip():
        return False

    def _tx(conn):
        R.migrate_db(conn, DBL)
        row = conn.execute("SELECT id, msg, subject, ref, detail, cam, ts_str, img, status, COALESCE(verified,0), COALESCE(sighting_id,0), COALESCE(ts,0) FROM alerts WHERE id=?", (aid,)).fetchone()
        if not row or row[8] != "pending":
            return None
        msg = row[1]
        if action == "confirm" and is_no_dispatch_msg(msg):
            return False
        if action == "confirm" and msg == FACE_MATCH_MSG and not verified:
            return False
        disp_st = "pending" if action == "confirm" else "not_required"
        # Schedule immediate retry fallback (now + 1.5s) in case the process crashes before worker thread starts (P1-F)
        next_rt = (time.time() + 1.5) if action == "confirm" else 0.0
        new_verified = int(bool(verified)) if action == "confirm" else int(row[9] or 0)
        conn.execute(
            "UPDATE alerts SET status=?, decided_by=?, decided_ts=?, dispatch_status=?, next_retry_ts=?, verified=? WHERE id=? AND status='pending'",
            (action, str(who), time.time(), disp_st, next_rt, new_verified, aid)
        )
        _log_in_tx(conn, "operator " + action, f"id={aid} {msg} {row[3]} by {who}")
        return {"id": row[0], "msg": msg, "subject": row[2], "ref": row[3], "detail": row[4], "cam": row[5], "ts": row[6], "img": row[7], "disp_st": disp_st,
                "sighting_id": int(row[10] or 0), "ts_num": float(row[11] or 0.0)}

    res = R.run_atomic_tx(db, DBL, _tx, db_path=DB_PATH)
    if not res:
        return False
    # P1: record the operator's decision as feedback; a 'dismiss' excludes the sighting from
    # the next training run (insights._fetch_sightings). 'ack' is not an opinion and is not recorded.
    if action in ("confirm", "dismiss"):
        R.record_feedback(sighting_id=res.get("sighting_id", 0), alert_id=aid, ts=res.get("ts_num"),
                          plate=res.get("ref", ""), cam=res.get("cam", ""), action=action, who=who)
    _sync_alerts_from_db()
    bus.publish({"type": "resolved", "id": aid, "action": action, "dispatch_status": res["disp_st"]})
    if action == "confirm":
        _refresh_failed_dispatches()
        dispatch(res, trigger=f"confirm:{who}")
    else:
        EVID.pop(aid, None)
    return True


def alert_info(aid):
    """Return one alert as a dict (or None), including verified/sighting_id (P1). Never raises."""
    try:
        with DBL:
            row = db.execute(
                "SELECT id, msg, subject, ref, detail, cam, ts_str, img, status, COALESCE(dispatched,0), "
                "COALESCE(dispatch_status,''), COALESCE(verified,0), COALESCE(sighting_id,0) FROM alerts WHERE id=?",
                (int(aid),)
            ).fetchone()
    except Exception:
        return None
    if not row:
        return None
    keys = ("id", "msg", "subject", "ref", "detail", "cam", "ts_str", "img", "status", "dispatched",
            "dispatch_status", "verified", "sighting_id")
    return dict(zip(keys, row))


def decision_api(d, ip):
    """Dashboard /api/decision handler (P1): validates the request and enforces the FACE MATCH
    human-confirmation gate, returning a JSON-able dict. Never raises."""
    act = d.get("action")
    if act not in ("confirm", "ack", "dismiss") or not str(d.get("id", "")).isdigit():
        return {"ok": False, "error": "طلب غير صالح"}
    aid = int(d["id"])
    verified = bool(d.get("verified") in (True, 1, "true", "1", "yes"))
    if act == "confirm":
        info = alert_info(aid)
        if info and info.get("msg") == FACE_MATCH_MSG and not verified:
            return {"ok": False,
                    "error": "تنبيه مطابقة الوجه تجريبي ويتطلب تأكيداً بشرياً موثقاً: تحقق من هوية الشخص أولاً ثم أعد الإرسال مع verified=true"}
    return {"ok": bool(decide(aid, act, ip, verified=verified))}


# ---------- faces: strict person_id identity isolation, consent enforcement, matching (P0-A) ----------
class KnownFace(tuple):
    """3-tuple (name, emb, watch) with .person_id and .ref attributes so 3-tuple unpacking remains compatible while isolating identity."""
    def __new__(cls, name, emb, watch, person_id=0, ref=""):
        obj = super().__new__(cls, (name, emb, int(watch)))
        obj.person_id = int(person_id or 0)
        obj.ref = str(ref or "")
        return obj


class FaceMatchResult(tuple):
    """3-tuple (name, score, watch) with .person_id and .ref attributes."""
    def __new__(cls, name, score, watch, person_id=0, ref=""):
        obj = super().__new__(cls, (name, float(score), int(watch)))
        obj.person_id = int(person_id or 0)
        obj.ref = str(ref or "")
        return obj


def validate_embedding(emb):
    """Verify face feature vector is a valid 128-D float32 array with non-zero finite norm."""
    if emb is None:
        return None
    arr = np.asarray(emb, dtype=np.float32).reshape(1, -1)
    if arr.shape != (1, 128) or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm < 1e-6:
        return None
    return arr / norm


def refresh_known():
    """Load face embeddings ONLY by joining faces.person_id == persons.id where p.consent == 1 and f.quarantined == 0 (P0-A).
    Never allows consent of a homonymous person to authorize embeddings belonging to another person_id or quarantined legacy row."""
    with R.interprocess_db_lock(DB_PATH):
        R.migrate_db(db, DBL)
        R.migrate_legacy_faces(db)
        db.commit()
        rows = db.execute(
            "SELECT p.id, p.name, COALESCE(p.ref, ''), f.emb, CASE WHEN p.status IN ('watch', 'wanted') THEN 1 ELSE 0 END "
            "FROM faces f "
            "JOIN persons p ON p.id = f.person_id "
            "WHERE f.person_id > 0 AND COALESCE(f.quarantined, 0) = 0 AND COALESCE(p.consent, 0) = 1"
        ).fetchall()
    valid = []
    active_keys = set()
    for pid, n, ref, b, w in rows:
        if not b or len(b) != 128 * 4:
            continue
        emb = validate_embedding(np.frombuffer(b, np.float32))
        if emb is not None:
            valid.append(KnownFace(n, emb, int(w), person_id=pid, ref=ref))
            active_keys.add(f"id:{pid}")
            active_keys.add(n)
    KNOWN[:] = valid
    for k in list(FH):
        if k not in active_keys:
            FH.pop(k, None)
    bus.publish({"type": "people"})


def req_enroll(name_or_id, watch=False, who="operator", ref="", person_id=None):
    """Start face enrollment bound to a specific unambiguous person_id (P0-A item 3)."""
    if ENR.get("req"):
        return False
    p = R.get_person(name=name_or_id, ref=ref, person_id=person_id)
    if not p or not p.get("consent"):
        return False
    ENR["req"] = {
        "person_id": int(p["id"]),
        "name": p["name"],
        "ref": p.get("ref", ""),
        "watch": bool(p.get("status") in ("watch", "wanted") or watch),
        "who": who,
        "samples": [],
        "t0": time.time()
    }
    return True


def enroll_step(emb=None, face_area=None):
    """Called every frame; collects 5 validated 128-D embeddings and binds them strictly to er['person_id'] (P0-A).
    P1: a sample is accepted only if the face box is large enough (face_area >= MIN_ENROLL_FACE_AREA,
    when the area is known) and consistent with the first sample (cosine >= ENROLL_CONSISTENCY_MIN);
    a mixed-up enrollment (another person stepping in) is rejected sample by sample instead of
    polluting the person's embeddings. Re-enrollment replaces the person's old samples (see _save_samples)."""
    er = ENR.get("req")
    if not er:
        return
    if time.time() - er["t0"] > 30:
        ENR["req"] = None; bus.publish({"type": "enroll", "n": -1}); return
    norm_emb = validate_embedding(emb)
    if norm_emb is None:
        return
    if face_area is not None and float(face_area) < MIN_ENROLL_FACE_AREA:
        logger.debug("Enrollment sample rejected: face area %.0f < %d", float(face_area), MIN_ENROLL_FACE_AREA)
        return
    if er["samples"]:
        first = np.frombuffer(er["samples"][0], dtype=np.float32).reshape(1, -1)
        sim = float((norm_emb @ first.T).item())
        if sim < ENROLL_CONSISTENCY_MIN:
            logger.info("Enrollment sample rejected: inconsistent with first sample (cos=%.3f < %.2f)",
                        sim, ENROLL_CONSISTENCY_MIN)
            return
    er["samples"].append(norm_emb.astype(np.float32).tobytes())
    bus.publish({"type": "enroll", "n": len(er["samples"])})
    if len(er["samples"]) >= 5:
        target_pid = int(er.get("person_id") or 0)

        def _save_samples(conn):
            R.migrate_db(conn, DBL)
            if target_pid > 0:
                p = conn.execute(
                    "SELECT id, name, COALESCE(ref,''), COALESCE(status,'normal'), COALESCE(consent,0) "
                    "FROM persons WHERE id=? AND COALESCE(consent,0)=1",
                    (target_pid,)
                ).fetchone()
            else:
                p_all = conn.execute(
                    "SELECT id, name, COALESCE(ref,''), COALESCE(status,'normal'), COALESCE(consent,0) "
                    "FROM persons WHERE name=? AND COALESCE(consent,0)=1",
                    (er["name"],)
                ).fetchall()
                p = p_all[0] if len(p_all) == 1 else None
            if p:
                pid, p_name, p_ref, p_status, _ = p
                w_flag = int(p_status in ("watch", "wanted") or er.get("watch"))
                # P1: re-enrollment REPLACES the person's old samples (stale embeddings from a
                # previous session never accumulate next to the new ones).
                conn.execute("DELETE FROM faces WHERE person_id=?", (pid,))
                for s in er["samples"]:
                    conn.execute(
                        "INSERT INTO faces(name, emb, watch, person_id, quarantined, quarantine_reason) VALUES(?,?,?,?,0,'')",
                        (p_name, s, w_flag, pid)
                    )
                _log_in_tx(
                    conn,
                    "face enrolled (consent confirmed)",
                    f"{pseud(f'{pid}:{p_name}')} id={pid} ref={p_ref} watch={w_flag} by {er['who']}"
                )

        R.run_atomic_tx(db, DBL, _save_samples, db_path=DB_PATH)
        ENR["req"] = None
        refresh_known()


def match_face_embedding(emb, rec=None):
    """Match a 128-D embedding against consented KNOWN embeddings and return FaceMatchResult(name, score, watch, person_id, ref) (P0-A).
    P1: the margin is computed between the best and second-best DISTINCT person (each person has
    several near-identical samples, so a per-sample margin would always be ~0). When the gap is
    below FACE_MARGIN the match is ambiguous and rejected as 'unenrolled'."""
    q = validate_embedding(emb)
    if q is None or not KNOWN:
        return FaceMatchResult("unenrolled", 0.0, 0, person_id=0, ref="")
    per_person = {}
    for item in KNOWN:
        nm, k_emb, w = item[0], item[1], item[2]
        pid = getattr(item, "person_id", 0)
        ref = getattr(item, "ref", "")
        if rec is not None and hasattr(rec, "match"):
            s = float(rec.match(q, k_emb, cv2.FaceRecognizerSF_FR_COSINE))
        else:
            s = float((q @ k_emb.T).item())
        if s >= COS_T and (pid not in per_person or s > per_person[pid][1]):
            per_person[pid] = (nm, s, w, ref)
    if not per_person:
        return FaceMatchResult("unenrolled", 0.0, 0, person_id=0, ref="")
    ranked = sorted(per_person.items(), key=lambda kv: kv[1][1], reverse=True)
    (best_pid, (best_name, best_sc, best_wl, best_ref)) = ranked[0]
    if len(ranked) > 1:
        second_sc = ranked[1][1][1]
        if best_sc - second_sc < FACE_MARGIN:
            logger.info("Face match ambiguous: best=%.3f (pid %s) second=%.3f margin=%.3f < %.2f; rejecting",
                        best_sc, best_pid, second_sc, best_sc - second_sc, FACE_MARGIN)
            return FaceMatchResult("unenrolled", 0.0, 0, person_id=0, ref="")
    return FaceMatchResult(best_name, best_sc, best_wl, person_id=best_pid, ref=best_ref)


def record_face_match(person_id, name, score, cam, ts=None):
    """Remember a successful face match for a short window so a plate confirmed moments later
    on the same camera can be linked to it (P0 face<->plate linking). Bounded and pruned."""
    pid = int(person_id or 0)
    if pid <= 0 or not name or name == "unenrolled":
        return
    now = float(ts) if ts is not None else time.time()
    with _FACE_MATCH_LOCK:
        RECENT_FACE_MATCHES[:] = [e for e in RECENT_FACE_MATCHES if now - e[0] <= 60.0]
        RECENT_FACE_MATCHES.append((now, str(cam or ""), pid, str(name), float(score or 0.0)))
        del RECENT_FACE_MATCHES[:-200]


def _find_recent_face_match(cam, now, window_sec=FACE_LINK_WINDOW_SEC):
    """Most recent face match on the same camera within the linking window (P0)."""
    with _FACE_MATCH_LOCK:
        cands = [e for e in RECENT_FACE_MATCHES
                 if e[1] == str(cam or "") and 0.0 <= now - e[0] <= window_sec]
    if not cands:
        return None
    return max(cands, key=lambda e: (e[0], e[4]))


def _link_recent_face_match(sighting_id, cam, now, session_id):
    """Best-effort: link a confirmed plate sighting to a recent face match on the same camera (P0).
    Never raises and never blocks plate registration."""
    try:
        m = _find_recent_face_match(cam, now)
        if not m:
            return None
        _, _, pid, _, score = m
        return R.link_face_plate(sighting_id, pid, face_score=score, cam=cam, ts=now, session_id=session_id)
    except Exception:
        return None


def face_step(name, sc, watch, frame, cam, frame_idx=0, unmatched_faces=None, person_id=None, ref=None):
    """Watchlist check keyed by internal person_id so two homonymous persons never share streak/cooldown state (P0-A item 6).
    A person with status 'wanted' behaves like 'watch' here (faces.watch is 1 for both statuses).
    WANTED/P0 fix: every enrolled match is recorded for plate linking BEFORE the watch
    early-return, so a normal person can be linked to a plate even though no FACE MATCH
    alert is raised for them."""
    if isinstance(name, FaceMatchResult):
        if person_id is None:
            person_id = name.person_id
        if ref is None:
            ref = name.ref
        name = name[0]
    pid_val = int(person_id or 0)
    if pid_val <= 0:
        for item in KNOWN:
            if item[0] == name and getattr(item, "person_id", 0) > 0:
                pid_val = int(item.person_id)
                if not ref:
                    ref = getattr(item, "ref", "")
                break
    now = time.time()
    # WANTED/P0: remember every enrolled match (any status, score >= match threshold) so a
    # plate confirmed moments later on this camera can be linked to this person.
    if pid_val > 0 and name and name != "unenrolled" and sc >= COS_T:
        record_face_match(pid_val, name, sc, cam, now)
    if name == "unenrolled" or not watch or sc < FACE_ALERT[0]:
        return False
    identity_key = f"id:{pid_val}" if pid_val > 0 else str(name)
    prev_cnt, prev_ts, prev_f = FH.get(identity_key, (0, 0.0, -999))
    is_consec = (now - prev_ts <= 4.0) and (frame_idx <= 0 or (frame_idx - prev_f) <= 12)
    cnt = prev_cnt + 1 if is_consec else 1
    FH[identity_key] = (cnt, now, frame_idx)
    if cnt >= 3 and now - FA.get(identity_key, 0.0) > ALERT_COOLDOWN_SEC:
        FA[identity_key] = now
        FH[identity_key] = (0, now, frame_idx)
        disp_subj = f"{name} [{ref}] (تشابه {sc:.2f})" if ref else f"{name} (تشابه {sc:.2f})"
        alert_ref = pseud(f"{pid_val}:{name}") if pid_val > 0 else pseud(name)
        raise_alert(
            FACE_MATCH_MSG,
            disp_subj,
            cam,
            frame,
            ref=alert_ref,
            extra="\nهذا احتمال تطابق خوارزمي وليس إثباتاً قاطعاً، ويتطلب تحققاً بشرياً قبل أي إجراء.",
            unmatched_faces=unmatched_faces
        )
        return True
    return False


# ---------- vehicles / trucks / plates / trajectories ----------
def verify_onnx_file(path, expected_sha256=None, min_bytes=50_000):
    """Verify that an ONNX model file exists, is not a symlink, meets minimum size, has valid binary header, and matches SHA-256."""
    if not path or not os.path.isfile(path) or os.path.islink(path):
        return False, "file_missing_or_symlink"
    sz = os.path.getsize(path)
    if sz < min_bytes:
        return False, f"file_too_small:{sz}<{min_bytes}"
    h = hashlib.sha256()
    with open(path, "rb") as f:
        head = f.read(64)
        if not head or head.startswith((b"<!DOCTYPE", b"<html", b'{"error"')):
            return False, "invalid_onnx_header_html_or_json"
        h.update(head)
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if expected_sha256 and digest.lower() != expected_sha256.lower():
        return False, f"sha256_mismatch:{digest[:16]}!={expected_sha256[:16]}"
    return True, f"verified_onnx(size={sz}, sha256={digest[:12]}...)"


def verify_yolo_pt_file(path, expected_sha256=None, min_bytes=6_000_000):
    """Verify that a YOLOv8 PyTorch .pt checkpoint is a valid, uncorrupted PyTorch ZIP archive with data.pkl & tensor storage,
    and matches expected SHA-256 (or sidecar .sha256 if present) (Stage 4b)."""
    if not path or not os.path.isfile(path) or os.path.islink(path):
        return False, "file_missing_or_symlink"
    sz = os.path.getsize(path)
    if sz < min_bytes:
        return False, f"file_too_small:{sz}<{min_bytes}"
    sidecar = f"{path}.sha256"
    if not expected_sha256 and os.path.isfile(sidecar):
        try:
            expected_sha256 = open(sidecar, "r", encoding="utf-8").read().strip().split()[0]
        except Exception as _e:
            logger.debug("verify_yolo_pt_file: suppressed Exception: %s", _e)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if expected_sha256 and digest.lower() != expected_sha256.lower():
        return False, f"sha256_mismatch:{digest[:16]}!={expected_sha256[:16]}"
    if not zipfile.is_zipfile(path):
        return False, "not_a_valid_pytorch_zip_checkpoint"
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            has_pkl = any(n.endswith("data.pkl") for n in names)
            has_data = any("/data/" in n or n.endswith("version") for n in names)
            if not (has_pkl and has_data):
                return False, "missing_pytorch_archive_entries(data.pkl/data)"
            bad_member = zf.testzip()
            if bad_member is not None:
                return False, f"corrupt_zip_entry:{bad_member}"
    except Exception as e:
        return False, f"zip_error:{e}"
    return True, f"verified_pytorch_checkpoint(size={sz}, sha256={digest[:12]}...)"


def verify_easyocr_dir(easyocr_dir="models/easyocr"):
    """Verify that EasyOCR model directory contains intact detector and recognizer .pth weights and no partial .part files (Stage 4d)."""
    if not easyocr_dir or not os.path.isdir(easyocr_dir) or os.path.islink(easyocr_dir):
        return False, "directory_missing"
    entries = os.listdir(easyocr_dir)
    partials = [fn for fn in entries if fn.endswith((".part", ".tmp", ".download"))]
    if partials:
        return False, f"incomplete_partial_files:{partials}"
    pth_files = [fn for fn in entries if fn.endswith(".pth")]
    if len(pth_files) < 2:
        return False, f"no_pth_files(found={len(pth_files)}, required>=2_detector_and_recognizer)"
    valid_pths = []
    for fn in pth_files:
        fp = os.path.join(easyocr_dir, fn)
        if not os.path.isfile(fp) or os.path.islink(fp):
            return False, f"invalid_pth_entry:{fn}"
        sz = os.path.getsize(fp)
        if sz < 500_000:
            return False, f"pth_too_small:{fn}({sz}B)"
        with open(fp, "rb") as f:
            magic = f.read(8)
        if not (magic.startswith(b"PK\x03\x04") or magic.startswith(b"\x80")):
            return False, f"corrupt_pth_header:{fn}"
        valid_pths.append(fn)
    return True, f"verified_{len(valid_pths)}_pth_weights({','.join(sorted(valid_pths))})"


def safe_download_model(filename, url, target_dir="models", min_bytes=50_000, expected_sha256=None, timeout=30.0, retries=3, validator_fn=None):
    """Download a model file safely to a temporary .part file with socket timeout, bounded retries, disk-space check,
    size/Content-Length check, SHA-256 verification, and structural validation before atomically replacing target (Stage 4c).
    Guarantees an existing valid model file is NEVER deleted or overwritten if a download fails."""
    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, filename)

    def _validate_candidate(p):
        if not os.path.isfile(p) or os.path.islink(p):
            return False, "missing_or_symlink"
        sz = os.path.getsize(p)
        if sz < min_bytes:
            return False, f"size_too_small:{sz}<{min_bytes}"
        if expected_sha256:
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            dig = h.hexdigest()
            if dig.lower() != expected_sha256.lower():
                return False, f"sha256_mismatch:expected={expected_sha256[:16]}!=got={dig[:16]}"
        if validator_fn is not None:
            res = validator_fn(p)
            if isinstance(res, tuple):
                return bool(res[0]), str(res[1])
            return bool(res), ("ok" if res else "validator_rejected")
        return True, f"verified(size={sz})"

    if os.path.isfile(target):
        ok_ex, reason_ex = _validate_candidate(target)
        if ok_ex:
            return True, f"already_verified:{reason_ex}", target

    if target_dir == "models":
        bundled = resolve_resource_path(os.path.join("models", filename))
        if bundled != target and os.path.isfile(bundled):
            ok_b, reason_b = _validate_candidate(bundled)
            if ok_b:
                return True, f"already_verified_bundled:{reason_b}", bundled

    if not _is_dir_writable(target_dir):
        raise PermissionError(f"Model directory '{target_dir}' is not writable")
    try:
        free_b = shutil.disk_usage(target_dir).free
        if free_b < max(min_bytes * 2, 10_000_000):
            raise OSError(f"Insufficient disk space in '{target_dir}' ({free_b} bytes free)")
    except OSError as e:
        if "Insufficient disk space" in str(e):
            raise

    tmp_path = f"{target}.part.{os.getpid()}.{uuid.uuid4().hex[:6]}"
    last_err = None
    for attempt in range(1, max(1, int(retries)) + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "MERSAD-AI-ModelFetcher/3.5"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                cl_hdr = resp.headers.get("Content-Length")
                exp_len = int(cl_hdr) if (cl_hdr and cl_hdr.isdigit()) else None
                written = 0
                with open(tmp_path, "wb") as tf:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        tf.write(chunk)
                        written += len(chunk)
                    tf.flush()
                    os.fsync(tf.fileno())
                if exp_len is not None and written != exp_len:
                    raise RuntimeError(f"Truncated download for {filename}: got {written} of {exp_len} bytes")

            ok_dl, reason_dl = _validate_candidate(tmp_path)
            if not ok_dl:
                raise RuntimeError(f"Verification failed for downloaded {filename}: {reason_dl}")

            os.replace(tmp_path, target)
            return True, f"downloaded_and_verified:{reason_dl}", target
        except Exception as e:
            last_err = e
            if os.path.exists(tmp_path):
                try: os.remove(tmp_path)
                except OSError as _e:
                    logger.debug("safe_download_model: suppressed OSError: %s", _e)
            if attempt < retries:
                time.sleep(min(2.0, 0.25 * attempt))
            else:
                break
    raise RuntimeError(f"Failed to download and verify '{filename}' from {url} after {retries} attempts: {last_err}") from last_err


def fetch_models(verify_hash=True, timeout=30.0, retries=3):
    """Ensure OpenCV Zoo ONNX models exist and pass SHA-256 & ONNX verification (Stage 4)."""
    os.makedirs("models", exist_ok=True)
    for f, u in MODELS.items():
        exp_sha = MODEL_SHA256.get(f) if verify_hash else None
        min_b = MODEL_MIN_BYTES.get(f, 10_000)
        safe_download_model(
            filename=f,
            url=u,
            target_dir="models",
            min_bytes=min_b,
            expected_sha256=exp_sha,
            timeout=timeout,
            retries=retries,
            validator_fn=lambda p, es=exp_sha, mb=min_b: verify_onnx_file(p, expected_sha256=es, min_bytes=mb),
        )


def _get_vehicle_class_ids(model):
    """Determine numeric class IDs for vehicle categories to pass to YOLO classes= filter (P2-8)."""
    names = getattr(model, "names", None)
    if isinstance(names, dict):
        ids = [int(k) for k, v in names.items() if str(v).strip().lower() in VCLS_NAMES]
        if ids:
            return sorted(ids)
    elif isinstance(names, (list, tuple)):
        ids = [i for i, v in enumerate(names) if str(v).strip().lower() in VCLS_NAMES]
        if ids:
            return sorted(ids)
    return list(VCLS.keys())


def _resolve_vclass(cls_id, model):
    """Resolve vehicle class name safely across standard COCO or custom YOLO weights."""
    names = getattr(model, "names", None)
    if isinstance(names, (dict, list)):
        try:
            raw_name = str(names[int(cls_id)]).strip().lower()
            if raw_name in VCLS_NAMES:
                return VCLS_NAMES[raw_name]
        except (IndexError, KeyError, ValueError, TypeError) as _e:
            logger.debug("_resolve_vclass: suppressed (IndexError, KeyError, ValueError, TypeError): %s", _e)
    return VCLS.get(int(cls_id))


def detect_vehicles(img, model, imgsz=None):
    """YOLOv8n: car / motorcycle / bus / truck -> [(x, y, w, h, class)].
    P1: imgsz defaults to YOLO_IMGSZ (640, was 480) for better small/far plate resolution;
    pass imgsz= to override, or --imgsz on the command line."""
    if not model or img is None or getattr(img, "size", 0) == 0:
        return []
    H, W = img.shape[:2]
    target_classes = _get_vehicle_class_ids(model)
    res_list = model(img, imgsz=int(imgsz or YOLO_IMGSZ), conf=0.35, classes=target_classes, verbose=False)
    if not res_list:
        return []
    r = res_list[0]
    out = []
    for b, c in zip(r.boxes.xyxy.tolist(), r.boxes.cls.tolist()):
        vcls = _resolve_vclass(c, model)
        if not vcls:
            continue
        x1, y1 = max(0, int(b[0])), max(0, int(b[1]))
        x2, y2 = min(W, int(b[2])), min(H, int(b[3]))
        if x2 > x1 and y2 > y1:
            out.append((x1, y1, x2 - x1, y2 - y1, vcls))
    return out


def _order_points(pts):
    """Order 4 corner points as [top-left, top-right, bottom-right, bottom-left]."""
    pts = np.array(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).reshape(-1)
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def warp_plate_crop(img, pts):
    """Perspective-correct a plate crop from its 4 corner points (P1). Returns the warped crop
    or None when the points are degenerate. The warped image is wider than tall, like a plate."""
    if img is None or getattr(img, "size", 0) == 0:
        return None
    try:
        ordered = _order_points(pts)
        (tl, tr, br, bl) = ordered
        w = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
        h = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
        if w < 16 or h < 8:
            return None
        # P4: keep a margin of the same fraction as _pad_crop around the plate, so the text is not
        # cut at the border (the margin pixels map to the image just outside the plate corners).
        m = int(round(h * PLATE_CROP_PAD_FRAC))
        dst = np.array([[m, m], [m + w - 1, m], [m + w - 1, m + h - 1], [m, m + h - 1]], dtype=np.float32)
        M = cv2.getPerspectiveTransform(ordered, dst)
        return cv2.warpPerspective(img, M, (w + 2 * m, h + 2 * m))
    except Exception:
        return None


def _pad_crop(frame, x, y, w, h, frac=PLATE_CROP_PAD_FRAC):
    """Crop (x, y, w, h) from frame with a fractional padding, clamped to the frame (P1).
    Padding gives OCR context around tight boxes. Returns None when the box is empty."""
    if frame is None or getattr(frame, "size", 0) == 0 or w <= 0 or h <= 0:
        return None
    H, W = frame.shape[:2]
    px, py = int(round(w * frac)), int(round(h * frac))
    x1, y1 = max(0, x - px), max(0, y - py)
    x2, y2 = min(W, x + w + px), min(H, y + h + py)
    if x2 <= x1 or y2 <= y1:
        return None
    return frame[y1:y2, x1:x2]


def find_plate_quads(img, yolo=None):
    """Return [(x, y, w, h, pts)] where pts is the ordered 4-corner polygon or None.
    YOLO plate-model boxes carry no corners (pts=None); the classic OpenCV search returns the
    approxPolyDP corners used for perspective correction (P1)."""
    if img is None or getattr(img, "size", 0) == 0:
        return []
    H, W = img.shape[:2]
    if yolo:
        out = []
        for b in yolo(img, verbose=False)[0].boxes.xyxy.tolist():
            x1, y1 = max(0, int(b[0])), max(0, int(b[1]))
            x2, y2 = min(W, int(b[2])), min(H, int(b[3]))
            if x2 > x1 and y2 > y1:
                out.append((x1, y1, x2 - x1, y2 - y1, None))
        return out
    g = cv2.bilateralFilter(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 9, 60, 60)
    cs, _ = cv2.findContours(cv2.Canny(g, 60, 180), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in sorted(cs, key=cv2.contourArea, reverse=True)[:15]:
        x, y, w, h = cv2.boundingRect(c)
        if w > 80 and h > 0 and 2 <= w / h <= 6:
            approx = cv2.approxPolyDP(c, 0.03 * cv2.arcLength(c, True), True)
            if len(approx) == 4:
                out.append((x, y, w, h, approx.reshape(4, 2)))
    return out[:3]


def _plate_candidate_score(cnt, w, h):
    """Plate-likeness score in [0,1]: rectangularity (how fully the contour fills its box)
    plus closeness of the aspect ratio to a typical plate (~3.2:1). P2-B."""
    if w <= 0 or h <= 0:
        return 0.0
    rectangularity = cv2.contourArea(cnt) / float(w * h)
    aspect = w / float(h)
    aspect_score = 1.0 - min(abs(aspect - 3.2) / 3.2, 1.0)
    return 0.6 * rectangularity + 0.4 * aspect_score


def _quad_iou(a, b):
    ax, ay, aw, ah = a[:4]; bx, by, bw, bh = b[:4]
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    union = aw * ah + bw * bh - inter
    return inter / float(union) if union > 0 and inter > 0 else 0.0


PLATE_MIN_W_FRAC = 0.03      # P3: smallest plate width searched, as a share of the camera frame width
PLATE_MIN_W_LO, PLATE_MIN_W_HI = 16, 70   # px: floor never below 16; 70 was the old fixed floor (now the ceiling)


def _plate_min_width(frame_w):
    """P3: scale-aware minimum plate width in px. The old fixed 70 px floor rejected far plates
    on ordinary CCTV frames (a plate ~40-60 px wide on 1080p) before OCR ever ran."""
    return int(min(PLATE_MIN_W_HI, max(PLATE_MIN_W_LO, round(PLATE_MIN_W_FRAC * float(frame_w or 0)))))


def find_plate_quads_v2(img, yolo=None, frame_w=None):
    """Robust geometric plate candidate search (P2-B). Same contract as find_plate_quads:
    [(x, y, w, h, pts)], pts = ordered 4-corner polygon or None (YOLO boxes).

    The classic single Canny pass missed plates whose borders are faint (low contrast,
    shadow/glare bands, motion blur). v2 keeps the original pass and adds:
    - a CLAHE-enhanced low-threshold Canny pass for faint borders;
    - a morphological close pass that bridges broken rectangle edges;
    - plate-likeness scoring (rectangularity + aspect-ratio closeness) instead of pure area ranking;
    - minAreaRect fallback when approxPolyDP does not yield exactly 4 corners;
    - grid + IoU deduplication across passes, keeping the 3 best-scoring distinct candidates.
    P3: the minimum plate width scales with frame_w (the full camera frame width when given,
    else the width of img); aspect and score rules are unchanged."""
    if img is None or getattr(img, "size", 0) == 0:
        return []
    H, W = img.shape[:2]
    if yolo:
        out = []
        for b in yolo(img, verbose=False)[0].boxes.xyxy.tolist():
            x1, y1 = max(0, int(b[0])), max(0, int(b[1]))
            x2, y2 = min(W, int(b[2])), min(H, int(b[3]))
            if x2 > x1 and y2 > y1:
                out.append((x1, y1, x2 - x1, y2 - y1, None))
        return out
    min_w = _plate_min_width(frame_w or W)
    min_h = max(6, int(round(min_w / 7.0)))
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g1 = cv2.bilateralFilter(gray, 9, 60, 60)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)
    g2 = cv2.bilateralFilter(clahe, 7, 50, 50)
    e2 = cv2.Canny(g2, 30, 90)
    passes = [
        cv2.Canny(g1, 60, 180),
        e2,
        cv2.morphologyEx(e2, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (17, 5))),
    ]
    cand = {}
    for edges in passes:
        cs, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cs, key=cv2.contourArea, reverse=True)[:40]:
            x, y, w, h = cv2.boundingRect(c)
            if w < min_w or h < min_h or not (1.8 <= w / float(h) <= 7.0):
                continue
            score = _plate_candidate_score(c, w, h)
            if score < 0.25:
                continue
            approx = cv2.approxPolyDP(c, 0.03 * cv2.arcLength(c, True), True)
            if len(approx) == 4:
                pts = approx.reshape(4, 2)
            else:
                (rcx, rcy), (rw, rh), _ang = cv2.minAreaRect(c)
                lo, hi = min(rw, rh), max(rw, rh)
                if lo <= 0 or not (1.8 <= hi / lo <= 7.0):
                    continue
                if cv2.contourArea(c) < 0.65 * rw * rh:
                    continue
                pts = cv2.boxPoints(((rcx, rcy), (rw, rh), _ang))
                x, y, w, h = cv2.boundingRect(pts.astype(np.int32))
                if w < min_w or h < min_h:
                    continue
            key = (int(x) // 20, int(y) // 20)
            if key not in cand or cand[key][0] < score:
                cand[key] = (score, (x, y, w, h, pts))
    out = []
    for score, q in sorted(cand.values(), key=lambda t: -t[0]):
        if all(_quad_iou(q, k) < 0.5 for k in out):
            out.append(q)
        if len(out) >= 3:
            break
    return out


# P2-B: the live pipeline uses the robust v2 search; the classic single-pass search stays
# available as find_plate_quads_classic for comparison and rollback.
find_plate_quads_classic = find_plate_quads
find_plate_quads = find_plate_quads_v2


def find_plates(img, yolo=None):
    """Backwards-compatible wrapper: bounding rects only. Use find_plate_quads() when the
    corner points are needed for perspective correction (P1)."""
    return [(x, y, w, h) for (x, y, w, h, _pts) in find_plate_quads(img, yolo)]


def _find_plate_hits(frame, vboxes, yolo=None, trucks_only=False):
    """P3: plate candidates for one camera frame, in full-frame coordinates: [(x, y, w, h, pts, vclass)].
    Each vehicle box is searched from 35% down (plates sit low on a vehicle). If vehicles were seen
    but no candidate came out of any of them, the whole frame is searched once, so a plate that sits
    outside the vehicle box is still found. Without any vehicle the whole frame is searched, as before.
    trucks_only mode never falls back, so cars stay ignored there."""
    H, W = frame.shape[:2]
    hits = []
    for (vx, vy, vw, vh, vc) in (vboxes or [(0, 0, W, H, "unknown")]):
        if trucks_only and vc != "truck":
            continue
        oy = vy + int(vh * .35) if vc != "unknown" else 0
        sub = frame[oy:vy + vh, vx:vx + vw]
        if sub.size == 0:
            continue
        for (x, y, bw, bh, pts) in find_plate_quads(sub, yolo, frame_w=W):
            pts_full = None if pts is None else pts + np.array([vx, oy], dtype=pts.dtype)
            hits.append((x + vx, y + oy, bw, bh, pts_full, vc))
    if not hits and vboxes and not trucks_only:
        for (x, y, bw, bh, pts) in find_plate_quads(frame, yolo, frame_w=W):
            hits.append((x, y, bw, bh, pts, "unknown"))
    return hits


def preprocess_plate(crop):
    """Enhance plate crop contrast (CLAHE) and upscale small crops before OCR."""
    if crop is None or getattr(crop, "size", 0) == 0:
        return None
    h, w = crop.shape[:2]
    if h < 8 or w < 16:
        return None
    img = crop
    if h < 48:
        scale = 48.0 / h
        img = cv2.resize(img, (max(16, int(w * scale)), 48), interpolation=cv2.INTER_CUBIC)
    if img.ndim == 3:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        eq = clahe.apply(gray)
        return cv2.cvtColor(eq, cv2.COLOR_GRAY2BGR)
    return img


def preprocess_plate_alt(crop):
    """Second-pass preprocessing (P1): grayscale + adaptive threshold. It fails differently from
    CLAHE (better on strong shadows/glare, worse on low contrast), so it rescues reads the first
    pass misses at low confidence."""
    if crop is None or getattr(crop, "size", 0) == 0:
        return None
    h, w = crop.shape[:2]
    if h < 8 or w < 16:
        return None
    img = crop
    if h < 48:
        scale = 48.0 / h
        img = cv2.resize(img, (max(16, int(w * scale)), 48), interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    th = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10)
    return cv2.cvtColor(th, cv2.COLOR_GRAY2BGR)


_OCR_ERROR_WARNED = False


def _keep_plate_tokens(text):
    """Drop OCR tokens that are mostly symbols. On a real plate the reader turned the Latin name
    'ADEN' into symbols such as '|٥[||' and joined them to '12345'; the stray digit glyph and the
    '|' (later read as '1') then became extra plate digits ('151112345'). A token is kept only when
    at least 60% of its characters are letters or digits."""
    kept = []
    for tok in str(text or "").split():
        if sum(1 for ch in tok if ch.isalnum()) >= 0.6 * len(tok):
            kept.append(tok)
    return " ".join(kept)


def _read_plate_once(reader, proc, min_conf):
    """One OCR pass over a preprocessed crop. Returns (norm_plate, mean_conf) or (None, 0.0).
    Rejects reads whose format fails Yemeni validation (P1) so clearly partial reads never
    reach the 3-read vote."""
    if proc is None or reader is None:
        return None, 0.0
    try:
        res = reader.readtext(proc)
    except Exception as e:
        # Warn once so a broken OCR install is visible in the log instead of silently producing no plates.
        global _OCR_ERROR_WARNED
        if not _OCR_ERROR_WARNED:
            _OCR_ERROR_WARNED = True
            logger.warning("Plate OCR failed; plates will not be read until this is fixed: %s", e)
        return None, 0.0
    if not res:
        return None, 0.0
    raw_txt = _keep_plate_tokens(" ".join(str(r[1]) for r in res if len(r) >= 3 and float(r[2]) >= min_conf * 0.7))
    norm = R.norm_plate(raw_txt)
    digits_only, _ = R.split_plate(norm)
    conf = float(np.mean([float(r[2]) for r in res if len(r) >= 3])) if res else 0.0
    if 3 <= len(digits_only) <= 8 and conf >= min_conf:
        ok, reason = R.validate_plate_format(norm)
        if not ok:
            logger.debug("OCR read rejected by Yemeni format check: %r (%s)", norm, reason)
            return None, 0.0
        return norm, conf
    return None, 0.0


def read_plate(reader, crop, min_conf=MIN_OCR_CONF):
    """Read Arabic/English plate text, normalize without merging distinct lettered plates, and validate confidence.
    P1: a second OCR pass with adaptiveThreshold preprocessing runs when the first pass is weak
    (no read, or confidence below OCR_SECOND_PASS_CONF); the better read wins."""
    best = _read_plate_once(reader, preprocess_plate(crop), min_conf)
    if best[0] is not None and best[1] >= OCR_SECOND_PASS_CONF:
        return best
    alt = _read_plate_once(reader, preprocess_plate_alt(crop), min_conf)
    if alt[0] is None:
        return best
    if best[0] is None or alt[1] > best[1]:
        return alt
    return best


def infer_direction(pts):
    """Estimate smoothed frame-relative movement trajectory from bounding box sequence [(cx, cy, area), ...]."""
    if not pts or len(pts) < 2:
        return "عبور نسبي في الإطار"
    mid = max(1, len(pts) // 2)
    first_half = pts[:mid]
    second_half = pts[mid:]
    x0 = float(np.median([p[0] for p in first_half]))
    y0 = float(np.median([p[1] for p in first_half]))
    a0 = float(np.median([p[2] for p in first_half]))
    x1 = float(np.median([p[0] for p in second_half]))
    y1 = float(np.median([p[1] for p in second_half]))
    a1 = float(np.median([p[2] for p in second_half]))
    dx, dy = x1 - x0, y1 - y0
    if (a0 > 0 and (a1 - a0) / a0 > 0.12) or dy > 18:
        return "اقتراب نسبي في الإطار"
    if (a0 > 0 and (a0 - a1) / a0 > 0.12) or dy < -18:
        return "ابتعاد نسبي في الإطار"
    if dx > 20:
        return "يسار ➔ يمين (نسبة للإطار)"
    if dx < -20:
        return "يمين ➔ يسار (نسبة للإطار)"
    return "ثابت/عبور نسبي في الإطار"


class ConfirmedRead(tuple):
    """2-tuple (conf, direction) with .plate and .letters_confirmed attributes."""
    def __new__(cls, conf, direction, plate="", letters_confirmed=True):
        obj = super().__new__(cls, (conf, direction))
        obj.conf = conf
        obj.direction = direction
        obj.plate = plate
        obj.letters_confirmed = letters_confirmed
        return obj


def _bbox_compatible(b1, b2, max_dist=180.0):
    """Check if two bounding boxes (x, y, w, h) belong to the same local vehicle track in the camera frame (P0-A)."""
    if b1 is None or b2 is None:
        return True
    cx1, cy1 = b1[0] + b1[2] / 2.0, b1[1] + b1[3] / 2.0
    cx2, cy2 = b2[0] + b2[2] / 2.0, b2[1] + b2[3] / 2.0
    dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
    return dist <= max_dist


def _letters_compatible(l1, l2):
    """Return True if two normalized letter strings are compatible within the same vehicle track (e.g. 'عدن' and 'ع' or '').
    Returns False if both have known letters that contradict each other (e.g. 'اب' vs 'جد', or 'صنعاء' vs 'عدن')."""
    if not l1 or not l2:
        return True
    return R._letter_similarity(l1, l2) >= 0.5


def confirm_plate_read(plate, conf, bbox, now, votes, tracks, last_seen,
                       confirm_reads=CONFIRM_READS, window_sec=VOTE_WINDOW_SEC, cooldown_sec=ALERT_COOLDOWN_SEC):
    """Track-aware, letter-compatible sliding-window multi-frame plate confirmation (P0-A):
    - Groups reads ONLY when they belong to the same vehicle track (compatible bounding box + compatible letters + same core digits).
    - Keeps 'أب-4444' and 'جد-4444' in completely separate vote buckets even if seen in the same window.
    - Groups noisy OCR reads of the same vehicle (['عدن 12345', 'ع 12345', 'عدن 12345']) and selects the consensus form."""
    if not plate or conf < MIN_OCR_CONF:
        return None
    digits_key, cur_letters = R.split_plate(plate)
    if not digits_key:
        return None
    norm_form = R.norm_plate(plate)

    # Prune expired reads across all track buckets
    for k in list(votes.keys()):
        cleaned_v = []
        for item in votes[k]:
            t, c = item[0], item[1]
            f_str = item[2] if len(item) > 2 else k
            b_prev = item[3] if len(item) > 3 else None
            if now - t <= window_sec:
                cleaned_v.append((t, c, f_str, b_prev))
        if cleaned_v:
            votes[k] = cleaned_v
        else:
            votes.pop(k, None)
            tracks.pop(k, None)

    # Find a compatible active bucket for this read (same digits + compatible letters + spatially close bbox)
    matched_bucket = None
    for b_key, items in votes.items():
        b_digits, _ = R.split_plate(b_key)
        if b_digits != digits_key or not items:
            continue
        last_bbox = items[-1][3]
        if not _bbox_compatible(last_bbox, bbox):
            continue
        existing_letters = [R.split_plate(it[2])[1] for it in items if R.split_plate(it[2])[1]]
        if all(_letters_compatible(cur_letters, ex_l) for ex_l in existing_letters):
            matched_bucket = b_key
            break

    if matched_bucket is None:
        base_bucket = norm_form if cur_letters else digits_key
        matched_bucket = base_bucket
        idx = 2
        while matched_bucket in votes:
            matched_bucket = f"{base_bucket}#{idx}"
            idx += 1

    votes.setdefault(matched_bucket, []).append((now, float(conf), norm_form, bbox))
    if bbox is not None:
        x, y, bw, bh = bbox
        tracks.setdefault(matched_bucket, []).append((x + bw / 2.0, y + bh / 2.0, float(bw * bh)))

    if len(votes[matched_bucket]) >= confirm_reads:
        grp = votes[matched_bucket]
        counts = collections.Counter(f_str for _, _, f_str, _ in grp)
        best_form = max(counts.keys(), key=lambda s: (counts[s], len(s)))
        if now - last_seen.get(best_form, 0.0) <= cooldown_sec:
            return None
        votes.pop(matched_bucket, None)
        pts = tracks.pop(matched_bucket, [])
        cm = float(np.mean([c for _, c, _, _ in grp]))
        win_digits, win_letters = R.split_plate(best_form)
        letters_confirmed = bool(win_letters) and counts[best_form] >= 2
        if cm >= MIN_OCR_CONF:
            last_seen[best_form] = now
            return ConfirmedRead(cm, infer_direction(pts), plate=best_form, letters_confirmed=letters_confirmed)
    return None


def in_hours(hr, cur):
    s, e = cur
    return (hr >= s or hr < e) if s > e else (s <= hr < e)


def wanted_person_detail(plate):
    """Arabic detail line for a wanted-person plate hit (for the alert detail/extra).
    Returns "" when there is no recorded hit for this plate."""
    hit = WANTED_HIT.get(plate or "")
    if not hit:
        return ""
    ref = f" [{hit.get('ref')}]" if hit.get("ref") else ""
    return f"شخص مطلوب: {hit.get('name', '')}{ref} — اللوحة {plate}"


def register(d, conf, cam, vc="unknown", curfew=None, direction="عبور نسبي في الإطار", raw_text="", session_id=None, letters_confirmed=True):
    """Store sighting, look the plate up in the registry, track path & learn habits.
    - Filters previous sightings strictly by COALESCE(src,'live')='live' so demo data never pollutes 'NEW PLATE' or 'UNUSUAL HOUR' (P2-L).
    - Downgrades contradictory/ambiguous/approximate registry matches to 'POSSIBLE MATCH (visual check)' (P0-B)."""
    now = time.time(); hr = time.localtime(now).tm_hour
    d = R.norm_plate(d) or str(d)
    digits_key, letters_key = R.split_plate(d)
    sess = SESSION_ID if session_id is None else str(session_id)
    v = R.lookup_vehicle(d)
    if v and v.get("conf_factor", 1.0) < 1.0:
        conf = round(float(conf) * float(v["conf_factor"]), 3)

    # Identity is confirmed for cross-camera route tracking if letters are not contradictory/ambiguous
    id_confirmed = bool(letters_confirmed) and not (v and v.get("visual_check_only"))

    def _insert_sighting(conn):
        R.migrate_db(conn, DBL)
        # P2-L: Strictly filter COALESCE(src,'live')='live' and exact canonical plate
        rows = conn.execute(
            "SELECT ts FROM sightings WHERE plate=? AND COALESCE(src,'live')='live'",
            (d,)
        ).fetchall()
        cur = conn.execute(
            "INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, raw_text, session_id) VALUES(?,?,?,?,?,'live',?,?,?)",
            (now, cam, d, conf, vc, direction, raw_text or d, sess)
        )
        # WANTED: resolve persistent person<->plate links inside this SAME transaction,
        # not via a second run_atomic_tx: register() runs on the live loop while the
        # ops-notify callback thread updates the same connection, and a second
        # concurrent transaction on it segfaults (the pre-existing P0-E race).
        try:
            wcur = conn.execute(
                "SELECT l.id, l.person_id, p.name, COALESCE(p.ref,''), p.status FROM person_plate_links l "
                "JOIN persons p ON p.id = l.person_id "
                "WHERE (l.plate=? OR l.plate_digits=?) AND p.status='wanted' "
                "ORDER BY l.created_ts ASC, l.id ASC",
                (d, digits_key)
            )
            wanted_rows = [{"link_id": int(r[0]), "person_id": int(r[1]), "name": r[2] or "",
                            "ref": r[3] or "", "status": r[4] or ""} for r in wcur.fetchall()]
        except sqlite3.OperationalError:
            wanted_rows = []
        return rows, (cur.lastrowid or 0), wanted_rows

    rows, cur_id, wanted = R.run_atomic_tx(db, DBL, _insert_sighting, db_path=DB_PATH)
    # P1: remember the latest sighting so a raise_alert() moments later can link the alert to it.
    if cur_id:
        LAST_SIGHTING[0] = int(cur_id)
        LAST_SIGHTING[1] = now

    route_str, conflict_rec = (
        INS.check_route(d, cam, now, conf=conf, cur_id=cur_id, session_id=sess, identity_confirmed=id_confirmed)
        if INS and hasattr(INS, "check_route") else (None, None)
    )
    eff_dir = f"{route_str} ({direction})" if route_str and route_str not in direction else direction
    if eff_dir != direction:
        R.run_atomic_tx(db, DBL, lambda c: c.execute("UPDATE sightings SET direction=? WHERE rowid=?", (eff_dir, cur_id)), db_path=DB_PATH)
    log("sighting", f"id={cur_id} {d} {cam} {vc} dir={eff_dir} conf={conf:.2f}")

    # P0: link this confirmed plate to a face matched moments ago on the same camera (best-effort).
    _link_recent_face_match(cur_id, cam, now, sess)

    why_str = INS.score_live(d, cam, vc, now, conf=conf, cur_id=cur_id, check_conflict=False, session_id=sess, identity_confirmed=id_confirmed) if INS else None
    if conflict_rec:
        why_str = conflict_rec["why"]
    if why_str:
        WHY[d] = why_str

    # P0-B: If registry match has contradictory letters, ambiguity, or edit-distance-1 approximation -> visual check only!
    if v and v["status"] != "normal" and v.get("visual_check_only"):
        WHY[d] = v.get("match_note", "تطابق محتمل — تحقق بصري")
        return "POSSIBLE MATCH (visual check)", v

    if v and v["status"] in ("wanted", "stolen"):
        return "VEHICLE: " + v["status"].upper(), v
    # WANTED: persistent person<->plate link to a wanted person. The plate itself need
    # not be registered as a vehicle at all — the link is the association. Cooldown
    # (ALERT_COOLDOWN_SEC per person+plate) keeps one passing vehicle from spamming
    # alerts; raise_alert() also dedups pending alerts by (msg, ref=plate).
    # (The lookup itself ran inside the sighting transaction above, not here.)
    if wanted:
        person = wanted[0]
        key = (int(person["person_id"]), d)
        last = _WANTED_PLATE_ALERT_TS.get(key, 0.0)
        if now - last < ALERT_COOLDOWN_SEC:
            return None, v
        _WANTED_PLATE_ALERT_TS[key] = now
        if len(_WANTED_PLATE_ALERT_TS) > 200:  # prune stale cooldown entries, keep bounded
            for k in [k for k, t in _WANTED_PLATE_ALERT_TS.items() if now - t > ALERT_COOLDOWN_SEC]:
                _WANTED_PLATE_ALERT_TS.pop(k, None)
        WANTED_HIT[d] = person
        return WANTED_PERSON_VEHICLE_MSG, v
    if conflict_rec and conflict_rec.get("calibrated"):
        return "ROUTE ANOMALY (impossible transit)", v
    if v and v["status"] != "normal":
        return "VEHICLE: " + v["status"].upper(), v
    if vc == "truck" and curfew and in_hours(hr, curfew):
        return "TRUCK IN RESTRICTED HOURS", v
    if conflict_rec and not conflict_rec.get("calibrated"):
        return "ROUTE NOTICE (uncalibrated)", v
    if not v and not rows:
        return "NEW PLATE (first sighting)", v
    if len(rows) >= 5 and all(time.localtime(r[0]).tm_hour != hr for r in rows if r[0]):
        return "UNUSUAL HOUR (learned pattern)", v
    if why_str:
        return "ANOMALY (learned pattern)", v
    return None, v


def vinfo(v):
    """(vehicle text safe for Telegram, same + owner + match_note for the private dashboard)"""
    if not v: return "", ""
    note = v.get("match_note", "")
    note_tag = f"({note})" if note and v.get("match_type") != "exact" else ""
    base = " · ".join(x for x in (v.get("model", ""), v.get("color", ""), note_tag) if x)
    priv = " · ".join(x for x in (base, ("المالك: " + v["owner"]) if v.get("owner") else "") if x)
    return base, priv


def enroll_api(d, ip):
    """Start live face enrollment for a specific consented person (identified by id/person_id, ref, or unique name, P0-A)."""
    raw_id = d.get("id") if d.get("id") is not None else d.get("person_id")
    pid = int(raw_id) if str(raw_id or "").isdigit() and int(raw_id) > 0 else None
    ref = str(d.get("ref", "")).strip()
    name = str(d.get("name", "")).strip()
    p = R.get_person(name=name, ref=ref, person_id=pid)
    if not p:
        if name and not pid and not ref:
            same_name = [x for x in R.list_rows("persons", name) if x["name"] == name]
            if len(same_name) > 1:
                return {"ok": False, "error": "يوجد أكثر من شخص بهذا الاسم؛ حدد المعرّف (id) أو الرقم المرجعي (ref)"}
        return {"ok": False, "error": "الشخص غير موجود في السجل"}
    if not p["consent"]:
        return {"ok": False, "error": "لا توجد موافقة مسجّلة لهذا الشخص"}
    if not req_enroll(p["name"], p["status"] in ("watch", "wanted"), ip, ref=p.get("ref", ""), person_id=p["id"]):
        return {"ok": False, "error": "عملية تسجيل أخرى جارية"}
    return {"ok": True, "person_id": p["id"]}


def test_entries_list_api(d, ip):
    """TEST-ONLY: list sample entries (label تجريبي only) with the on-screen notice."""
    return TE.list_entries(APPDIR)


def test_entries_add_api(d, ip):
    """TEST-ONLY: add a consented sample image to the local test folder. Never matched, never alerts."""
    res = TE.add_entry(APPDIR, d.get("kind"), d.get("image"), d.get("consent"), ip)
    if res.get("ok"):
        log("test sample added (no matching)", f"id={res['id']} kind={d.get('kind')} by {ip}")
    return res


def test_entries_delete_api(d, ip):
    """TEST-ONLY: delete one sample entry: its image file and its record."""
    res = TE.delete_entry(APPDIR, str(d.get("id", "")))
    if res.get("ok"):
        log("test sample deleted", f"id={d.get('id')} by {ip}")
    return res


def face_plate_links_api(d, ip):
    """List face<->plate links, newest first (P0). Optional filters: person_id, sighting_id, limit (1..500)."""
    try:
        limit = int(d.get("limit", 100) or 100)
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 500))
    pid = d.get("person_id")
    sid = d.get("sighting_id")
    pid = int(pid) if str(pid or "").isdigit() and int(pid) > 0 else None
    sid = int(sid) if str(sid or "").isdigit() and int(sid) > 0 else None
    return {"ok": True, "links": R.list_face_plate_links(limit=limit, person_id=pid, sighting_id=sid)}


def person_plate_links_api(d, ip):
    """Persistent person<->plate links (WANTED scenario). POST-only, action field:
    list (optional plate/person_id filters), create (person_id, plate, note),
    delete (id). Separate from the per-event /api/face_plate_links table."""
    act = str(d.get("action") or "list").strip().lower()
    if act == "list":
        return {"ok": True, "links": R.list_person_plate_links(plate=d.get("plate"), person_id=d.get("person_id"))}
    if act == "create":
        return R.add_person_plate_link(d.get("person_id"), d.get("plate"), created_by=ip, note=d.get("note", ""))
    if act == "delete":
        lid = d.get("id") or d.get("link_id")
        if not str(lid or "").isdigit():
            return {"ok": False, "error": "معرّف رابط غير صالح"}
        ok = R.delete_person_plate_link(int(lid))
        return {"ok": ok, "error": "" if ok else "الرابط غير موجود"}
    return {"ok": False, "error": "إجراء غير معروف"}


def quarantined_api(d, ip):
    """List quarantined faces with their quarantine reason (P1)."""
    return {"ok": True, "quarantined": R.list_quarantined()}


def unquarantine_api(d, ip):
    """Remove a person from quarantine so they can be re-enrolled (P1)."""
    pid = d.get("person_id") or d.get("id")
    if not str(pid or "").isdigit():
        return {"ok": False, "error": "person_id غير صالح"}
    ok = R.unquarantine_face(int(pid), who=ip)
    if ok:
        refresh_known()
    return {"ok": ok, "error": "" if ok else "الشخص غير محجور"}


def ins_act(fn, name):
    def h(d, ip):
        if not INS: return {"ok": False, "error": "وحدة التحليل غير متاحة"}
        r = fn(); log("learning model: " + name, f"n={r.get('n', 0)} by {ip}"); return r
    return h


def tg_press(data, who):
    """A decision tapped on a phone in the operations room (Telegram)."""
    act, _, aid = str(data or "").partition(":")
    action = {"c": "confirm", "a": "ack", "d": "dismiss"}.get(act)
    if not action or not aid.isdigit(): return "طلب غير صالح"
    # P1: a FACE MATCH confirm tapped in Telegram is not documented human verification — the
    # operator must confirm from the dashboard with verified=true after checking the identity.
    if action == "confirm":
        info = alert_info(int(aid))
        if info and info.get("msg") == FACE_MATCH_MSG:
            return "مطابقة الوجه تجريبية: أكّد هوية الشخص من لوحة التحكم أولاً (verified) ثم وجّه الدورية"
    if not decide(int(aid), action, who): return "سبق البتّ في هذا التنبيه أو الإجراء غير متاح"
    return {"confirm": "جارٍ الإرسال إلى الدوريات...", "ack": "تم التسجيل", "dismiss": "تم التجاهل"}[action]


STATUS = {"fps": 0.0, "cam": "", "t0": time.time(), "cameras": {}}


def stats():
    """Numbers for the dashboard ribbon and status chips. Safe on empty or legacy databases."""
    now = time.time(); t = time.localtime(now); mid = now - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec)
    _sync_alerts_from_db()
    with DBL:
        q = lambda sql, *a: int(db.execute(sql, a).fetchone()[0] or 0)
        d = {"det24": q("SELECT COUNT(*) FROM sightings WHERE ts IS NOT NULL AND ts>? AND COALESCE(src,'live')='live'", now - 86400),
             "trucks24": q("SELECT COUNT(*) FROM sightings WHERE ts IS NOT NULL AND ts>? AND vclass='truck' AND COALESCE(src,'live')='live'", now - 86400),
             "alerts": q("SELECT COUNT(*) FROM audit WHERE action='alert' AND ts>?", mid),
             "confirmed": q("SELECT COUNT(*) FROM audit WHERE action='operator confirm' AND ts>?", mid),
             "dismissed": q("SELECT COUNT(*) FROM audit WHERE action='operator dismiss' AND ts>?", mid),
             "failed_dispatches": q("SELECT COUNT(*) FROM alerts WHERE status='confirm' AND COALESCE(dispatched,0)=0 AND COALESCE(dispatch_status,'failed') IN ('pending','in_flight','failed','uncertain')"),
             "failed_ops_alerts": q("SELECT COUNT(*) FROM alerts WHERE status='pending' AND COALESCE(notify_status,'') IN ('failed','uncertain')"),
             "vehicles": q("SELECT COUNT(*) FROM vehicles"), "persons": q("SELECT COUNT(*) FROM persons"), "chain": q("SELECT COUNT(*) FROM audit")}
    tg_cfg = bool(os.getenv("TELEGRAM_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"))
    tg_conn = bool(tg_cfg and _notify_mod.TELEGRAM_STATUS.get("connected", True))
    d.update(
        pending=len(bus.alerts), fps=STATUS["fps"], cam=STATUS["cam"], cameras=STATUS.get("cameras", {}),
        uptime=int(now - STATUS["t0"]), telegram=tg_cfg, telegram_connected=tg_conn,
        telegram_error=_notify_mod.TELEGRAM_STATUS.get("last_error", ""),
        learning=bool(INS and INS.M["model"])
    )
    return d


# ---- Rasd (phone camera app) pairing: cameras added at runtime ----
RASD = None                          # rasd.RasdManager, created in main()
_RASD_EVENTS = []                    # ("add", entry) / ("remove", cam), drained by the main loop
_RASD_LOCK = threading.Lock()
_RASD_STORE = os.path.join(APPDIR, ".mersad_rasd_cams.json")


class _AnyEvent:
    """is_set() when either the per-camera or the global stop event is set."""
    def __init__(self, *evs): self.evs = evs
    def is_set(self): return any(e.is_set() for e in self.evs)
    def wait(self, t=None): return self.evs[0].wait(t)


def _rasd_on_add(entry, is_new):
    with _RASD_LOCK:
        _RASD_EVENTS.append(("add", entry))


def _rasd_on_remove(cam):
    with _RASD_LOCK:
        _RASD_EVENTS.append(("remove", cam))


def _rasd_start_api(d, ip):
    if RASD is None:
        return {"ok": False, "error": "غير متاح"}
    from server import get_lan_ip
    lan_ip = get_lan_ip()
    return RASD.start_pairing({"address": f"{lan_ip}:{bus.port}", "lan_ready": bus.host == "0.0.0.0",
                               "discovery": bus.host == "0.0.0.0"})


def _rasd_list_api(d, ip):
    return RASD.list_cams() if RASD else {"ok": False, "error": "غير متاح"}


def _rasd_remove_api(d, ip):
    if RASD is None:
        return {"ok": False, "error": "غير متاح"}
    res = RASD.remove(str(d.get("cam", "")))
    if res.get("ok"):
        log("rasd camera unpaired", str(d.get("cam", ""))[:40])
    return res


def _new_cam_state(cam_name, src_item, cap_obj, is_open, is_eof, now_init):
    return {
        "cam": cam_name, "src": src_item, "lock": threading.Lock(), "cap": cap_obj,
        "status": "online" if is_open else "reconnecting",
        "n": 0, "det_runs": 0, "votes": {}, "tracks": {}, "last_seen": {}, "last_plate": None,
        "boxes": [], "vboxes": [],
        "fail_count": 0 if is_open else 1, "consec_errors": 0,
        "disconnected_since": 0.0 if is_open else now_init,
        "next_reconnect_ts": 0.0 if is_open else (now_init + _compute_reconnect_backoff(1)),
        "offline_alert_sent": False, "fps": 0.0, "fps_t": now_init, "fps_n": 0,
        "latest_frame": None, "latest_frame_seq": 0, "last_processed_seq": 0,
        "last_frame_ts": now_init if is_open else 0.0,
        "read_failed": not is_open, "just_reconnected": False,
        "logged_session_start": is_open, "eof": is_eof,
    }


def wire():
    bus.on_stats = stats
    bus.verify, bus.on_list, bus.on_template, bus.on_import = verify, R.list_rows, R.template, R.import_file
    bus.on_insights = INS.summary if INS else (lambda: {"model": {"ready": False, "type": "none", "reason": "module_disabled"}, "forecast": None, "anomalies": [], "corridors": [], "paths": []})
    bus.on_path = INS.plate_path if INS and hasattr(INS, "plate_path") else (lambda p: {"ok": False, "error": "غير متاح"})
    bus.post = {
        # P1: /api/decision goes through decision_api so the FACE MATCH human-confirmation gate
        # (verified=true) is enforced for dashboard callers too.
        "/api/decision": decision_api,
        "/api/retry_dispatch": lambda d, ip: retry_dispatch(int(d["id"]), ip) if str(d.get("id", "")).isdigit() else {"ok": False, "error": "معرّف غير صالح"},
        # P0: manually resend failed operations-room notifications; list face<->plate links.
        "/api/retry_ops_alerts": lambda d, ip: retry_ops_alerts(ip),
        "/api/face_plate_links": face_plate_links_api,
        # WANTED: persistent person<->plate links (create/list/delete).
        "/api/person_plate_links": person_plate_links_api,
        # P1: list quarantined faces (with reason) and lift a quarantine.
        "/api/quarantined": quarantined_api,
        "/api/unquarantine": unquarantine_api,
        # P1-H: /api/archive_evidence ignores any user-supplied retention_days and strictly uses configured retention (>= 7 days)
        "/api/archive_evidence": lambda d, ip: {"ok": True, **archive_old_evidence(retention_days=None, who=f"api:{ip}", _allow_test_override=False)},
        "/api/insights/train": ins_act(lambda: INS.train(), "train"),
        "/api/insights/seed": ins_act(lambda: INS.seed_demo(), "seed demo history"),
        "/api/insights/clear": ins_act(lambda: INS.clear_demo(), "clear demo history"),
        "/api/vehicle": R.save_vehicle,
        "/api/vehicle/delete": lambda d, ip: R.delete("vehicles", d.get("key", ""), ip),
        "/api/person": R.save_person,
        "/api/person/delete": lambda d, ip: R.delete("persons", d.get("key", ""), ip),
        "/api/enroll": enroll_api,
        # TEST-ONLY sample entries (تجريبي): local folder only, no matching, no alerts, no upload.
        "/api/test_entries/list": test_entries_list_api,
        "/api/test_entries/add": test_entries_add_api,
        "/api/test_entries/delete": test_entries_delete_api,
        "/api/rasd/start": _rasd_start_api,
        "/api/rasd/cancel": lambda d, ip: RASD.cancel_pairing() if RASD else {"ok": False},
        "/api/rasd/list": _rasd_list_api,
        "/api/rasd/remove": _rasd_remove_api,
    }
    bus.public_post = {"/api/rasd/pair": lambda d, ip: RASD.pair(d, ip) if RASD else {"ok": False, "error": "غير متاح"}}


DEFAULTS = {
    "source": "0", "cam": "CAM1", "host": "127.0.0.1", "allow_lan": False, "port": 8000,
    "trucks_only": False, "truck_curfew": "", "face_score": 0.45,
    "evidence_retention_days": 30, "open_browser": True, "first_run_done": False, "dashboard_token": "",
    "telegram_token": "", "telegram_chat_id": "", "telegram_patrol_chat_id": "", "camera_links": {}
}


_DASHBOARD_TOKEN_FILE = ".dashboard_token"


def resolve_persistent_dashboard_token(appdir=None):
    """Load or create the persistent dashboard token (P0).
    Priority is decided by main(): --token > cfg dashboard_token > this persisted token.
    The token is stored in APPDIR with 0600 permissions and reused across restarts, so a
    dashboard link saved on a phone keeps working after a reboot. Returns None on any error
    (caller then falls back to the per-process random token from server.Bus)."""
    base = os.path.abspath(appdir or APPDIR)
    path = os.path.join(base, _DASHBOARD_TOKEN_FILE)
    if os.path.lexists(path):
        if os.path.islink(path):
            logger.error("Security error: %s is a symbolic link; refusing to load dashboard token", path)
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                tok = f.read().strip()
            if tok and len(tok) >= 8 and re.fullmatch(r"[A-Za-z0-9_\-]+", tok):
                if os.name == "posix":
                    try:
                        if (stat.S_IMODE(os.stat(path).st_mode) & 0o077) != 0:
                            os.chmod(path, 0o600)
                    except OSError as _e:
                        logger.debug("resolve_persistent_dashboard_token: suppressed OSError: %s", _e)
                return tok
        except OSError as e:
            logger.error("Cannot read dashboard token file %s: %s", path, e)
            return None
    tok = secrets.token_urlsafe(12)
    try:
        R.atomic_write_secret_bytes(path, tok.encode("utf-8"))
    except OSError as e:
        logger.error("Cannot persist dashboard token to %s: %s", path, e)
        return None
    return tok


def _load_secrets_file():
    """Load .mersad_secrets.json safely, rejecting symlinks and enforcing 0600 on POSIX (P1-D)."""
    if not os.path.lexists(_SECRETS_FILE):
        return {}
    if os.path.islink(_SECRETS_FILE):
        logger.error("Security error: %s is a symbolic link; refusing to load secrets", _SECRETS_FILE)
        return {}
    if os.name == "posix":
        try:
            st_mode = stat.S_IMODE(os.stat(_SECRETS_FILE).st_mode)
            if (st_mode & 0o077) != 0:
                os.chmod(_SECRETS_FILE, 0o600)
        except OSError as _e:
            logger.debug("_load_secrets_file: suppressed OSError: %s", _e)
    try:
        with open(_SECRETS_FILE, encoding="utf-8") as sf:
            data = json.load(sf)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        logger.error("Corrupt or unreadable secrets file %s: %s", _SECRETS_FILE, redact_url(e))
        return {}


def _save_secrets_file(sec_dict):
    """Atomically write .mersad_secrets.json with 0600 permissions from birth (P1-D).
    Never leaves a partial or world-readable file on interruption."""
    payload = json.dumps(sec_dict, indent=2, ensure_ascii=False).encode("utf-8")
    R.atomic_write_secret_bytes(_SECRETS_FILE, payload)


def save_cfg(cfg):
    """Save configuration to mersad_config.json safely (P1-G, P1-D):
    - Never writes telegram_token in plaintext into mersad_config.json.
    - If a file-sourced token exists (and didn't come from preexisting OS env), migrates/preserves it in .mersad_secrets.json (0600).
    - Redacts any RTSP/HTTP passwords before writing source to mersad_config.json if stored in secrets."""
    safe_cfg = {k: v for k, v in cfg.items() if not str(k).startswith("_")}
    sec = _load_secrets_file()
    tok_val = str(safe_cfg.get("telegram_token") or "").strip()
    env_tok = _PREEXISTING_ENV.get("TELEGRAM_TOKEN", "")
    if tok_val and tok_val != env_tok:
        sec["telegram_token"] = tok_val
        _save_secrets_file(sec)
    safe_cfg["telegram_token"] = ""

    src_val = str(safe_cfg.get("source") or "")
    if re.search(r"(?:rtsp|rtsps|http|https)://[^:/\s]+:[^@/\s]+@", src_val, flags=re.IGNORECASE):
        sec["source_with_credentials"] = src_val
        _save_secrets_file(sec)
        safe_cfg["source"] = redact_url(src_val)

    tmp_cfg = f".mersad_config.json.tmp.{os.getpid()}"
    try:
        with open(tmp_cfg, "w", encoding="utf-8") as cf:
            json.dump(safe_cfg, cf, indent=2, ensure_ascii=False)
            cf.flush()
            os.fsync(cf.fileno())
        os.replace(tmp_cfg, "mersad_config.json")
    finally:
        if os.path.exists(tmp_cfg):
            try: os.remove(tmp_cfg)
            except OSError as _e:
                logger.debug("save_cfg: suppressed OSError: %s", _e)


def load_cfg():
    """Load mersad_config.json and .mersad_secrets.json while tracking the origin of each credential (P1-G, P1-D).
    Never loses a file-configured token when save_cfg() is called, and never overwrites preexisting OS env vars."""
    cfg = dict(DEFAULTS)
    sec = _load_secrets_file()
    file_had_token = False
    file_tok_val = ""
    try:
        if os.path.exists("mersad_config.json"):
            with open("mersad_config.json", encoding="utf-8") as cf:
                loaded = json.load(cf)
                if loaded.get("telegram_token"):
                    file_had_token = True
                    file_tok_val = str(loaded["telegram_token"]).strip()
                cfg.update(loaded)
        else:
            save_cfg(DEFAULTS)
    except Exception as e:
        logger.warning("Config problem (using defaults): %s", redact_url(e))
        print("Config problem (using defaults):", redact_url(e))

    if file_had_token:
        warn_msg = (
            "WARNING: Telegram token found in plaintext in mersad_config.json. "
            "Migrating token to restricted '.mersad_secrets.json' (mode 0600) and clearing plaintext from mersad_config.json."
        )
        logger.warning(warn_msg)
        print(warn_msg)
        sec["telegram_token"] = file_tok_val
        _save_secrets_file(sec)
        cfg["telegram_token"] = ""
        save_cfg(cfg)

    # Restore credentials from .mersad_secrets.json if not overridden
    if sec.get("source_with_credentials") and "***" in str(cfg.get("source", "")):
        cfg["source"] = sec["source_with_credentials"]

    eff_token = _PREEXISTING_ENV.get("TELEGRAM_TOKEN") or sec.get("telegram_token") or cfg.get("telegram_token") or ""
    if eff_token:
        os.environ["TELEGRAM_TOKEN"] = str(eff_token)
    for k, env in (("telegram_chat_id", "TELEGRAM_CHAT_ID"), ("telegram_patrol_chat_id", "TELEGRAM_PATROL_CHAT_ID")):
        val = _PREEXISTING_ENV.get(env) or cfg.get(k) or sec.get(k) or ""
        if val:
            os.environ[env] = str(val)

    if cfg.get("allow_lan") and cfg.get("host") == "127.0.0.1":
        cfg["host"] = "0.0.0.0"
    if INS and cfg.get("camera_links"):
        INS.configure_topology(cfg["camera_links"])
    return cfg


def _make_offline_frame(cam_name, status_str="RECONNECTING"):
    """Generate an explicit status frame when a camera is offline/reconnecting so stale frames are never shown as live (P0-D, P1-C)."""
    f = np.full((360, 640, 3), 24, dtype=np.uint8)
    bar_color = (0, 0, 150) if status_str.upper() == "OFFLINE" else (0, 110, 180)
    cv2.rectangle(f, (0, 0), (640, 50), bar_color, -1)
    cv2.putText(f, f"{cam_name}: CAMERA {status_str.upper()}", (20, 34), FONT, 0.8, (255, 255, 255), 2)
    cv2.putText(f, "Stream interrupted - attempting automatic reconnection...", (20, 180), FONT, 0.6, (180, 190, 210), 1)
    cv2.putText(f, time.strftime("%Y-%m-%d %H:%M:%S"), (20, 320), FONT, 0.55, (120, 130, 150), 1)
    return cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()


def _compute_reconnect_backoff(fail_count):
    """Bounded exponential backoff for camera reconnection (P1-C):
    Increases exponentially up to MAX_RECONNECT_ATTEMPTS, then continues retrying at a bounded ceiling (RECONNECT_MAX_SEC)
    without ever permanently abandoning the camera."""
    fc = max(1, int(fail_count or 1))
    exp_power = min(fc - 1, max(1, MAX_RECONNECT_ATTEMPTS))
    raw_backoff = RECONNECT_BASE_SEC * (2 ** exp_power)
    return min(float(RECONNECT_MAX_SEC), float(raw_backoff))


def detect_faces_scaled(det, frame, max_w=None):
    """YuNet on a downscaled copy when the frame is wider than max_w (default FACE_DET_MAX_W);
    returned boxes/landmarks are scaled back to full-res so alignCrop/recognition still use full pixels."""
    max_w = int(max_w or FACE_DET_MAX_W)
    H, W = frame.shape[:2]
    if W <= max_w:
        det.setInputSize((W, H))
        _, fs = det.detect(frame)
        return fs if fs is not None else []
    k = max_w / float(W)
    small = cv2.resize(frame, (max_w, max(16, int(round(H * k)))), interpolation=cv2.INTER_AREA)
    det.setInputSize((small.shape[1], small.shape[0]))
    _, fs = det.detect(small)
    if fs is None:
        return []
    fs = np.array(fs, dtype=np.float32, copy=True)
    fs[:, :14] /= k
    return fs


def _open_camera(src, timeout_ms=RTSP_TIMEOUT_MS):
    """Open a camera with FFmpeg/RTSP open+read timeouts when available (P1), so a dead RTSP
    stream fails fast instead of hanging the open call for minutes. Falls back to a plain open
    for local/USB sources (digits), for OpenCV builds without the timeout properties, and for
    the test FakeCap (which takes a single argument and has no .set()). Returns the capture
    object (possibly not opened) or None on exception."""
    is_digit = str(src).isdigit()
    cap = None
    if not is_digit:
        try:
            cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG)
        except Exception:
            cap = None
    if cap is None:
        try:
            cap = cv2.VideoCapture(int(src) if is_digit else src)
        except Exception:
            return None
    if cap is not None:
        for prop in (getattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC", None),
                     getattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC", None)):
            if prop is None:
                continue
            try:
                cap.set(prop, int(timeout_ms))
            except Exception as _e:
                logger.debug("_open_camera: suppressed Exception: %s", _e)
    return cap


def _open_cameras_parallel(sources, timeout_sec=20.0):
    """Open all camera sources concurrently (P1) so one hung RTSP stream never delays the others
    at startup. Returns a list of (cap_obj, is_open, is_eof) aligned with sources; any source
    still opening after timeout_sec is reported as not open (its reader thread keeps retrying).
    Failed captures are released here; the caller only keeps opened ones."""
    results = [None] * len(sources)

    def _open_one(idx, src_item):
        cap_obj = _open_camera(src_item)
        is_open = bool(cap_obj and cap_obj.isOpened())
        is_eof = bool(not is_open and cap_obj is not None and getattr(cap_obj, "eof", False))
        if not is_open and cap_obj is not None:
            try:
                cap_obj.release()
            except Exception as _e:
                logger.debug("_open_one: suppressed Exception: %s", _e)
            cap_obj = None
        results[idx] = (cap_obj, is_open, is_eof)

    threads = []
    for idx, src_item in enumerate(sources):
        t = threading.Thread(target=_open_one, args=(idx, src_item), daemon=True)
        t.start()
        threads.append(t)
    deadline = time.time() + float(timeout_sec)
    for t in threads:
        t.join(max(0.0, deadline - time.time()))
    for idx, r in enumerate(results):
        if r is None:
            results[idx] = (None, False, False)
    return results


def _camera_reader_worker(st, stop_ev):
    """Dedicated per-camera reader thread (P1-C):
    - Isolates blocking VideoCapture() open and .read() calls so a slow or hung RTSP stream never stalls other cameras.
    - Continuously attempts reconnection with bounded exponential backoff until stop_ev is set or finite test EOF is reached."""
    src_spec = st["src"]
    while not stop_ev.is_set() and not STOP_MAIN_EVENT.is_set():
        with st["lock"]:
            if st["eof"]:
                break
            cap_obj = st["cap"]
            next_rc = st["next_reconnect_ts"]

        if cap_obj is None:
            now_w = time.time()
            if now_w < next_rc:
                time.sleep(min(0.01, max(0.002, next_rc - now_w)))
                continue
            new_cap = None
            try:
                new_cap = _open_camera(src_spec)  # P1: RTSP timeouts on reconnect too
                is_op = bool(new_cap and new_cap.isOpened())
                ok_re, frame_re = (new_cap.read() if is_op else (False, None))
            except Exception as e:
                logger.debug("Camera %s reconnect exception: %s", st["cam"], redact_url(e))
                ok_re, frame_re = False, None

            if ok_re and frame_re is not None and getattr(frame_re, "size", 0) > 0:
                with st["lock"]:
                    st["cap"] = new_cap
                    st["latest_frame"] = frame_re
                    st["latest_frame_seq"] += 1
                    st["last_frame_ts"] = time.time()
                    st["read_failed"] = False
                    st["just_reconnected"] = True
            else:
                is_eof = bool(new_cap is not None and getattr(new_cap, "eof", False))
                try:
                    if new_cap is not None:
                        new_cap.release()
                except Exception as _e:
                    logger.debug("_camera_reader_worker: suppressed Exception: %s", _e)
                with st["lock"]:
                    if is_eof:
                        st["eof"] = True
                        break
                    st["fail_count"] += 1
                    st["next_reconnect_ts"] = time.time() + _compute_reconnect_backoff(st["fail_count"])
                    st["read_failed"] = True
            continue

        # Pace fast in-memory sources so main loop can process each frame without skipping, while never blocking slow sources
        wait_start = time.time()
        while not stop_ev.is_set() and not STOP_MAIN_EVENT.is_set():
            with st["lock"]:
                unconsumed = st["latest_frame_seq"] > st["last_processed_seq"]
            if not unconsumed or (time.time() - wait_start) >= 0.04:
                break
            time.sleep(0.002)

        try:
            ok, frame = cap_obj.read()
        except Exception as e:
            logger.debug("Camera %s read exception: %s", st["cam"], redact_url(e))
            ok, frame = False, None

        if ok and frame is not None and getattr(frame, "size", 0) > 0:
            with st["lock"]:
                st["latest_frame"] = frame
                st["latest_frame_seq"] += 1
                st["last_frame_ts"] = time.time()
                st["read_failed"] = False
        else:
            is_eof = bool(getattr(cap_obj, "eof", False))
            try:
                cap_obj.release()
            except Exception as _e:
                logger.debug("_camera_reader_worker: suppressed Exception: %s", _e)
            now_fail = time.time()
            with st["lock"]:
                st["cap"] = None
                st["read_failed"] = True
                if is_eof:
                    st["eof"] = True
                    break
                if st["status"] == "online":
                    st["disconnected_since"] = now_fail
                    st["fail_count"] = 1
                    st["next_reconnect_ts"] = now_fail + _compute_reconnect_backoff(1)
                else:
                    st["fail_count"] += 1
                    st["next_reconnect_ts"] = now_fail + _compute_reconnect_backoff(st["fail_count"])


def main():
    global SESSION_ID, PROCESS_OWNER_ID, YOLO_IMGSZ
    STOP_MAIN_EVENT.clear()
    cfg = load_cfg()
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", action="append", help="Camera source(s); can be passed multiple times or comma-separated")
    ap.add_argument("--cam", default=cfg["cam"], help="Camera ID(s); comma-separated when using multiple sources")
    ap.add_argument("--host", default=cfg.get("host", "127.0.0.1"), help="Bind address (default 127.0.0.1; use 0.0.0.0 for LAN)")
    ap.add_argument("--plate-model", help="optional YOLO plate detector .pt")
    ap.add_argument("--imgsz", type=int, default=YOLO_IMGSZ, help="YOLO vehicle input size (default 640; P1, was 480)")
    ap.add_argument("--detect-every", type=int, default=6, help="Run vehicle/plate detection every N frames per camera (default 6; lower = more responsive, higher CPU)")
    ap.add_argument("--trucks-only", action="store_true", default=cfg["trucks_only"])
    ap.add_argument("--no-vehicles", action="store_true")
    ap.add_argument("--truck-curfew", default=cfg["truck_curfew"], help="restricted hours for trucks, e.g. 22-5")
    ap.add_argument("--port", type=int, default=cfg["port"])
    ap.add_argument("--token")
    ap.add_argument("--face-score", type=float, default=cfg["face_score"], help="min cosine similarity to raise a face alert")
    ap.add_argument("--retention-days", type=float, default=cfg.get("evidence_retention_days", 30))
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--no-telegram-listener", action="store_true", help="Do not start getUpdates polling in this process")
    a = ap.parse_args()

    sources_raw = a.source if a.source else [str(cfg["source"])]
    sources = [s.strip() for part in sources_raw for s in str(part).split(",") if s.strip()]
    cams = [c.strip() for c in str(a.cam).split(",") if c.strip()] or ["CAM1"]
    while len(cams) < len(sources):
        cams.append(f"CAM{len(cams) + 1}")

    global RASD
    RASD = _rasd.RasdManager(_RASD_STORE, on_add=_rasd_on_add, on_remove=_rasd_on_remove)
    if RASD.cams:
        cams = cams[:len(sources)]
    for _c in RASD.cams:                                   # phones paired in earlier sessions
        if _c["url"] not in sources and _c["cam"] not in cams:
            sources.append(_c["url"])
            while len(cams) < len(sources) - 1:
                cams.append(f"CAM{len(cams) + 1}")
            cams.append(_c["cam"])

    # P1-G: Only prompt interactively on the VERY FIRST run (not after unattended reboot)
    if len(sys.argv) == 1 and sys.stdin and sys.stdin.isatty() and not cfg.get("first_run_done"):
        s = input(f"Camera source [{redact_url(sources[0])}]  (0 = laptop webcam | http://PHONE_IP:8080/video | rtsp://...): ").strip()
        if s:
            sources = [x.strip() for x in s.split(",") if x.strip()]
            cfg["source"] = s
        lan_q = input(f"هل تسمح للجوالات على نفس الواي فاي بفتح اللوحة؟ Allow phones on same Wi-Fi? (y/n) [{'y' if cfg.get('allow_lan') else 'n'}]: ").strip().lower()
        if lan_q in ("y", "yes", "نعم"):
            cfg["allow_lan"] = True
            a.host = cfg["host"] = "0.0.0.0"
        elif lan_q in ("n", "no", "لا"):
            cfg["allow_lan"] = False
            a.host = cfg["host"] = "127.0.0.1"
        cfg["first_run_done"] = True
        save_cfg(cfg)

    if len(sources) > 1:
        SESSION_ID = "multi:" + uuid.uuid4().hex[:8]
    else:
        SESSION_ID = "sess-" + uuid.uuid4().hex[:8]
    PROCESS_OWNER_ID = f"pid:{os.getpid()}:{SESSION_ID}"

    if a.retention_days and a.retention_days >= MIN_RETENTION_DAYS:
        archive_old_evidence(a.retention_days, who="startup")

    curfew = tuple(map(int, a.truck_curfew.split("-"))) if a.truck_curfew else None
    det_every = max(1, int(a.detect_every))  # P2-A: configurable detection interval
    if a.imgsz:
        YOLO_IMGSZ = int(a.imgsz)  # P1: CLI override of the vehicle detection input size
    fetch_models()
    import easyocr
    easyocr_dir = resolve_resource_path(os.path.join("models", "easyocr"))
    os.makedirs(easyocr_dir, exist_ok=True)
    reader = easyocr.Reader(["ar", "en"], gpu=False, model_storage_directory=easyocr_dir)
    yolo = vyolo = None
    try:
        from ultralytics import YOLO
        if a.plate_model:
            yolo = YOLO(a.plate_model)
        if not a.no_vehicles:
            yolo_p = resolve_resource_path(os.path.join("models", "yolov8n.pt"))
            vyolo = YOLO(yolo_p if os.path.exists(yolo_p) else "yolov8n.pt")
    except Exception as e:
        logger.warning("Vehicle/truck detection off: %s", e)
        print("Vehicle/truck detection off:", e)
    trucks_only = a.trucks_only and vyolo is not None
    yunet_p = resolve_resource_path(os.path.join("models", "yunet.onnx"))
    sface_p = resolve_resource_path(os.path.join("models", "sface.onnx"))
    det = cv2.FaceDetectorYN.create(yunet_p, "", (320, 320), 0.8)
    rec = cv2.FaceRecognizerSF.create(sface_p, "")
    if a.token:
        bus.token = a.token
    elif cfg.get("dashboard_token"):
        bus.token = str(cfg["dashboard_token"])
    else:
        # P0: reuse the persisted dashboard token so saved phone links survive restarts.
        persisted = resolve_persistent_dashboard_token()
        if persisted:
            bus.token = persisted
    FACE_ALERT[0] = a.face_score
    if INS:
        threading.Thread(target=INS.train, daemon=True).start()
    wire()
    _sync_alerts_from_db(reset_stuck_in_flight=True)
    stop_ev = threading.Event()
    threading.Thread(target=_dispatch_retry_loop, args=(stop_ev,), daemon=True).start()
    if not a.no_telegram_listener and start_listener(tg_press, stop_event=stop_ev):
        print("Telegram buttons active: decisions can be made from the phone.")
    refresh_known()
    srv = start_server(a.port, host=a.host)
    if a.host == "0.0.0.0":
        _rasd.start_discovery(a.port, stop_ev, name=os.environ.get("COMPUTERNAME", "MERSAD"))
    if cfg.get("open_browser") and not a.no_window:
        webbrowser.open(f"http://127.0.0.1:{a.port}/?k={bus.token}")
    if not (os.getenv("TELEGRAM_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")):
        print("Telegram alerts off (set TELEGRAM_TOKEN and TELEGRAM_CHAT_ID to enable).")

    # P0-D & P1-C: Independent per-camera state, continuous reconnection, & non-blocking reader threads
    cam_states = {}
    reader_threads = []
    now_init = time.time()
    # P1: open all cameras in parallel (one hung RTSP stream no longer delays the others).
    opened = _open_cameras_parallel(sources)
    for (src_item, cam_name), (cap_obj, is_open, is_eof) in zip(zip(sources, cams), opened):
        if not is_open:
            red_s = redact_url(src_item)
            logger.warning("Camera source initially unavailable (entering reconnect monitor): %s (%s)", red_s, cam_name)
            print(f"\nCamera source initially unavailable (monitoring for reconnection): {red_s} ({cam_name})")

        st = _new_cam_state(cam_name, src_item, cap_obj, is_open, is_eof, now_init)
        if not is_open:
            bus.set_frame(_make_offline_frame(cam_name, "reconnecting"), cam=cam_name, status="reconnecting")
            bus.publish({"type": "camera_status", "cam": cam_name, "status": "reconnecting"})
        cam_states[cam_name] = st

    STATUS["cam"] = ",".join(cam_states.keys())
    STATUS["cameras"] = {
        k: {"status": v["status"], "fps": 0.0, "frames": 0, "detections": 0, "errors": 0, "fail_count": v["fail_count"]}
        for k, v in cam_states.items()
    }
    for cam_name, st in cam_states.items():
        if st["status"] == "online":
            log("session start", cam_name)
        rt = threading.Thread(target=_camera_reader_worker, args=(st, stop_ev), daemon=True, name=f"cam_reader_{cam_name}")
        rt.start()
        reader_threads.append(rt)

    print("Faces are matched ONLY against volunteers who gave consent. Bystander faces in evidence photos are blurred.")

    t_faces = 0.0
    gui_enabled = not a.no_window
    try:
        while not STOP_MAIN_EVENT.is_set():
            any_alive = False
            processed_any_frame = False
            now_loop = time.time()
            with _RASD_LOCK:
                rasd_ev, _RASD_EVENTS[:] = list(_RASD_EVENTS), []
            for kind_ev, payload_ev in rasd_ev:
                if kind_ev == "add":
                    cn = payload_ev["cam"]
                    old = cam_states.get(cn)
                    if old is not None:                        # re-pair: swap the source, keep the id
                        with old["lock"]:
                            old["src"] = payload_ev["url"]
                            old["next_reconnect_ts"] = 0.0
                            old["eof"] = False
                        continue
                    stc = _new_cam_state(cn, payload_ev["url"], None, False, False, time.time())
                    stc["next_reconnect_ts"] = 0.0
                    stc["fail_count"] = 0
                    stc["stop"] = threading.Event()
                    cam_states[cn] = stc
                    STATUS["cameras"][cn] = {"status": "reconnecting", "fps": 0.0, "frames": 0, "detections": 0, "errors": 0, "fail_count": 0}
                    STATUS["cam"] = ",".join(cam_states.keys())
                    bus.set_frame(_make_offline_frame(cn, "reconnecting"), cam=cn, status="reconnecting")
                    bus.publish({"type": "camera_status", "cam": cn, "status": "reconnecting"})
                    log("rasd camera added", cn)
                    th = threading.Thread(target=_camera_reader_worker, args=(stc, _AnyEvent(stc["stop"], stop_ev)), daemon=True, name=f"cam_reader_{cn}")
                    th.start()
                    reader_threads.append(th)
                elif kind_ev == "remove":
                    old = cam_states.pop(payload_ev, None)
                    if old is not None:
                        if "stop" in old:
                            old["stop"].set()
                        with old["lock"]:
                            cap_old, old["cap"] = old["cap"], None
                        try:
                            cap_old and cap_old.release()
                        except Exception as _e:
                            logger.debug("rasd remove: suppressed Exception: %s", _e)
                        STATUS["cameras"].pop(payload_ev, None)
                        bus.cam_frames.pop(payload_ev, None)
                        STATUS["cam"] = ",".join(cam_states.keys())
                        bus.publish({"type": "camera_status", "cam": payload_ev, "status": "removed"})
                        log("rasd camera removed", payload_ev)
            for cam_name, st in list(cam_states.items()):
                with st["lock"]:
                    just_rec = st["just_reconnected"]
                    if just_rec:
                        st["just_reconnected"] = False
                    has_new_frame = st["latest_frame_seq"] > st["last_processed_seq"]
                    frame = st["latest_frame"] if has_new_frame else None
                    if has_new_frame:
                        st["last_processed_seq"] = st["latest_frame_seq"]
                    is_eof = st["eof"]
                    read_failed = st["read_failed"]
                    last_f_ts = st["last_frame_ts"]
                    fail_cnt = st["fail_count"]

                if just_rec:
                    if not st["logged_session_start"]:
                        st["logged_session_start"] = True
                        log("session start", cam_name)
                    st["status"] = "online"
                    st["offline_alert_sent"] = False
                    st["disconnected_since"] = 0.0
                    log("camera reconnected", cam_name)
                    bus.publish({"type": "camera_status", "cam": cam_name, "status": "online"})

                if not has_new_frame or frame is None or getattr(frame, "size", 0) == 0:
                    stalled = (last_f_ts > 0 and (now_loop - last_f_ts) >= CAMERA_STALL_SEC)
                    if read_failed or stalled or st["status"] != "online":
                        if st["status"] == "online":
                            st["disconnected_since"] = now_loop
                            st["status"] = "reconnecting"
                            bus.set_frame(_make_offline_frame(cam_name, "reconnecting"), cam=cam_name, status="reconnecting")
                            bus.publish({"type": "camera_status", "cam": cam_name, "status": "reconnecting"})
                        elif st["disconnected_since"] > 0 and (now_loop - st["disconnected_since"]) >= OFFLINE_ALERT_SEC and not st["offline_alert_sent"]:
                            st["status"] = "offline"
                            st["offline_alert_sent"] = True
                            bus.set_frame(_make_offline_frame(cam_name, "offline"), cam=cam_name, status="offline")
                            bus.publish({"type": "camera_status", "cam": cam_name, "status": "offline"})
                            log("camera offline", cam_name)
                            send_alert(
                                f"⚠️ انقطاع بث الكاميرا {cam_name} لأكثر من {int(OFFLINE_ALERT_SEC)} ثوانٍ.",
                                chat_env="TELEGRAM_CHAT_ID",
                                sync=False,
                                idempotency_key=f"cam_off:{cam_name}:{int(st['disconnected_since'])}"
                            )
                        elif st["status"] in ("reconnecting", "offline"):
                            # Keep status frame fresh so old camera frames are never mistaken for a live feed (P1-C item 6)
                            bus.set_frame(_make_offline_frame(cam_name, st["status"]), cam=cam_name, status=st["status"])

                    STATUS["cameras"][cam_name] = {
                        "status": st["status"], "fps": st["fps"] if st["status"] == "online" else 0.0,
                        "frames": st["n"], "detections": st["det_runs"], "errors": st["consec_errors"],
                        "fail_count": fail_cnt
                    }
                    if not is_eof:
                        any_alive = True
                    continue

                any_alive = True
                processed_any_frame = True
                st["status"] = "online"
                st["n"] += 1
                st["fps_n"] += 1
                if now_loop - st["fps_t"] >= 2.0:
                    st["fps"] = round(st["fps_n"] / (now_loop - st["fps_t"]), 1)
                    st["fps_t"], st["fps_n"] = now_loop, 0
                    STATUS["fps"] = st["fps"]

                # P0-D: Per-frame exception guard with consecutive error counter so a single frame error never kills the program
                try:
                    H, W = frame.shape[:2]
                    view = frame.copy()
                    fs = detect_faces_scaled(det, frame)
                    fs = fs if fs is not None else []
                    main_face, names, unmatched_face_boxes = None, [], []
                    face_entries = []
                    for f in fs:
                        x, y, bw, bh = map(int, f[:4])
                        raw_emb = rec.feature(rec.alignCrop(frame, f))
                        m_res = match_face_embedding(raw_emb, rec=rec)
                        name, sc, wl = m_res[0], m_res[1], m_res[2]
                        pid_m = getattr(m_res, "person_id", 0)
                        ref_m = getattr(m_res, "ref", "")
                        names.append(name)
                        if name == "unenrolled":
                            unmatched_face_boxes.append((x, y, bw, bh))
                        face_entries.append((x, y, bw, bh, name, sc, wl, raw_emb, pid_m, ref_m))
                        if main_face is None or bw * bh > main_face[1]:
                            main_face = (raw_emb, bw * bh)

                    # P1: blur unmatched faces in the LIVE view too (evidence frames were already
                    # blurred at raise_alert; the dashboard/window must not show bystanders either).
                    if unmatched_face_boxes:
                        blurred_view = blur_unmatched_faces(view, unmatched_face_boxes)
                        if blurred_view is not None:
                            view = blurred_view
                    for (x, y, bw, bh, name, sc, wl, _, pid_m, ref_m) in face_entries:
                        face_step(name, sc, wl, frame, cam_name, frame_idx=st["n"],
                                  unmatched_faces=unmatched_face_boxes, person_id=pid_m, ref=ref_m)
                        cv2.rectangle(view, (x, y), (x + bw, y + bh), (255, 160, 0), 2)
                        cv2.putText(view, f"{name} {sc:.2f}" if sc else name, (x, max(15, y - 6)), FONT, .55, (255, 160, 0), 2)

                    enroll_step(main_face[0] if main_face and st["n"] % 4 == 0 else None,
                                main_face[1] if main_face else None)
                    if now_loop - t_faces > 1.0:
                        t_faces = now_loop
                        bus.publish({"type": "faces", "n": len(fs), "names": sorted({x for x in names if x != "unenrolled"})})

                    # P0-D: Per-camera frame counter so every camera gets equal detection scheduling.
                    # Interval configurable via --detect-every (default 6; P2-A).
                    if st["n"] % det_every == 0:
                        st["det_runs"] += 1
                        now_f = time.time()
                        # P3: a failed detection run keeps the last vehicle and plate boxes (they stay on
                        # screen) and is logged as a warning, instead of silently dropping the boxes.
                        try:
                            vboxes_now = detect_vehicles(frame, vyolo)
                            hits_now = _find_plate_hits(frame, vboxes_now, yolo, trucks_only)
                        except Exception as det_err:
                            logger.warning("Vehicle/plate detection failed on camera %s; keeping the last boxes: %s",
                                           cam_name, redact_url(det_err))
                            vboxes_now, hits_now = st["vboxes"], None
                        if hits_now is not None:
                            st["vboxes"], st["boxes"] = vboxes_now, []
                        for (x, y, bw, bh, pts, vc) in (hits_now or []):
                            # P1: perspective-correct the crop when 4 corners exist, else use a
                            # padded plain crop (padding gives OCR context around tight boxes).
                            crop = warp_plate_crop(frame, pts) if pts is not None else None
                            if crop is None:
                                crop = _pad_crop(frame, x, y, bw, bh)
                            d, c = None, 0.0
                            try:
                                d, c = read_plate(reader, crop) if crop is not None else (None, 0.0)
                            except Exception as ocr_err:
                                logger.warning("Plate read failed on camera %s; box kept without a read: %s",
                                               cam_name, redact_url(ocr_err))
                            # The box is kept even when the read is empty or failed (it shows the plate was found).
                            st["boxes"].append((x, y, bw, bh, d))
                            if not d:
                                continue
                            confirmed = confirm_plate_read(d, c, (x, y, bw, bh), now_f, st["votes"], st["tracks"], st["last_seen"])
                            if confirmed:
                                cm, direction = confirmed[0], confirmed[1]
                                win_plate = getattr(confirmed, "plate", d) or d
                                l_conf = getattr(confirmed, "letters_confirmed", True)
                                st["last_plate"] = win_plate
                                msg, v = register(win_plate, cm, cam_name, vc, curfew, direction, raw_text=d,
                                                  session_id=SESSION_ID, letters_confirmed=l_conf)
                                base, detail = vinfo(v)
                                if msg == WANTED_PERSON_VEHICLE_MSG:
                                    detail = " · ".join(x for x in (detail, wanted_person_detail(win_plate)) if x)
                                bus.publish({"type": "sighting", "plate": win_plate, "cam": cam_name, "vclass": vc, "direction": direction,
                                             "ts": time.strftime("%H:%M:%S"), "conf": round(cm, 2),
                                             "model": v["model"] if v else "", "status": v["status"] if v else "",
                                             "match_note": v.get("match_note", "") if v else ""})
                                if msg:
                                    if msg.startswith(("ANOMALY", "ROUTE", "POSSIBLE")):
                                        detail = " · ".join(x for x in (detail, WHY.get(win_plate, "")) if x)
                                    raise_alert(msg, win_plate, cam_name, frame, detail=detail,
                                                extra=f"\nنوع المركبة: {vc}\nالاتجاه/المسار: {direction}"
                                                + (f"\nالسيارة: {base}" if base else "")
                                                + (f"\nالسبب: {WHY[win_plate]}" if msg.startswith(("ANOMALY", "ROUTE", "POSSIBLE")) and win_plate in WHY else ""),
                                                unmatched_faces=unmatched_face_boxes)
                                if INS:
                                    # P1: retrain when 100 sightings arrived since the last train,
                                    # or only 50 when no model exists yet (cold-start fix).
                                    INS.maybe_retrain()

                    for (x, y, bw, bh, vc) in st["vboxes"]:
                        cv2.rectangle(view, (x, y), (x + bw, y + bh), (0, 200, 255), 2)
                        cv2.putText(view, vc.upper(), (x, max(15, y - 6)), FONT, .6, (0, 200, 255), 2)
                    for (x, y, bw, bh, d) in st["boxes"]:
                        cv2.rectangle(view, (x, y), (x + bw, y + bh), (0, 220, 0), 2)
                        if d:
                            cv2.putText(view, d, (x, max(15, y - 6)), FONT, .7, (0, 220, 0), 2)
                    if bus.alerts:
                        cv2.rectangle(view, (0, 0), (W, 60), (0, 0, 180), -1)
                        cv2.putText(view, f"ALERT: {bus.alerts[0]['msg']}  [C]onfirm [X]dismiss", (10, 38), FONT, .7, (255, 255, 255), 2)
                    if st["n"] % 2 == 0:
                        sm = cv2.resize(view, (640, int(640 * H / W)))
                        jpg_bytes = cv2.imencode(".jpg", sm, [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()
                        bus.set_frame(jpg_bytes, cam=cam_name, status="online")
                    st["consec_errors"] = 0
                except Exception as frame_err:
                    st["consec_errors"] += 1
                    logger.error("Error processing frame #%d on camera %s (consec=%d): %s",
                                 st["n"], cam_name, st["consec_errors"], redact_url(frame_err), exc_info=True)

                STATUS["cameras"][cam_name] = {
                    "status": st["status"], "fps": st["fps"], "frames": st["n"],
                    "detections": st["det_runs"], "errors": st["consec_errors"], "fail_count": fail_cnt
                }

                k = 255
                if gui_enabled:
                    try:
                        cv2.imshow(f"MERSAD AI ({cam_name})", view)
                        k = cv2.waitKey(1) & 0xFF
                    except cv2.error as gui_err:
                        logger.warning("OpenCV GUI (imshow) unavailable in headless build; continuing in headless dashboard mode: %s", gui_err)
                        gui_enabled = False
                if k == ord("q"):
                    any_alive = False
                    break
                if k in (ord("c"), ord("x")) and bus.alerts:
                    decide(bus.alerts[0]["id"], "confirm" if k == ord("c") else "dismiss", "console")
                if k == ord("p") and st["last_plate"]:
                    R.save_vehicle({**(R.lookup_vehicle(st["last_plate"]) or {"plate": st["last_plate"]}), "status": "watch"}, "console")
                if k == ord("e"):
                    nm = input("Volunteer name: ").strip()
                    ref_in = input("Reference ID (optional, to distinguish homonymous names): ").strip()
                    if nm and input("Did this person give explicit consent? (y/n) ").lower() == "y":
                        w = input("Add to demo watchlist? (y/n) ").lower() == "y"
                        res_p = R.save_person({"name": nm, "ref": ref_in, "consent": True, "status": "watch" if w else "normal"}, "console")
                        req_enroll(nm, w, "console", ref=ref_in, person_id=res_p.get("id"))
            if not any_alive:
                break
            if not processed_any_frame:
                time.sleep(0.005)
    except KeyboardInterrupt:
        pass
    finally:
        stop_ev.set()
        for rt in reader_threads:
            try:
                rt.join(timeout=1.0)
            except Exception as _e:
                logger.debug("main: suppressed Exception: %s", _e)
        for cam_name, st in cam_states.items():
            with st["lock"]:
                cap_to_rel = st["cap"]
                st["cap"] = None
            try:
                if cap_to_rel is not None:
                    cap_to_rel.release()
            except Exception as _e:
                logger.debug("main: suppressed Exception: %s", _e)
            if st.get("logged_session_start"):
                log("session end", cam_name)
        if gui_enabled:
            try: cv2.destroyAllWindows()
            except Exception as _e:
                logger.debug("main: suppressed Exception: %s", _e)
        try: srv.shutdown()
        except Exception as _e:
            logger.debug("main: suppressed Exception: %s", _e)


if __name__ == "__main__":
    import multiprocessing; multiprocessing.freeze_support()
    try:
        if "--verify" in sys.argv:
            print(verify())
        else:
            main()
    except Exception:
        import traceback; traceback.print_exc()
        if getattr(sys, "frozen", False):
            input("\nERROR - press Enter to close...")

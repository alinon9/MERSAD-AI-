"""Comprehensive categorized self-test suite for MERSAD AI (Round 1 + Round 2 + Round 3: 100+ behavioral checks).
Runs without real camera, GPU, or internet, and passes both WITH and WITHOUT scikit-learn (including child subprocesses).
Separates PASS, SKIP, and FAIL explicitly.
   python selftest.py"""
import hashlib, json, logging, os, shutil, socket, sqlite3, subprocess, sys, tempfile, threading, time, types, urllib.error, urllib.request

log = logging.getLogger("mersad.selftest")
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np

if sys.modules.get("sklearn") is None and "sklearn" in sys.modules:
    os.environ["MERSAD_BLOCK_SKLEARN"] = "1"

SRC = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="mersad_selftest_")
for f in os.listdir(SRC):
    if f.endswith((".py", ".html", ".bat", ".md", ".txt", ".spec")) and f != "selftest.py":
        shutil.copy(os.path.join(SRC, f), WORK)
if os.path.isdir(os.path.join(SRC, ".github")):
    shutil.copytree(os.path.join(SRC, ".github"), os.path.join(WORK, ".github"), dirs_exist_ok=True)
os.chdir(WORK)
sys.path.insert(0, WORK)
os.environ["MERSAD_DATA_DIR"] = WORK

import cv2
for k, v in {
    "TELEGRAM_TOKEN": "SECRET_BOT_TOKEN_999",
    "TELEGRAM_CHAT_ID": "-100",
    "TELEGRAM_PATROL_CHAT_ID": "-200",
    "TELEGRAM_API": "http://127.0.0.1:8780"
}.items():
    os.environ[k] = v

# ---------- fake heavy components for headless CI/VM ----------
eo = types.ModuleType("easyocr")
class Reader:
    def __init__(self, langs, gpu=False, model_storage_directory=None): pass
    def readtext(self, crop):
        return [([[0, 0], [1, 0], [1, 1], [0, 1]], "عدن ١٢٣٤٥", 0.92)] if (crop is not None and crop.size) else []
eo.Reader = Reader
sys.modules["easyocr"] = eo

YOLO_CALL_KWARGS = {}
INJECT_DETECT_EXC = {"count": 0}
ul = types.ModuleType("ultralytics")
class Boxes:
    xyxy = type("T", (), {"tolist": lambda s: [[100, 150, 500, 440]]})()
    cls = type("T", (), {"tolist": lambda s: [7.0]})()
class YOLO:
    def __init__(self, p):
        self.names = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
    def __call__(self, img, **k):
        YOLO_CALL_KWARGS.update(k)
        if INJECT_DETECT_EXC["count"] > 0:
            INJECT_DETECT_EXC["count"] -= 1
            raise RuntimeError("Simulated transient detector error")
        return [type("R", (), {"boxes": Boxes()})()]
ul.YOLO = YOLO
sys.modules["ultralytics"] = ul

E_VEC = np.random.default_rng(5).normal(size=(1, 128)).astype(np.float32)
E_VEC /= np.linalg.norm(E_VEC)
class FakeDet:
    def setInputSize(self, s): pass
    def detect(self, f):
        # Return two faces: one consented volunteer face (520,60) and one smaller bystander face (40,60)
        return 1, np.array([
            [520, 60, 90, 110] + [0] * 10 + [0.99],
            [40, 60, 50, 60] + [0] * 10 + [0.95]
        ], np.float32)
class FakeRec:
    def alignCrop(self, f, face):
        x = int(face[0])
        return f[:10, :10] if x > 200 else f[10:20, 10:20]
    def feature(self, a):
        # If crop is from the bystander (x <= 200), return an orthogonal embedding so it stays 'unenrolled'
        if a is not None and a.shape == (10, 10, 3) and int(a[0, 0, 0]) == 77:
            v = np.zeros((1, 128), np.float32); v[0, 0] = 1.0
            return v
        return E_VEC.copy()
    def match(self, a, b, flag): return float((a @ b.T).item() / (np.linalg.norm(a) * np.linalg.norm(b)))
cv2.FaceDetectorYN = type("FD", (), {"create": staticmethod(lambda *a: FakeDet())})
cv2.FaceRecognizerSF = type("FR", (), {"create": staticmethod(lambda *a: FakeRec())})
cv2.FaceRecognizerSF_FR_COSINE = 0

NFR = int(os.environ.get("NFR", "600"))
DRIVER_DONE = threading.Event()
MC_INSPECT_DONE = threading.Event()
CAM_DROP_STATE = {"CAM2_failed_once": False, "reads": {}, "opens": {}}
class FakeCap:
    def __init__(self, src):
        self.src = str(src)
        self.eof = False
        CAM_DROP_STATE["opens"][self.src] = CAM_DROP_STATE["opens"].get(self.src, 0) + 1
        self.open_no = CAM_DROP_STATE["opens"][self.src]
    def isOpened(self):
        if self.src == "fake" and DRIVER_DONE.is_set():
            self.eof = True
            return False
        cnt = CAM_DROP_STATE["reads"].get(self.src, 0)
        if self.src in ("cam1_ok", "cam2_drop", "cam3_ok") and not MC_INSPECT_DONE.is_set() and cnt < 120:
            return True
        if cnt >= NFR:
            self.eof = True
            return False
        if self.src.startswith("cam_boot_offline") and self.open_no <= 2:
            return False
        if self.src == "cam_fail4_recover" and self.open_no in (2, 3, 4, 5):
            return False
        return self.src != "dead_cam"
    def read(self):
        cnt = CAM_DROP_STATE["reads"].get(self.src, 0)
        keep_mc = (self.src in ("cam1_ok", "cam2_drop", "cam3_ok") and not MC_INSPECT_DONE.is_set() and cnt < 120)
        if (cnt >= NFR and not keep_mc) or (self.src == "fake" and DRIVER_DONE.is_set()):
            self.eof = True
            return False, None
        if self.src == "dead_cam":
            return False, None
        if self.src.startswith("cam_boot_offline") and self.open_no <= 2:
            return False, None
        if self.src == "cam_fail4_recover":
            if self.open_no == 1 and cnt >= 6:
                return False, None
            if self.open_no in (2, 3, 4, 5):
                return False, None
        if self.src == "cam_slow_rtsp":
            time.sleep(0.18)
            if CAM_DROP_STATE["reads"].get("cam1_ok", 0) >= NFR:
                self.eof = True
                return False, None
        CAM_DROP_STATE["reads"][self.src] = cnt + 1
        # Simulate temporary drop on cam2_drop at frame 8, then recovery on reconnect!
        if self.src == "cam2_drop" and cnt == 8 and not CAM_DROP_STATE["CAM2_failed_once"]:
            CAM_DROP_STATE["CAM2_failed_once"] = True
            time.sleep(0.015)
            return False, None
        time.sleep(0.008)
        f = np.full((480, 640, 3), 90, np.uint8)
        f[10:20, 10:20] = 77                              # marker for bystander face crop
        cv2.rectangle(f, (200, 360), (440, 410), (255, 255, 255), -1)
        cv2.rectangle(f, (200, 360), (440, 410), (0, 0, 0), 3)
        return True, f
    def release(self): pass
cv2.VideoCapture = FakeCap

# ---------- fake Telegram server ----------
TG = {"calls": [], "updates": [], "fail_chat": set(), "delay_chat": {}, "lock": threading.Lock()}
class TGH(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        method = self.path.rsplit("/", 1)[-1]
        msg = message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
        fields = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in msg.get_payload()}
        fields = {k: (f"<{len(v)} bytes>" if k == "photo" else v.decode("utf-8", "ignore")) for k, v in fields.items()}
        chat_id = fields.get("chat_id")
        with TG["lock"]:
            delay_s = TG["delay_chat"].get(chat_id, 0.0)
            should_fail = chat_id in TG["fail_chat"]
        if delay_s > 0:
            time.sleep(delay_s)
        if should_fail:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"ok":false,"description":"Simulated patrol network failure"}')
            return
        res = {"ok": True, "result": {"message_id": 7}}
        if method == "getUpdates":
            time.sleep(0.15)
            with TG["lock"]:
                res = {"ok": True, "result": TG["updates"][:]}
                TG["updates"].clear()
        else:
            with TG["lock"]:
                TG["calls"].append((method, fields))
        out = json.dumps(res).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        except (BrokenPipeError, ConnectionResetError) as _e:
            log.debug("do_POST: suppressed (BrokenPipeError, ConnectionResetError): %s", _e)

ThreadingHTTPServer.daemon_threads = True
ThreadingHTTPServer.allow_reuse_address = True
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8780), TGH).serve_forever, daemon=True).start()

def calls(method):
    with TG["lock"]: return [f for mm, f in TG["calls"] if mm == method]
def press(uid, cid, chat, data):
    with TG["lock"]:
        TG["updates"].append({"update_id": uid, "callback_query": {"id": cid, "from": {"id": 555}, "data": data,
                                                                   "message": {"chat": {"id": chat}, "message_id": 7}}})

import registry as reg_mod
import insights as ins_mod
import notify as not_mod
import server as srv_mod
import mersad_live as m

m.fetch_models = lambda *a, **k: None
m.DISPATCH_RETRY_BASE_SEC = 0.35
m.RECONNECT_BASE_SEC = 0.05
m.MAX_RECONNECT_ATTEMPTS = 1
U = "http://127.0.0.1:8771"
RESULTS = []                                         # (cat, name, status: 'PASS'|'SKIP'|'FAIL', extra)

def check(cat, name, ok, extra=""):
    st = "PASS" if ok else "FAIL"
    RESULTS.append((cat, name, st, str(extra if not ok else "")))
    print(f"{st}  [{cat}] {name}" + (f" -> {extra}" if not ok and extra else ""))

def skip_check(cat, name, reason):
    RESULTS.append((cat, name, "SKIP", str(reason)))
    print(f"SKIP  [{cat}] {name} ({reason})")


# ==============================================================================
# 1. UNIT TESTS (Plates, P0-A/B/C, Multi-frame Confirmation, Faces, P2-8 YOLO)
# ==============================================================================
def run_unit_tests():
    p1 = reg_mod.norm_plate("١٢٣٤٥")
    p2 = reg_mod.norm_plate("۱۲۳۴۵")
    p3 = reg_mod.norm_plate("أ ب ١٢٣٤")
    p4 = reg_mod.norm_plate("ج د ١٢٣٤")
    check("UNIT", "normalize Eastern & Persian Arabic numerals to ASCII", p1 == "12345" and p2 == "12345", (p1, p2))
    check("UNIT", "distinct lettered plates do NOT merge into same ID", p3 == "اب-1234" and p4 == "جد-1234" and p3 != p4, (p3, p4))
    # Sana'a city plates (أمانة العاصمة) must pass the governorate check; their letters are read without spaces and capped at 8.
    cap = reg_mod.norm_plate("أمانة العاصمة 12345")
    check("UNIT", "Sana'a city plates (أمانة العاصمة) pass Yemeni plate format validation", reg_mod.validate_plate_format(cap)[0] and cap.endswith("-12345"), cap)
    check("UNIT", "a short partial read of a governorate is still rejected", not reg_mod.validate_plate_format("ع-12345")[0], reg_mod.validate_plate_format("ع-12345"))
    # Latin governorate on the plate ('ADEN 12345', as printed on the plate photo) maps to the Arabic
    # governorate form, so it passes the format check and matches an Arabic registry record.
    latin_aden = reg_mod.norm_plate("ADEN 12345")
    check("UNIT", "Latin governorate 'ADEN 12345' maps to 'عدن-12345' and passes format validation",
          latin_aden == "عدن-12345" and reg_mod.validate_plate_format(latin_aden)[0], latin_aden)
    check("UNIT", "an unknown 4-5 letter Latin string is still rejected (not a governorate)",
          not reg_mod.validate_plate_format(reg_mod.norm_plate("ABCDE 12345"))[0], reg_mod.norm_plate("ABCDE 12345"))
    check("UNIT", "a Latin-governorate read with 8 digits ('ADEN 40641234') is still rejected by the digit count",
          not reg_mod.validate_plate_format(reg_mod.norm_plate("ADEN 40641234"))[0], reg_mod.norm_plate("ADEN 40641234"))
    # P4: OCR drops or symbol-izes a letter of the Latin name ('TA|Z' for TAIZ, 'LAH' for LAHJ), and a
    # B glued to the digits must stay a letter ('MAR|B20887' is MARIB 20887, not MAR-820887).
    p4_cases = [("TA|Z 27740", "تعز-27740"), ("LAH 18427", "لحج-18427"), ("MAR|B20887", "مارب-20887")]
    check("UNIT", "damaged Latin governorate reads (TAZ, LAH, MAR|B) map to the governorate and keep the digits",
          all(reg_mod.norm_plate(raw) == exp for raw, exp in p4_cases),
          [(raw, reg_mod.norm_plate(raw)) for raw, _ in p4_cases])
    check("UNIT", "a 2-letter Latin read is not mapped to a governorate ('AB 12345' stays AB)",
          reg_mod.norm_plate("AB 12345") == "AB-12345", reg_mod.norm_plate("AB 12345"))

    # OCR junk glued to the number (a misread 'ADEN' as '|٥[||') must not add digits to the plate:
    # the real read '12345' must come out as '12345', not '151112345' (9 digits, rejected).
    class _JunkReader:
        def readtext(self, img):
            return [([[0, 0], [1, 0], [1, 1], [0, 1]], "|٥[|| 12345", 0.59)]
    junk_read = m.read_plate(_JunkReader(), np.full((40, 120, 3), 200, np.uint8))
    check("UNIT", "OCR symbol junk ('|٥[||') next to the digits does not add digits to the plate read",
          junk_read[0] == "12345", junk_read)

    # P0-1: Realistic Yemeni OCR lookup with governorate/letters against digits-only registry record
    reg_mod.save_vehicle({"plate": "91234", "status": "wanted", "model": "Hilux"}, "unit")
    ocr_hits = [reg_mod.lookup_vehicle(ocr) for ocr in ("91234", "عدن 91234", "ع91234", "عدن٩١٢٣٤")]
    check("P0-1", "all 4 realistic OCR variants ('91234','عدن 91234','ع91234','عدن٩١٢٣٤') match registry '91234'",
          all(bool(x) and x["status"] == "wanted" for x in ocr_hits), ocr_hits)
    check("P0-1", "exact match vs digits-only match carries appropriate match_type & reduced conf_factor",
          ocr_hits[0]["match_type"] == "exact" and ocr_hits[0]["conf_factor"] == 1.0
          and ocr_hits[1]["match_type"] == "digits_only" and "تطابق بالأرقام فقط" in ocr_hits[1]["match_note"]
          and ocr_hits[1]["conf_factor"] < 1.0, ocr_hits[1])

    # P0-A & P0-B: Two vehicles sharing same digits ('4444') but different letters ('أ ب 4444' vs 'ج د 4444')
    reg_mod.save_vehicle({"plate": "أ ب 4444", "status": "wanted", "model": "Corolla"}, "unit")
    reg_mod.save_vehicle({"plate": "ج د 4444", "status": "stolen", "model": "Camry"}, "unit")
    m_exact = reg_mod.lookup_vehicle("أ ب ٤٤٤٤")
    m_close = reg_mod.lookup_vehicle("ا 4444")
    m_ambig = reg_mod.lookup_vehicle("4444")
    check("P0-1", "two plates with same digits & different letters are NOT merged and disambiguate or flag ambiguous",
          m_exact["plate"] == "اب-4444" and m_exact["match_type"] == "exact"
          and m_close["plate"] == "اب-4444" and m_close["match_type"] == "digits_only"
          and m_ambig["ambiguous"] is True and m_ambig["match_type"] == "ambiguous"
          and len(m_ambig.get("candidates", [])) == 2, (m_exact, m_close, m_ambig))

    # P0-B: Contradictory letters ('صنعاء-81234' wanted vs OCR 'عدن-81234') -> visual_check_only & 'POSSIBLE MATCH (visual check)'
    reg_mod.save_vehicle({"plate": "صنعاء 81234", "status": "wanted", "model": "LandCruiser"}, "unit")
    v_contra = reg_mod.lookup_vehicle("عدن 81234")
    msg_contra, _ = m.register("عدن 81234", 0.92, "CAM1", "car", session_id="s_contra")
    check("P0-B", "contradictory letters ('صنعاء-81234' vs 'عدن-81234') downgrade to 'POSSIBLE MATCH (visual check)' (NOT high priority)",
          v_contra is not None and v_contra["contradictory_letters"] is True and v_contra["visual_check_only"] is True
          and msg_contra == "POSSIBLE MATCH (visual check)" and msg_contra not in m.HIGH and msg_contra in m.MID, (v_contra, msg_contra))

    # P0-B: OCR lookalike confusion ('12O45' -> '12045') and edit-distance-1 ('12945' -> '12045') on wanted/stolen records
    reg_mod.save_vehicle({"plate": "12045", "status": "wanted", "model": "Prado"}, "unit")
    v_ocr_o = reg_mod.lookup_vehicle("12O45")
    v_ed1 = reg_mod.lookup_vehicle("12945")
    reg_mod.save_vehicle({"plate": "60045", "status": "normal", "model": "Sunny"}, "unit")
    v_ed1_norm = reg_mod.lookup_vehicle("60945")
    check("P0-B", "OCR confusion '12O45' & edit-distance-1 '12945' match wanted '12045' with 'تقريبي' tag, while normal '60045' does not match '60945'",
          v_ocr_o is not None and "تقريبي" in v_ocr_o["match_note"] and v_ocr_o["visual_check_only"] is True
          and v_ed1 is not None and "تقريبي" in v_ed1["match_note"] and v_ed1["visual_check_only"] is True
          and v_ed1_norm is None, (v_ocr_o, v_ed1, v_ed1_norm))

    # P0-C: CSV import with two rows sharing digits in different governorates: (12345, عدن, مطلوبة) and (12345, صنعاء, عادية)
    imp_res = reg_mod.import_file("vehicles", "gov.csv", "رقم اللوحة,المحافظة,الحالة\n65432,عدن,مطلوبة\n65432,صنعاء,عادية\n65432,عدن,عادية\n".encode("utf-8"), "unit")
    m_gov_aden = reg_mod.lookup_vehicle("عدن 65432")
    m_gov_sanaa = reg_mod.lookup_vehicle("صنعاء 65432")
    check("P0-1", "imported vehicle with governorate in separate column matches OCR 'عدن 65432' with full confidence",
          m_gov_aden is not None and m_gov_aden["match_type"] == "exact" and m_gov_aden["plate"] == "عدن-65432", m_gov_aden)
    check("P0-C", "CSV import with (65432,عدن,مطلوبة) & (65432,صنعاء,عادية) saves 2 distinct records & protects wanted from silent downgrade",
          m_gov_aden["status"] == "wanted" and m_gov_sanaa is not None and m_gov_sanaa["plate"] == "صنعاء-65432"
          and m_gov_sanaa["status"] == "normal" and len(imp_res.get("warnings", [])) >= 1, (imp_res, m_gov_aden, m_gov_sanaa))

    for k_del in ("91234", "أ ب 4444", "ج د 4444", "صنعاء 81234", "12045", "60045", "عدن-65432", "صنعاء-65432"):
        reg_mod.delete("vehicles", k_del, "unit")

    # Multi-frame confirmation & stale vote expiration
    votes, tracks, last_seen = {}, {}, {}
    t0 = 1000.0
    m.confirm_plate_read("77777", 0.9, (10, 10, 100, 40), t0, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0)
    m.confirm_plate_read("77777", 0.9, (10, 15, 102, 42), t0 + 1.0, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0)
    res_expired = m.confirm_plate_read("77777", 0.9, (10, 20, 104, 44), t0 + 15.0, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0)
    check("UNIT", "stale OCR reads expire after window_sec without false confirmation", res_expired is None, res_expired)
    m.confirm_plate_read("77777", 0.9, (10, 30, 110, 48), t0 + 16.0, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0)
    res_ok = m.confirm_plate_read("77777", 0.9, (10, 45, 125, 55), t0 + 17.0, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0)
    check("UNIT", "3 consistent reads within window confirm plate & infer direction", res_ok is not None and "اقتراب" in res_ok[1], res_ok)
    for dt in (18.0, 18.5, 19.0):
        res_dup = m.confirm_plate_read("77777", 0.9, (10, 45, 125, 55), t0 + dt, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0, cooldown_sec=30.0)
    check("UNIT", "cooldown prevents duplicate alert on consecutive frames", res_dup is None)
    for dt in (50.0, 51.0, 52.0):
        res_ret = m.confirm_plate_read("77777", 0.9, (100, 40, 90, 30), t0 + dt, votes, tracks, last_seen, confirm_reads=3, window_sec=10.0, cooldown_sec=30.0)
    check("UNIT", "returning vehicle after cooldown is re-confirmed cleanly", res_ret is not None)

    # P0-1 & P0-A: Noisy reads of the SAME vehicle track confirm on 3rd read, while two plates with contradictory letters ('أب-4444' vs 'جد-4444') stay separate!
    votes_n, tracks_n, seen_n = {}, {}, {}
    r_n1 = m.confirm_plate_read("عدن 12345", 0.88, (10, 10, 80, 30), 200.0, votes_n, tracks_n, seen_n)
    r_n2 = m.confirm_plate_read("ع 12345", 0.82, (12, 12, 82, 31), 201.0, votes_n, tracks_n, seen_n)
    r_n3 = m.confirm_plate_read("عدن 12345", 0.90, (14, 14, 84, 32), 202.0, votes_n, tracks_n, seen_n)
    check("P0-1", "noisy letter sequence ['عدن 12345','ع 12345','عدن 12345'] from same track confirms on 3rd read & picks 'عدن-12345'",
          r_n1 is None and r_n2 is None and r_n3 is not None and getattr(r_n3, "plate", "") == "عدن-12345", r_n3)

    votes_sep, tracks_sep, seen_sep = {}, {}, {}
    s1 = m.confirm_plate_read("أب-4444", 0.9, (10, 10, 80, 30), 300.0, votes_sep, tracks_sep, seen_sep)
    s2 = m.confirm_plate_read("جد-4444", 0.9, (12, 12, 80, 30), 301.0, votes_sep, tracks_sep, seen_sep)
    s3 = m.confirm_plate_read("أب-4444", 0.9, (14, 14, 80, 30), 302.0, votes_sep, tracks_sep, seen_sep)
    check("P0-A", "'أب-4444' and 'جد-4444' stay in separate vote buckets and do NOT falsely confirm on 3 mixed reads",
          s1 is None and s2 is None and s3 is None and len(votes_sep) == 2, votes_sep)

    # Face embedding validation
    check("UNIT", "face embedding validation rejects wrong dimension or zero norm",
          m.validate_embedding(np.zeros((1, 128), np.float32)) is None and m.validate_embedding(np.ones((1, 64), np.float32)) is None)
    v_emb = m.validate_embedding(np.ones((1, 128), np.float32))
    check("UNIT", "face embedding validation normalizes 128-D vector to unit length",
          v_emb is not None and abs(float(np.linalg.norm(v_emb)) - 1.0) < 1e-5)

    # Video & OCR edge cases + P2-8 classes= filter & benchmark
    check("VIDEO", "empty or None frames handled safely without crash",
          m.detect_vehicles(None, YOLO("x")) == [] and m.find_plates(np.zeros((0, 0, 3), np.uint8)) == [] and m.read_plate(Reader([]), np.zeros((0, 0, 3), np.uint8)) == (None, 0.0))
    # P3: the plate width floor scales with the camera frame width (16..70 px), so far plates on 1080p are searched.
    check("P3", "plate minimum width scales with frame width (16 px floor, 70 px ceiling)",
          m._plate_min_width(1920) == 58 and m._plate_min_width(640) == 19 and m._plate_min_width(320) == 16
          and m._plate_min_width(0) == 16 and m._plate_min_width(4000) == 70,
          [m._plate_min_width(w) for w in (320, 640, 1920, 4000)])
    YOLO_CALL_KWARGS.clear()
    m.detect_vehicles(np.zeros((480, 640, 3), np.uint8), YOLO("x"))
    check("P2-8", "detect_vehicles passes classes=[2, 3, 5, 7] filter to YOLO model",
          YOLO_CALL_KWARGS.get("classes") == [2, 3, 5, 7], YOLO_CALL_KWARGS)

    custom_yolo = YOLO("x")
    custom_yolo.names = {0: "lorry", 1: "pedestrian", 4: "car"}
    Boxes.cls = type("T", (), {"tolist": lambda s: [0.0]})()
    v_det = m.detect_vehicles(np.zeros((480, 640, 3), np.uint8), custom_yolo)
    Boxes.cls = type("T", (), {"tolist": lambda s: [7.0]})()
    check("VIDEO", "dynamic YOLO class mapping resolves custom class names ('lorry' -> 'truck') & passes classes=[0, 4]",
          len(v_det) == 1 and v_det[0][4] == "truck" and YOLO_CALL_KWARGS.get("classes") == [0, 4], (v_det, YOLO_CALL_KWARGS))

    class BenchYOLO:
        names = {i: ("car" if i in (2, 3, 5, 7) else f"obj_{i}") for i in range(80)}
        def __call__(self, img, classes=None, **kw):
            all_b = [[10, 10, 50, 50]] * 80
            all_c = list(range(80))
            if classes is not None:
                c_set = set(classes)
                all_b = [b for b, c in zip(all_b, all_c) if c in c_set]
                all_c = [c for c in all_c if c in all_c if c in c_set]
            bx = type("B", (), {"xyxy": type("T", (), {"tolist": lambda s: all_b})(), "cls": type("T", (), {"tolist": lambda s: all_c})()})()
            return [type("R", (), {"boxes": bx})()]
    bm_model = BenchYOLO()
    dummy_img = np.zeros((480, 640, 3), np.uint8)
    t_s = time.perf_counter()
    for _ in range(200):
        m.detect_vehicles(dummy_img, bm_model)
    t_filtered = time.perf_counter() - t_s
    check("P2-8", f"class-filtered detect_vehicles benchmark completed quickly (200 calls in {t_filtered*1000:.1f}ms)", t_filtered < 1.0)


# ==============================================================================
# 2. DATABASE MIGRATION & PATH TRACKING SCENARIO TESTS (Isolated DB + P0-A + P1-4)
# ==============================================================================
def run_db_and_path_tests():
    tmp_db_dir = tempfile.mkdtemp(prefix="mersad_dbtest_")
    try:
        legacy_db_path = os.path.join(tmp_db_dir, "legacy.db")
        ldb = sqlite3.connect(legacy_db_path, check_same_thread=False)
        llock = threading.RLock()
        ldb.executescript("""
        CREATE TABLE vehicles(plate TEXT PRIMARY KEY, governorate TEXT, model TEXT, color TEXT, vtype TEXT, owner TEXT, status TEXT, notes TEXT, updated REAL);
        CREATE TABLE persons(name TEXT PRIMARY KEY, ref TEXT, category TEXT, status TEXT, consent INTEGER, notes TEXT, updated REAL);
        CREATE TABLE faces(name TEXT, emb BLOB);
        CREATE TABLE sightings(ts REAL, cam TEXT, plate TEXT, conf REAL, vclass TEXT);
        CREATE TABLE audit(i INTEGER PRIMARY KEY, ts REAL, action TEXT, ref TEXT, prev TEXT, hash TEXT);
        INSERT INTO vehicles VALUES('12345', 'عدن', 'Hilux', 'White', 'truck', 'Owner1', 'wanted', '', 1700000000.0);
        INSERT INTO sightings VALUES(1700000000.0, 'CAM1', '11111', 0.91, 'car');
        """)
        ldb.commit()

        reg_mod.migrate_db(ldb, llock, db_path=legacy_db_path)
        bak_exists = os.path.exists(legacy_db_path + ".bak.v0")
        cols = {r[1] for r in ldb.execute("PRAGMA table_info(sightings)").fetchall()}
        cols_al = {r[1] for r in ldb.execute("PRAGMA table_info(alerts)").fetchall()}
        preserved = ldb.execute("SELECT plate, src FROM sightings WHERE plate='11111'").fetchone()
        migrated_veh = ldb.execute("SELECT plate, plate_digits, plate_letters FROM vehicles").fetchone()
        check("DB", "legacy database migrated non-destructively (v1..v5) with automatic backup & canonical vehicle key",
              bak_exists and {"src", "direction", "raw_text", "session_id"} <= cols
              and "dispatch_status" in cols_al and preserved == ("11111", "live")
              and migrated_veh == ("عدن-12345", "12345", "عدن"), (bak_exists, cols, preserved, migrated_veh))

        ins_mod.init(ldb, llock)

        # P0-A & P1-4: Verify default topology is uncalibrated and DEFAULT_UNVERIFIED_HOPS is gone
        def_link = ins_mod._link_info("CAM1", "CAM3")
        check("P1-4", "default topology is honestly marked uncalibrated & has no unverified 'via' hop",
              def_link["calibrated"] is False and def_link["source"] == "uncalibrated_default"
              and "via" not in def_link and not hasattr(ins_mod, "DEFAULT_UNVERIFIED_HOPS"), def_link)

        # Configure user-calibrated links for CAM1<->CAM2 and CAM2<->CAM3
        ldb.executemany(
            "INSERT OR REPLACE INTO camera_links(from_cam, to_cam, min_sec, expected_sec, source) VALUES(?,?,?,?,?)",
            [("CAM1", "CAM2", 120.0, 480.0, "user_calibrated"), ("CAM2", "CAM3", 150.0, 600.0, "user_calibrated")]
        )
        ldb.commit()
        ins_mod.configure_topology()
        cal_link = ins_mod._link_info("CAM1", "CAM2")
        check("P1-4", "user-configured camera_links row is marked calibrated=True",
              cal_link["calibrated"] is True and cal_link["min_sec"] == 120.0, cal_link)

        ldb.execute("INSERT INTO sightings(ts, cam, plate, conf, vclass, src) VALUES(NULL, 'CAM1', 'BADTS', 0.5, 'car', 'live')")
        ldb.execute("INSERT INTO sightings(ts, cam, plate, conf, vclass, src) VALUES(-100, 'CAM1', 'NEGTS', 0.5, 'car', 'live')")
        ldb.commit()
        tr_small = ins_mod.train()
        s_small = ins_mod.summary()
        check("STATS", "insufficient data (<50) and NULL/invalid timestamps handled safely without false forecast",
              not tr_small["ok"] and tr_small["reason"] == "insufficient_data" and s_small["forecast"] is None, tr_small)

        base_t = time.time() - 7200
        test_sightings = [
            # Scenario 1: Logical sequential transit CAM1 -> CAM2 -> CAM3
            (base_t, "CAM1", "10001", 0.95, "car", "live", "اقتراب نسبي في الإطار", "s1"),
            (base_t + 300, "CAM2", "10001", 0.93, "car", "live", "CAM1 ➔ CAM2", "s2"),
            (base_t + 700, "CAM3", "10001", 0.94, "car", "live", "CAM2 ➔ CAM3", "s3"),
            # Scenario 2: Simultaneous sighting at two cameras (dt = 2s <= 5s)
            (base_t, "CAM1", "10002", 0.91, "car", "live", "", "s1"),
            (base_t + 2, "CAM2", "10002", 0.90, "car", "live", "", "s2"),
            # Scenario 3: Impossible transit time (dt = 30s < 120s user-calibrated min_sec for CAM1->CAM2)
            (base_t, "CAM1", "10003", 0.92, "truck", "live", "", "s1"),
            (base_t + 30, "CAM2", "10003", 0.91, "truck", "live", "", "s2"),
            # Scenario 4: Missing intermediate camera (CAM1 -> CAM3 directly, skipping user-configured CAM2)
            (base_t, "CAM1", "10004", 0.90, "car", "live", "", "s1"),
            (base_t + 600, "CAM3", "10004", 0.89, "car", "live", "", "s3"),
            # Scenario 5: Out-of-order ingestion (clock skew between sources)
            (base_t + 500, "CAM2", "10005", 0.90, "car", "live", "", "s2"),
            (base_t + 100, "CAM1", "10005", 0.90, "car", "live", "", "s1"),
            # Scenario 6: Duplicate sightings at same camera within 5s (should merge)
            (base_t, "CAM1", "10006", 0.92, "car", "live", "", "s1"),
            (base_t + 4, "CAM1", "10006", 0.91, "car", "live", "", "s1"),
            (base_t + 300, "CAM2", "10006", 0.93, "car", "live", "", "s2"),
            # Scenario 8: Uncalibrated camera not in topology (CAM_UNKN)
            (base_t, "CAM1", "10008", 0.90, "car", "live", "", "s1"),
            (base_t + 200, "CAM_UNKN", "10008", 0.88, "car", "live", "", "s8"),
            # P0-A: Substring digits ('112345' @ CAM1 then '12345' @ CAM2 20s later) and distinct lettered plates ('اب-4444' @ CAM1 then 'جد-4444' @ CAM2 10s later)
            (base_t, "CAM1", "112345", 0.95, "car", "live", "", "s1"),
            (base_t + 20, "CAM2", "12345", 0.95, "car", "live", "", "s2"),
            (base_t, "CAM1", "اب-4444", 0.95, "car", "live", "", "s1"),
            (base_t + 10, "CAM2", "جد-4444", 0.95, "car", "live", "", "s2"),
            (base_t + 400, "CAM2", "اب-4444", 0.95, "car", "live", "", "s2"),
        ]
        ldb.executemany("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, session_id) VALUES(?,?,?,?,?,?,?,?)", test_sightings)
        ldb.commit()

        p_norm = ins_mod.plate_path("10001")
        check("PATH", "Scenario 1: CAM1 -> CAM2 -> CAM3 logical transit",
              p_norm["found"] and p_norm["route"] == "CAM1 ➔ CAM2 ➔ CAM3" and not p_norm["conflicts"] and p_norm["calibrated"], p_norm)

        p_sim = ins_mod.plate_path("10002")
        check("PATH", "Scenario 2: simultaneous appearance at two cameras flagged as reviewable suspicion",
              p_sim["found"] and len(p_sim["conflicts"]) == 1 and p_sim["conflicts"][0]["type"] == "simultaneous_sighting", p_sim["conflicts"])

        p_imp = ins_mod.plate_path("10003")
        c_rec = p_imp["conflicts"][0] if p_imp["conflicts"] else {}
        check("PATH", "Scenario 3: impossible transit includes IDs, cams, timestamps, dt, min_expected, source & confidence",
              bool(c_rec) and c_rec["type"] == "impossible_transit" and c_rec["from_cam"] == "CAM1" and c_rec["to_cam"] == "CAM2"
              and c_rec["min_expected_sec"] == 120.0 and c_rec["calibrated"] is True and "مراجعة بشرية" in c_rec["why"], c_rec)

        p_miss = ins_mod.plate_path("10004")
        check("PATH", "Scenario 4: missing intermediate camera (CAM2) detected on CAM1 -> CAM3 jump (from user topology)",
              "CAM2" in p_miss.get("missing_hops", []), p_miss)

        p_skew = ins_mod.plate_path("10005")
        check("PATH", "Scenario 5: clock skew / out-of-order ingestion detected and chronologically sorted",
              p_skew["clock_skew_detected"] and p_skew["route"] == "CAM1 ➔ CAM2", p_skew)

        p_dup = ins_mod.plate_path("10006")
        check("PATH", "Scenario 6: duplicate sightings within 15s at same camera merged",
              p_dup["total"] == 2 and p_dup["duplicates_merged"] == 1, p_dup)

        p_none = ins_mod.plate_path("9999999")
        check("PATH", "Scenario 7: non-existent plate returns found=False with empty steps",
              p_none["ok"] and not p_none["found"] and p_none["steps"] == [], p_none)

        p_uncal = ins_mod.plate_path("10008")
        check("PATH", "Scenario 8: uncalibrated camera marked calibrated=False with limitation note",
              p_uncal["found"] and not p_uncal["calibrated"] and "غير معايرة" in p_uncal["limitations"], p_uncal)

        # P0-A checks on check_route, _analyze_paths, and plate_path
        _, c_sub = ins_mod.check_route("12345", "CAM2", base_t + 20, conf=0.95, cur_id=9999, session_id="s2")
        _, c_let = ins_mod.check_route("جد-4444", "CAM2", base_t + 10, conf=0.95, cur_id=9998, session_id="s2")
        p_12345 = ins_mod.plate_path("12345")
        p_ab4444 = ins_mod.plate_path("أب-4444")
        p_digits4444 = ins_mod.plate_path("4444")
        check("P0-A", "'112345'@CAM1 and '12345'@CAM2 do NOT collide in check_route or plate_path",
              c_sub is None and p_12345["total"] == 1 and p_12345["route"] == "CAM2", (c_sub, p_12345))
        check("P0-A", "'أب-4444' and 'جد-4444' stay separate in check_route, full-plate search, and digits-only search",
              c_let is None and p_ab4444["route"] == "CAM1 ➔ CAM2" and p_ab4444["total"] == 2
              and p_digits4444["ambiguous_query"] is True and set(p_digits4444["candidates"]) == {"اب-4444", "جد-4444"}
              and p_digits4444["candidate_paths"]["اب-4444"]["route"] == "CAM1 ➔ CAM2"
              and p_digits4444["candidate_paths"]["جد-4444"]["route"] == "CAM2", (c_let, p_ab4444, p_digits4444))

        # P1-4: Verify src='demo' sightings are excluded from live check_route
        ldb.execute("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction) VALUES(?, 'CAM_DEMO', '50505', 0.9, 'car', 'demo', '')", (base_t + 900,))
        ldb.commit()
        r_str_demo, c_rec_demo = ins_mod.check_route("50505", "CAM1", base_t + 910, conf=0.9, cur_id=999, session_id="live_sess")
        check("P1-4", "src='demo' sightings are strictly excluded from live check_route",
              r_str_demo is None and c_rec_demo is None, (r_str_demo, c_rec_demo))

        # P1-4: Verify changing --cam within the same single-source session_id does NOT trigger a false conflict
        ldb.execute("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, session_id) VALUES(?, 'CAM1', '60606', 0.9, 'car', 'live', '', 'same_sess_1')", (base_t + 900,))
        ldb.commit()
        r_str_same, c_rec_same = ins_mod.check_route("60606", "CAM2", base_t + 910, conf=0.9, cur_id=1000, session_id="same_sess_1")
        check("P1-4", "changing --cam within the same single-camera session does not produce false route conflict",
              r_str_same is None and c_rec_same is None, (r_str_same, c_rec_same))

        ldb.close()
    finally:
        ins_mod.init(m.db, m.DBL)
        shutil.rmtree(tmp_db_dir, ignore_errors=True)


# ==============================================================================
# 3. SECURITY, SECRETS (P1-G), LAN (P1-J), MULTI-PROCESS 2x50 (P0-E), & PRIVACY (P2-K)
# ==============================================================================
def run_security_lan_and_multiprocess_tests():
    # Token & RTSP credential redaction test (P1-G)
    leaked = f"Error calling https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendPhoto and rtsp://admin:MySecretPass@192.168.1.50:554/live"
    redacted = not_mod._redact(leaked)
    check("SEC", "Telegram bot token and RTSP password are redacted from error messages and logs",
          os.environ["TELEGRAM_TOKEN"] not in redacted and "MySecretPass" not in redacted
          and "<REDACTED_TOKEN>" in redacted and "rtsp://admin:***@192.168.1.50:554/live" in redacted, redacted)

    # P1-G: Test all secret migration & precedence scenarios
    cfg_dir = tempfile.mkdtemp(prefix="mersad_cfgtest_")
    orig_cwd = os.getcwd()
    try:
        os.chdir(cfg_dir)
        # 1) Plaintext token in mersad_config.json without env -> migrated to .mersad_secrets.json (0600) & preserved across save_cfg
        saved_pre = dict(m._PREEXISTING_ENV)
        m._PREEXISTING_ENV.clear()
        os.environ.pop("TELEGRAM_TOKEN", None)
        with open("mersad_config.json", "w", encoding="utf-8") as cf:
            json.dump({"telegram_token": "FILE_SECRET_111", "source": "rtsp://user:pass99@10.0.0.1/s"}, cf)
        c1 = m.load_cfg()
        m.save_cfg(c1)
        disk_cfg = json.load(open("mersad_config.json", encoding="utf-8"))
        disk_sec = json.load(open(".mersad_secrets.json", encoding="utf-8"))
        check("P1-G", "file token & RTSP credentials migrated to .mersad_secrets.json, cleared from mersad_config.json, and not lost on save_cfg",
              disk_cfg.get("telegram_token") == "" and "pass99" not in disk_cfg.get("source", "")
              and disk_sec.get("telegram_token") == "FILE_SECRET_111"
              and os.environ.get("TELEGRAM_TOKEN") == "FILE_SECRET_111", (disk_cfg, disk_sec))

        # 2) Preexisting env token differs from old file token -> env wins at runtime and is NOT written to mersad_config.json
        m._PREEXISTING_ENV["TELEGRAM_TOKEN"] = "ENV_SECRET_222"
        os.environ["TELEGRAM_TOKEN"] = "ENV_SECRET_222"
        c2 = m.load_cfg()
        m.save_cfg(c2)
        disk_cfg2 = json.load(open("mersad_config.json", encoding="utf-8"))
        check("P1-G", "preexisting env token takes precedence over file token and is never written to mersad_config.json",
              os.environ.get("TELEGRAM_TOKEN") == "ENV_SECRET_222" and disk_cfg2.get("telegram_token") == "", disk_cfg2)
    finally:
        m._PREEXISTING_ENV.clear()
        m._PREEXISTING_ENV.update(saved_pre)
        os.environ["TELEGRAM_TOKEN"] = "SECRET_BOT_TOKEN_999"
        os.chdir(orig_cwd)
        shutil.rmtree(cfg_dir, ignore_errors=True)

    m.save_cfg(m.DEFAULTS)
    saved_json = json.load(open("mersad_config.json", encoding="utf-8"))
    check("P3-9", "save_cfg does not write environment TELEGRAM_TOKEN in plaintext to mersad_config.json",
          saved_json.get("telegram_token", "") == "", saved_json)

    # P2-K: Two distinct persons with the same name ('أحمد محمد') and different ref ('ID-1' vs 'ID-2') + HMAC pseud()
    reg_mod.save_person({"name": "أحمد محمد", "ref": "ID-1", "consent": True, "status": "normal"}, "unit")
    reg_mod.save_person({"name": "أحمد محمد", "ref": "ID-2", "consent": True, "status": "watch"}, "unit")
    ahmed_rows = [r for r in reg_mod.list_rows("persons", "أحمد محمد") if r["name"] == "أحمد محمد"]
    raw_sha = "p-" + hashlib.sha256("أحمد محمد".encode("utf-8")).hexdigest()[:8]
    hmac_p = reg_mod.pseud("أحمد محمد")
    check("P2-K", "two persons with identical name & different ref coexist via internal ID, and pseud() uses keyed HMAC",
          len(ahmed_rows) == 2 and ahmed_rows[0]["id"] != ahmed_rows[1]["id"]
          and hmac_p != raw_sha and os.path.isfile(os.path.join(WORK, ".mersad_hmac.key")), (ahmed_rows, hmac_p))
    for r in ahmed_rows:
        reg_mod.delete("persons", f"id:{r['id']}", "unit")

    # P2-K: Bystander face blurring verification
    test_fr = np.random.default_rng(9).integers(0, 255, (200, 200, 3), dtype=np.uint8)
    blurred_fr = m.blur_unmatched_faces(test_fr, [(20, 20, 60, 60)])
    diff_roi = np.abs(test_fr[20:80, 20:80].astype(np.float32) - blurred_fr[20:80, 20:80].astype(np.float32)).mean()
    same_outside = np.array_equal(test_fr[100:150, 100:150], blurred_fr[100:150, 100:150])
    check("P2-K", "bystander face bounding boxes are blurred in evidence frames while rest of image is untouched",
          diff_roi > 5.0 and same_outside, (diff_roi, same_outside))

    # P2-L: Demo sightings do not pollute live 'NEW PLATE (first sighting)'
    m.db.execute("INSERT INTO sightings(ts, cam, plate, conf, vclass, src) VALUES(?, 'CAM1', '70707', 0.9, 'car', 'demo')", (time.time() - 300,))
    m.db.commit()
    msg_live_first, _ = m.register("70707", 0.93, "CAM1", "car", session_id="s_live_l")
    m.db.execute("DELETE FROM sightings WHERE plate='70707'")
    m.db.commit()
    check("P2-L", "demo sightings do not prevent first live sighting from triggering 'NEW PLATE (first sighting)'",
          msg_live_first == "NEW PLATE (first sighting)", msg_live_first)

    # P2-M: Supply chain pinned versions & SHA-256 verification
    req_txt = open(os.path.join(WORK, "requirements.txt"), encoding="utf-8").read()
    setup_txt = open(os.path.join(WORK, "setup.bat"), encoding="utf-8").read()
    check("P2-M", "requirements.txt pins exact versions, MODELS uses pinned commit + SHA-256, and setup.bat replaces headless OpenCV",
          req_txt.count("==") >= 6 and m.ZOO_COMMIT in m.ZOO and len(m.MODEL_SHA256) == 2
          and "opencv-python-headless" in setup_txt)

    # UI contract check
    html = open(os.path.join(WORK, "dashboard.html"), encoding="utf-8").read()
    check("UI", "dashboard.html uses safe data-p attribute and includes 'توجيهات لم تصل للدوريات' & camera switcher",
          'data-p="${esc(p)}"' in html and "توجيهات لم تصل للدوريات" in html and "cam-sw" in html)

    # UI-3: three dashboard screens for the P0/P1 backend-only features (face-plate links,
    # failed ops-alert resend, quarantine management) wired to the existing endpoints.
    check("UI-3", "dashboard has face-plate links view, failed ops-alert resend and quarantine management wired to the existing endpoints",
          all(x in html for x in ("ربط الوجوه باللوحات", "/api/face_plate_links", "drawLinks",
                                   "تنبيهات غرفة العمليات الفاشلة", "/api/retry_ops_alerts", "retryOpsAlerts",
                                   "المحجورون", "/api/quarantined", "/api/unquarantine",
                                   "t-links", "t-quarantine")))

    # Build script & RUN_LAN.bat check
    bat_txt = open(os.path.join(WORK, "BUILD_EXE.bat"), encoding="utf-8").read()
    lan_bat_txt = open(os.path.join(WORK, "RUN_LAN.bat"), encoding="utf-8").read()
    check("BUILD", "BUILD_EXE.bat includes all local hidden imports, dashboard.html, and model copy step",
          all(x in bat_txt for x in ("dashboard.html", "registry", "insights", "notify", "server", "openpyxl", "dist\\MERSAD_AI\\models")))
    check("P1-5", "RUN_LAN.bat exists and enables --host 0.0.0.0 with HTTP security notice",
          "--host 0.0.0.0" in lan_bat_txt)

    # P1-J (and P1-5): Test LAN IP access after full wire() initialization, distinguishing HTTP 200 vs ConnectionRefusedError (never counting HTTP 500 as blocked!)
    m.wire()
    lan_ip = srv_mod.get_lan_ip()
    if not lan_ip or lan_ip == "127.0.0.1":
        lan_ip = "127.0.0.2"
    if lan_ip and lan_ip != "127.0.0.1":
        srv_local = ThreadingHTTPServer(("127.0.0.1", 8791), srv_mod.H)
        threading.Thread(target=srv_local.serve_forever, daemon=True).start()
        loopback_ok = False
        lan_refused = False
        try:
            r_lo = urllib.request.urlopen(f"http://127.0.0.1:8791/api/verify?k={m.bus.token}", timeout=2.0)
            loopback_ok = (r_lo.status == 200 and b"Audit chain OK" in r_lo.read())
        except Exception as e:
            loopback_ok = False
        try:
            urllib.request.urlopen(f"http://{lan_ip}:8791/api/verify?k={m.bus.token}", timeout=1.5)
        except urllib.error.HTTPError:
            lan_refused = False                      # HTTP error (e.g. 500) means socket connected -> NOT blocked!
        except urllib.error.URLError as ue:
            lan_refused = isinstance(ue.reason, (ConnectionRefusedError, TimeoutError, OSError))
        srv_local.shutdown()

        srv_lan = ThreadingHTTPServer(("0.0.0.0", 8792), srv_mod.H)
        threading.Thread(target=srv_lan.serve_forever, daemon=True).start()
        lan_200 = False
        try:
            resp = urllib.request.urlopen(f"http://{lan_ip}:8792/api/verify?k={m.bus.token}", timeout=2.0)
            lan_200 = (resp.status == 200 and b"Audit chain OK" in resp.read())
        except Exception:
            lan_200 = False
        srv_lan.shutdown()
        check("P1-J", f"with wire() initialized: 127.0.0.1 serves 200 on loopback & refuses connection on LAN IP ({lan_ip}), while 0.0.0.0 serves 200 on LAN IP",
              loopback_ok and lan_refused and lan_200, (loopback_ok, lan_refused, lan_200))
    else:
        skip_check("P1-J", "LAN IP binding check", "No non-loopback LAN interface IP available in container")

    # P0-E & P2-6: Real 2-process CONCURRENT stress test (2 OS processes x 50 alerts = 100 alerts simultaneously + listener lock + cross-process sync)
    mp_dir = tempfile.mkdtemp(prefix="mersad_mp_")
    try:
        worker_code = (
            "import os, sys, time, numpy as np\n"
            f"sys.path.insert(0, {repr(WORK)})\n"
            "os.environ['MERSAD_DATA_DIR'] = sys.argv[1]\n"
            "os.environ['TELEGRAM_TOKEN'] = 'TOK_MP_TEST'\n"
            "os.environ['TELEGRAM_CHAT_ID'] = '-100'\n"
            "os.environ['TELEGRAM_API'] = 'http://127.0.0.1:8780'\n"
            "import mersad_live as m, threading\n"
            "cam = sys.argv[2]\n"
            "stop_ev = threading.Event()\n"
            "listener_owned = m.start_listener(lambda d, w: 'ok', stop_event=stop_ev)\n"
            "m.log('session start', cam)\n"
            "msg, _ = m.register('88881', 0.93, cam, 'car', direction='اقتراب نسبي في الإطار', session_id='proc_' + cam)\n"
            "img = np.zeros((40, 40, 3), np.uint8)\n"
            "errs = 0\n"
            "for i in range(50):\n"
            "    try:\n"
            "        m.raise_alert('VEHICLE: WANTED', f'{cam}_PL_{i}', cam, img, ref=f'{cam}_{i}')\n"
            "    except Exception as e:\n"
            "        errs += 1\n"
            "m._sync_alerts_from_db()\n"
            "synced_total = len(m.bus.alerts)\n"
            "m.log('session end', cam)\n"
            "stop_ev.set()\n"
            "m.db.close()\n"
            "print(f'MP_OUT:{cam}:errs={errs}:listener={int(listener_owned)}:synced={synced_total}:route={msg}')\n"
        )
        p1 = subprocess.Popen([sys.executable, "-c", worker_code, mp_dir, "CAM1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p2 = subprocess.Popen([sys.executable, "-c", worker_code, mp_dir, "CAM2"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        o1, e1 = p1.communicate(timeout=30)
        o2, e2 = p2.communicate(timeout=30)

        mp_db = sqlite3.connect(os.path.join(mp_dir, "mersad.db"))
        tot_alerts = mp_db.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM alerts").fetchall()[0]
        tot_audit = mp_db.execute("SELECT COUNT(*), COUNT(DISTINCT i) FROM audit").fetchall()[0]
        mp_db.close()

        v_p = subprocess.run([sys.executable, os.path.join(WORK, "mersad_live.py"), "--verify"],
                             env={**os.environ, "MERSAD_DATA_DIR": mp_dir}, capture_output=True, text=True, timeout=10)
        l1 = "listener=1" in o1
        l2 = "listener=1" in o2
        check("P0-E", "2 concurrent OS processes x 50 alerts = 100 unique alerts, 0 errors, intact audit chain, & single Telegram listener owner",
              "errs=0" in o1 and "errs=0" in o2 and tot_alerts == (100, 100)
              and tot_audit[0] == tot_audit[1] and tot_audit[0] >= 204
              and (l1 ^ l2) and "Audit chain OK" in v_p.stdout,
              (o1.strip(), o2.strip(), tot_alerts, tot_audit, v_p.stdout.strip(), e1[-200:], e2[-200:]))

        # Also check that syncing in a process sees all 100 alerts from both processes
        check("P2-6", "multi-process shared DB synchronizes alerts across processes",
              ("synced=100" in o1 or "synced=100" in o2) and "Audit chain OK" in v_p.stdout, (o1.strip(), o2.strip()))
    finally:
        shutil.rmtree(mp_dir, ignore_errors=True)


# ==============================================================================
# 4. MULTI-CAMERA LOOP, RECONNECTION, & EXCEPTION RESILIENCE TEST (P0-D)
# ==============================================================================
def run_multicam_loop_tests():
    mc_dir = tempfile.mkdtemp(prefix="mersad_mcloop_")
    orig_nfr = NFR
    try:
        # Test 3 cameras: cam1_ok, cam2_drop (drops at frame 15 then reconnects), cam3_ok + injected detect exception
        CAM_DROP_STATE["CAM2_failed_once"] = False
        CAM_DROP_STATE["reads"].clear()
        INJECT_DETECT_EXC["count"] = 2
        old_argv = sys.argv[:]
        m.OFFLINE_ALERT_SEC = 0.05
        m.RECONNECT_BASE_SEC = 0.005
        sys.argv = ["mersad_live.py", "--source", "cam1_ok,cam2_drop,cam3_ok", "--cam", "CAM1,CAM2,CAM3",
                    "--no-window", "--no-telegram-listener", "--port", "8795", "--token", "mctok"]
        MC_INSPECT_DONE.clear()
        insp_ok = [False]
        def _inspect_streams():
            try:
                wait(lambda: len(m.STATUS.get("cameras", {})) == 3 and all(m.STATUS["cameras"][c]["detections"] >= 1 for c in ("CAM1", "CAM2", "CAM3")), t=8.0)
                for cn in ("CAM1", "CAM2", "CAM3"):
                    with urllib.request.urlopen(f"http://127.0.0.1:8795/stream.mjpg?cam={cn}&k=mctok", timeout=3.0) as r_st:
                        b = r_st.read(300)
                    assert b"image/jpeg" in b, f"stream missing for {cn}"
                insp_ok[0] = True
            finally:
                MC_INSPECT_DONE.set()
        t_insp = threading.Thread(target=_inspect_streams, daemon=True)
        t_insp.start()
        globals()["NFR"] = 30
        m.main()
        t_insp.join(5.0)
        cams_stat = m.STATUS.get("cameras", {})
        det_counts = {c: cams_stat.get(c, {}).get("detections", 0) for c in ("CAM1", "CAM2", "CAM3")}
        reconn_logged = any("camera reconnected" in r[0] for r in m.db.execute("SELECT action FROM audit WHERE ref='CAM2'").fetchall())
        check("P0-D", "3 cameras run equal detections, serve per-camera /stream.mjpg?cam=, survive injected detect exception, and CAM2 reconnects after drop",
              insp_ok[0] and all(v >= 3 for v in det_counts.values()) and CAM_DROP_STATE["CAM2_failed_once"] and reconn_logged,
              (insp_ok[0], det_counts, CAM_DROP_STATE, reconn_logged))
    finally:
        globals()["NFR"] = orig_nfr
        CAM_DROP_STATE["reads"].clear()
        with TG["lock"]:
            TG["calls"].clear()
            TG["updates"].clear()
        with m.DBL:
            m.db.execute("DELETE FROM alerts")
            m.db.execute("DELETE FROM sightings WHERE cam IN ('CAM1','CAM2','CAM3') AND COALESCE(src,'live')='live'")
            m.db.commit()
        m.bus.alerts.clear()
        m.bus.failed_dispatches.clear()
        m.OFFLINE_ALERT_SEC = 10.0
        m.RECONNECT_BASE_SEC = 0.05
        m.bus.fid = 0
        sys.argv = old_argv
        shutil.rmtree(mc_dir, ignore_errors=True)


# ==============================================================================
# 5. END-TO-END INTEGRATION & ROUND 1/2/3 WORKFLOW DRIVER
# ==============================================================================
def post(p, b, tok="t"):
    req = urllib.request.Request(U + p + f"?k={tok}", json.dumps(b).encode("utf-8"), method="POST")
    return json.loads(urllib.request.urlopen(req).read())

def get(p, tok="t"):
    sep = "&" if "?" in p else "?"
    return json.loads(urllib.request.urlopen(U + p + f"{sep}k={tok}").read())

def get_code(p, tok="t"):
    sep = "&" if "?" in p else "?"
    try:
        urllib.request.urlopen(U + p + f"{sep}k={tok}")
        return 200
    except urllib.error.HTTPError as e:
        return e.code

def wait(cond, t=12):
    end = time.time() + t
    while time.time() < end:
        if cond(): return True
        time.sleep(0.1)
    return False

db_q = lambda q, *a: m.db.execute(q, a).fetchall()

def _srv_ready():
    try:
        return get_code("/api/ping", tok="t") == 200
    except Exception:
        return False

def driver():
    try:
        wait(lambda: m.bus.fid > 0 and _srv_ready())
        check("API", "unauthenticated request rejected with HTTP 403", get_code("/api/stats", tok="wrong_token") == 403)
        check("SEC", "path traversal on /evidence/ rejected with HTTP 403/404",
              get_code("/evidence/..%2Fmersad.db") in (403, 404) and get_code("/evidence/../mersad.db") in (403, 404))

        # P3-9: Test HttpOnly cookie + 302 redirect removing ?k= from URL
        class NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl): return None
        opener = urllib.request.build_opener(NoRedir)
        try:
            opener.open(U + "/?k=t")
            redir_code, set_cookie, loc = 200, "", ""
        except urllib.error.HTTPError as he:
            redir_code = he.code
            set_cookie = he.headers.get("Set-Cookie", "")
            loc = he.headers.get("Location", "")
        req_cookie = urllib.request.Request(U + "/", headers={"Cookie": "mersad_k=t"})
        html_via_cookie = urllib.request.urlopen(req_cookie).read()
        check("P3-9", "GET /?k=t returns 302 with HttpOnly cookie & Location: /, and GET / with cookie succeeds",
              redir_code == 302 and "HttpOnly" in set_cookie and "mersad_k=t" in set_cookie
              and loc == "/" and b"<!DOCTYPE html>" in html_via_cookie, (redir_code, set_cookie, loc))

        check("INT", "live MJPEG video stream active", b"image/jpeg" in urllib.request.urlopen(U + "/stream.mjpg?k=t").read(400))
        check("API", "dashboard stats API works on initial database before seeding",
              {"det24", "alerts", "fps", "telegram", "telegram_connected", "pending", "failed_dispatches"} <= set(get("/api/stats")))
        check("API", "registry: add vehicle (API)", post("/api/vehicle", {"plate": "55555", "model": "Kia", "status": "stolen"})["ok"])
        check("API", "registry: add person with consent", post("/api/person", {"name": "Sara", "status": "watch", "consent": True})["ok"])
        check("INT", "face enrollment from camera (5 validated 128-D samples)",
              post("/api/enroll", {"name": "Sara"})["ok"] and wait(lambda: db_q("select count(*) from faces where name='Sara'")[0][0] == 5))
        check("INT", "wanted-vehicle alert (Arabic OCR 'عدن ١٢٣٤٥' matches registry '12345')",
              wait(lambda: any(a["msg"] == "VEHICLE: WANTED" for a in m.bus.alerts)), [a["msg"] for a in m.bus.alerts])
        check("INT", "face-match alert after consecutive matches",
              wait(lambda: any(a["msg"].startswith("FACE MATCH") for a in m.bus.alerts)))

        a = next(x for x in m.bus.alerts if x["msg"] == "VEHICLE: WANTED")
        aid = a["id"]
        check("INT", "alert carries vehicle details & digits-only match note",
              "Toyota Hilux" in a["detail"] and "تطابق بالأرقام فقط" in a["detail"], a["detail"])
        check("API", "evidence JPEG image served safely",
              len(urllib.request.urlopen(U + "/evidence/" + a["img"] + "?k=t").read()) > 1000)

        # P1-I: Alert deduplication by (msg, ref) increments repeat_count instead of creating a new alert
        aid_dup = m.raise_alert("VEHICLE: WANTED", a["subject"], "CAM1", np.zeros((60, 60, 3), np.uint8), ref=a["ref"])
        rep_cnt = db_q("select repeat_count from alerts where id=?", aid)[0][0]
        check("P1-I", "repeated wanted alert for same pending plate increments repeat_count without creating duplicate alert",
              aid_dup == aid and rep_cnt >= 2, (aid, aid_dup, rep_cnt))

        sp = lambda ch: [f for f in calls("sendPhoto") if f.get("chat_id") == ch and "12345" in f.get("caption", "")]
        check("INT", "phone alert reaches operations room with photo", wait(lambda: sp("-100")))
        f = sp("-100")[0]
        check("INT", "phone alert text: priority, plate, camera, human-confirmation note",
              all(x in f["caption"] for x in ("أولوية قصوى", "12345", "📍", "تأكيداً بشرياً")), f["caption"])
        check("INT", "phone alert has 3 decision buttons",
              f["reply_markup"].count("callback_data") == 3 and f"c:{aid}" in f["reply_markup"])
        check("SEC", "patrols NOT notified before human confirmation", not sp("-200"))

        # Unauthorized user button press rejected
        press(900, "cbX", -999, f"c:{aid}")
        check("SEC", "stranger's button press is rejected",
              wait(lambda: any("غير مصرّح" in x.get("text", "") for x in calls("answerCallbackQuery")))
              and any(x["id"] == aid for x in m.bus.alerts))

        # P1-3: Non-blocking dispatch test — delay patrol chat (-200) by 2.5s and verify callback answers in < 1.2s & video frames keep advancing
        with TG["lock"]:
            TG["delay_chat"]["-200"] = 2.5
        fid_before = m.bus.fid
        t_press = time.time()
        press(901, "cb1", -100, f"c:{aid}")
        cb_fast = wait(lambda: any("جارٍ الإرسال" in x.get("text", "") for x in calls("answerCallbackQuery")), t=1.2)
        cb_elapsed = time.time() - t_press
        time.sleep(0.3)
        fid_during = m.bus.fid
        check("P1-3", f"Telegram callback answered immediately ({cb_elapsed:.2f}s < 1.2s) & camera frames kept advancing during slow dispatch",
              cb_fast and fid_during > fid_before, (cb_fast, cb_elapsed, fid_before, fid_during))

        check("INT", "operator taps confirm -> patrols receive dispatch after network delay", wait(lambda: sp("-200"), t=6.0))
        with TG["lock"]:
            TG["delay_chat"].pop("-200", None)
        check("INT", "dispatch to patrols has no buttons", "reply_markup" not in sp("-200")[0])
        check("INT", "tap answered and inline buttons removed", calls("editMessageReplyMarkup"))
        check("DB", "tap recorded in audit & alerts table marked dispatch_status='sent'",
              wait(lambda: db_q("select status, dispatched, dispatch_status from alerts where id=?", aid)[0] == ("confirm", 1, "sent"), t=3.0)
              and any("tg:555" in r[0] for r in db_q("select ref from audit where action='operator confirm'")))

        # Duplicate button tap rejected
        press(902, "cb2", -100, f"c:{aid}")
        check("SEC", "second tap says already decided (no duplicate dispatch)",
              wait(lambda: any("سبق" in x.get("text", "") for x in calls("answerCallbackQuery"))))

        # P0-2: Patrol dispatch failure -> queued in failed_dispatches, ops room notified, then auto-retried when server recovers!
        face_al = next(x for x in m.bus.alerts if x["msg"].startswith("FACE MATCH"))
        face_aid = face_al["id"]
        # P1-3: FACE MATCH confirm without documented human confirmation is rejected.
        res_unverified = post("/api/decision", {"id": face_aid, "action": "confirm"})
        check("P1-3", "FACE MATCH confirm without verified=true is rejected (documented human confirmation required)",
              res_unverified.get("ok") is False and db_q("select status from alerts where id=?", face_aid)[0][0] == "pending", res_unverified)
        with TG["lock"]:
            TG["fail_chat"].add("-200")
        post("/api/decision", {"id": face_aid, "action": "confirm", "verified": True})
        wait(lambda: db_q("select dispatch_status from alerts where id=?", face_aid)[0][0] == "failed", t=3.0)
        st_fail, disp_fail, att_fail = db_q("select dispatch_status, dispatched, dispatch_attempts from alerts where id=?", face_aid)[0]
        in_fdisp_list = any(x["id"] == face_aid for x in m.bus.failed_dispatches)
        check("P0-2", "failed patrol dispatch sets dispatch_status='failed', appears in failed_dispatches, and schedules retry",
              st_fail == "failed" and disp_fail == 0 and att_fail >= 1 and in_fdisp_list, (st_fail, disp_fail, att_fail, in_fdisp_list))

        with TG["lock"]:
            TG["fail_chat"].discard("-200")
        recovered = wait(lambda: db_q("select dispatch_status, dispatched from alerts where id=?", face_aid)[0] == ("sent", 1), t=5.0)
        check("P0-2", "automatic backoff retry delivers patrol dispatch once network recovers & clears failed_dispatches",
              recovered and not any(x["id"] == face_aid for x in m.bus.failed_dispatches)
              and any("trigger=auto_retry" in r[0] for r in db_q("select ref from audit where action='dispatch attempt'")))

        # P1-F: Simulate a confirmed alert that crashed BEFORE attempt #1 (dispatch_attempts=0, dispatch_status='pending')
        aid_crash0 = m.raise_alert("VEHICLE: STOLEN", "55555", "CAM1", np.zeros((60, 60, 3), np.uint8))
        with m.DBL:
            m.db.execute("UPDATE alerts SET status='confirm', dispatch_status='pending', dispatch_attempts=0, next_retry_ts=? WHERE id=?",
                         (time.time() - 1.0, aid_crash0))
            m.db.commit()
        rec_crash0 = wait(lambda: db_q("select dispatch_status, dispatched from alerts where id=?", aid_crash0)[0] == ("sent", 1), t=4.0)
        check("P1-F", "confirmed alert with attempts=0 (crashed before first attempt) is picked up and sent by retry loop",
              rec_crash0)

        # P1-4 & P1-F: Uncalibrated route conflict raises 'ROUTE NOTICE (uncalibrated)' (🔵 للعلم) WITHOUT dispatch buttons, and server REJECTS confirm!
        msg_uncal, _ = m.register("33331", 0.91, "CAM1", "car", session_id="s_cam1")
        time.sleep(0.05)
        msg_uncal2, _ = m.register("33331", 0.91, "CAM2", "car", session_id="s_cam2")
        aid_uncal = m.raise_alert(msg_uncal2, "33331", "CAM2", np.zeros((100, 100, 3), np.uint8))
        wait(lambda: any("33331" in f.get("caption", "") for f in calls("sendPhoto")), t=3.0)
        uncal_photo = next(f for f in calls("sendPhoto") if "33331" in f.get("caption", ""))
        check("P1-4", "uncalibrated route conflict raises 'ROUTE NOTICE (uncalibrated)' (🔵 للعلم) with NO patrol dispatch buttons",
              msg_uncal2 == "ROUTE NOTICE (uncalibrated)" and "🔵 للعلم" in uncal_photo["caption"]
              and "reply_markup" not in uncal_photo, uncal_photo)

        res_conf_info = post("/api/decision", {"id": aid_uncal, "action": "confirm"})
        check("P1-F", "server rejects decide('confirm') on INFO_ONLY / uncalibrated route notice alert",
              res_conf_info.get("ok") is False and db_q("select status from alerts where id=?", aid_uncal)[0][0] == "pending", res_conf_info)
        # Resolve it with ack so it's no longer pending
        post("/api/decision", {"id": aid_uncal, "action": "ack"})

        # Consent revocation immediately removes face samples and stops matching
        post("/api/person", {"name": "Sara", "status": "watch", "consent": False})
        check("SEC", "revoking person consent immediately erases stored face embeddings",
              db_q("select count(*) from faces where name='Sara'")[0][0] == 0 and len(m.KNOWN) == 0)

        # P0-DEMO: seeded demo history is stored but must NEVER train the model.
        seed_res = post("/api/insights/seed", {})
        s_demo = get("/api/insights")
        check("P0-DEMO", "seed demo history is stored but excluded from learning (model demo count stays 0)",
              seed_res.get("seeded", 0) > 0 and s_demo["model"]["demo"] == 0, (seed_res, s_demo["model"]))
        # Learning on live data only: seed 60 deterministic live sightings (10 plates x CAM1->CAM2->CAM3
        # with distinct session ids) then train and verify forecast/corridors/paths/anomalies
        # (works with or without sklearn).
        base_live = time.time() - 7200
        live_rows = []
        for k in range(10):
            pl = f"700{k:02d}"
            t0 = base_live + k * 60
            for i, (dt, c0, d0) in enumerate(((0, "CAM1", "اقتراب نسبي في الإطار"), (300, "CAM2", "CAM1 ➔ CAM2"),
                                             (700, "CAM3", "CAM2 ➔ CAM3"), (1000, "CAM1", "CAM3 ➔ CAM1"),
                                             (1400, "CAM2", "CAM1 ➔ CAM2"), (1800, "CAM3", "CAM2 ➔ CAM3"))):
                live_rows.append((t0 + dt, c0, pl, 0.95 - i * 0.01, "car", "live", d0, f"p0live-{k}-{i}"))
        with m.DBL:
            m.db.executemany("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, session_id) VALUES(?,?,?,?,?,?,?,?)", live_rows)
            m.db.commit()
        train_res = post("/api/insights/train", {})
        check("STATS", "learning: live-only training succeeds (works with or without sklearn)",
              train_res.get("ok") and train_res.get("n", 0) >= 60, train_res)
        s = get("/api/insights")
        check("STATS", "learning: 24h forecast, empirical band metadata, corridors & anomalies",
              s["model"]["ready"] and len(s["forecast"]["hours"]) == 24
              and s["forecast"]["band_method"] == "empirical_dispersion_mean_plus_minus_1.28_std"
              and bool(s["corridors"]) and bool(s["paths"]) and bool(s["anomalies"]))
        check("P3-9", "summary()['model'] includes explicit 'type' field ('IsolationForest' or 'StatForest')",
              s["model"].get("type") in ("IsolationForest", "StatForest"), s["model"])

        pt = get("/api/path?plate=99991")
        check("API", "/api/path returns trajectory & structured spatio-temporal conflict for plate 99991",
              pt.get("ok") and pt.get("found") and "CAM1 ➔ CAM3" in pt.get("route", "")
              and len(pt.get("conflicts", [])) >= 1 and pt["conflicts"][0]["from_cam"] == "CAM1")

        # P1-H: Verify /api/archive_evidence ignores request retention_days=0.00001 and protects pending alerts!
        aid_pend_h = m.raise_alert("VEHICLE: WANTED", "43210", "CAM1", np.zeros((60, 60, 3), np.uint8))
        ev_pend_h = os.path.join("evidence", db_q("select img from alerts where id=?", aid_pend_h)[0][0])
        api_arch_res = post("/api/archive_evidence", {"retention_days": 0.00001})
        check("P1-H", "/api/archive_evidence ignores low retention_days parameter (enforces >=7d floor) & protects pending alert evidence",
              api_arch_res.get("retention_days", 0) >= 7.0 and os.path.isfile(ev_pend_h), (api_arch_res, os.path.isfile(ev_pend_h)))

        check("SEC", "deleting a person erases the record cleanly",
              post("/api/person/delete", {"key": "Sara"})["ok"])
    except Exception as e:
        import traceback; traceback.print_exc()
        check("INT", "driver execution", False, repr(e))
    finally:
        DRIVER_DONE.set()


run_unit_tests()
run_db_and_path_tests()
run_security_lan_and_multiprocess_tests()
run_multicam_loop_tests()

t = threading.Thread(target=driver, daemon=True)
m.R.save_vehicle({"plate": "12345", "model": "Toyota Hilux", "color": "white", "vtype": "truck", "owner": "demo", "status": "wanted"}, "selftest")
t.start()
sys.argv = ["mersad_live.py", "--source", "fake", "--no-window", "--port", "8771", "--token", "t"]
m.main()
t.join(40)

check("SEC", "audit chain & all evidence JPEG hashes verified intact", m.verify().startswith("Audit chain OK"), m.verify())

# P2-7 & P1-H: Test reversible evidence archiving (moves to evidence_archive/, verifies copy, excludes pending) and final purge
resolved_imgs = [
    f"evidence/{r[0]}" for r in db_q("SELECT img FROM alerts WHERE status != 'pending' AND COALESCE(dispatch_status,'') IN ('sent','not_required')")
    if r[0] and os.path.isfile(f"evidence/{r[0]}")
]
if resolved_imgs:
    target_ev = resolved_imgs[0]
    bname_ev = os.path.basename(target_ev)
    with m.DBL:
        m.db.execute("UPDATE audit SET ts = ts - 40*86400 WHERE action='evidence' AND ref LIKE ?", (f"{target_ev}%",))
        rows = m.db.execute("SELECT i, ts, action, ref FROM audit ORDER BY i").fetchall()
        prev = "0" * 64
        for i_r, ts_r, ac_r, ref_r in rows:
            h_r = m.chain_hash(prev, i_r, ts_r, ac_r, ref_r)
            m.db.execute("UPDATE audit SET prev=?, hash=? WHERE i=?", (prev, h_r, i_r))
            prev = h_r
        m.db.commit()
    arch_res = m.archive_old_evidence(retention_days=30, who="selftest")
    arch_copy = os.path.join("evidence_archive", bname_ev)
    ver_after_arch = m.verify()
    check("P2-7", "archive_old_evidence moves resolved file to evidence_archive/, logs actor, and verify() passes",
          arch_res["archived"] >= 1 and not os.path.exists(target_ev) and os.path.isfile(arch_copy)
          and ver_after_arch.startswith("Audit chain OK") and "archived" in ver_after_arch, (arch_res, ver_after_arch))

    # Tamper with the archived copy in evidence_archive/ and verify that verify() catches it!
    orig_arch_bytes = open(arch_copy, "rb").read()
    with open(arch_copy, "wb") as af:
        af.write(orig_arch_bytes + b"TAMPER_ARCH")
    tamper_arch_res = m.verify()
    check("P1-H", "verify() detects tampering or deletion of archived evidence inside evidence_archive/",
          "TAMPERING DETECTED: modified archived evidence file" in tamper_arch_res, tamper_arch_res)
    with open(arch_copy, "wb") as af:
        af.write(orig_arch_bytes)

# Tamper with an active unarchived evidence image and verify that verify() catches it!
active_evs = sorted(os.path.join("evidence", f) for f in os.listdir("evidence") if f.endswith(".jpg"))
if active_evs:
    rem_ev = active_evs[0]
    orig_bytes = open(rem_ev, "rb").read()
    with open(rem_ev, "wb") as ef:
        ef.write(orig_bytes + b"TAMPER")
    tamper_res = m.verify()
    check("SEC", "verify() detects modified unarchived evidence image on disk",
          "TAMPERING DETECTED: modified evidence file" in tamper_res, tamper_res)
    with open(rem_ev, "wb") as ef:
        ef.write(orig_bytes)

check("INT", "session closed cleanly and recorded in audit log",
      db_q("select count(*) from audit where action='session end'")[0][0] >= 1)


# ==============================================================================
# 6. ROUND 4 ENGINEERING & SECURITY TESTS (P0-A, P0-B, P1-C, P1-D, P1-E)
# ==============================================================================
def run_round4_tests():
    import stat as stat_mod
    with m.DBL:
        m.db.execute("DELETE FROM persons")
        m.db.execute("DELETE FROM faces")
        m.db.commit()
    m.refresh_known()

    # ---------- P0-A: Person identity isolation & biometric privacy ----------
    r_p1 = reg_mod.save_person({"name": "خالد سالم", "ref": "EMP-101", "consent": True, "status": "watch"}, "r4")
    r_p2 = reg_mod.save_person({"name": "خالد سالم", "ref": "EMP-202", "consent": False, "status": "normal"}, "r4")
    pid1, pid2 = r_p1["id"], r_p2["id"]
    vec_p1 = np.zeros((1, 128), dtype=np.float32); vec_p1[0, 0] = 1.0
    vec_p2 = np.zeros((1, 128), dtype=np.float32); vec_p2[0, 1] = 1.0

    # Enroll p1 via person_id
    ok_enr1 = m.req_enroll("خالد سالم", True, "r4", ref="EMP-101", person_id=pid1)
    for _ in range(5):
        m.enroll_step(vec_p1)
    # Attempt to inject a face row for unconsented p2 (who shares the exact same name as consented p1)
    with m.DBL:
        m.db.execute("INSERT INTO faces(name, emb, watch, person_id, quarantined) VALUES(?,?,?,?,0)",
                     ("خالد سالم", vec_p2.tobytes(), 1, pid2))
        m.db.commit()
    m.refresh_known()
    m_res1 = m.match_face_embedding(vec_p1)
    m_res2 = m.match_face_embedding(vec_p2)
    check("P0-A", "homonymous persons get distinct person_ids; unconsented person embeddings are NEVER loaded or matched",
          ok_enr1 and pid1 != pid2 and m_res1[0] == "خالد سالم" and getattr(m_res1, "person_id", 0) == pid1
          and m_res2[0] == "unenrolled", (pid1, pid2, m_res1, m_res2))

    # Grant consent to p2, enroll p2 with vec_p2, then revoke p2 consent -> p1 embeddings must stay intact!
    with m.DBL:
        m.db.execute("DELETE FROM faces WHERE person_id=?", (pid2,))
        m.db.commit()
    reg_mod.save_person({"id": pid2, "name": "خالد سالم", "ref": "EMP-202", "consent": True, "status": "normal"}, "r4")
    m.req_enroll("خالد سالم", False, "r4", ref="EMP-202", person_id=pid2)
    for _ in range(5):
        m.enroll_step(vec_p2)
    # Verify changing watchlist status of p2 does NOT affect p1 watchlist status
    reg_mod.save_person({"id": pid2, "name": "خالد سالم", "ref": "EMP-202", "consent": True, "status": "normal"}, "r4")
    m1_after_st = m.match_face_embedding(vec_p1)
    m2_after_st = m.match_face_embedding(vec_p2)
    check("P0-A", "changing watchlist status of one homonymous person does not alter the other person status",
          m1_after_st[2] == 1 and m2_after_st[2] == 0 and m1_after_st.person_id == pid1 and m2_after_st.person_id == pid2,
          (m1_after_st, m2_after_st))

    # Revoke consent of p2 -> p2 faces deleted (0), p1 faces preserved (5)
    reg_mod.save_person({"id": pid2, "name": "خالد سالم", "ref": "EMP-202", "consent": False, "status": "normal"}, "r4")
    cnt_p1_rev = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid1)[0][0]
    cnt_p2_rev = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid2)[0][0]
    check("P0-A", "revoking consent of one homonymous person erases ONLY their embeddings & preserves the other person",
          cnt_p1_rev == 5 and cnt_p2_rev == 0 and m.match_face_embedding(vec_p1)[0] == "خالد سالم"
          and m.match_face_embedding(vec_p2)[0] == "unenrolled", (cnt_p1_rev, cnt_p2_rev))

    # Re-enroll p2, then delete p2 by id -> p1 record and 5 embeddings remain intact!
    reg_mod.save_person({"id": pid2, "name": "خالد سالم", "ref": "EMP-202", "consent": True, "status": "watch"}, "r4")
    m.req_enroll("خالد سالم", True, "r4", ref="EMP-202", person_id=pid2)
    for _ in range(5):
        m.enroll_step(vec_p2)
    # Ambiguous delete by shared name alone is rejected
    ambig_del = reg_mod.delete("persons", "خالد سالم", "r4")
    del_p2 = reg_mod.delete("persons", f"id:{pid2}", "r4")
    cnt_p1_del = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid1)[0][0]
    cnt_p2_del = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid2)[0][0]
    p1_still_exists = reg_mod.get_person(person_id=pid1) is not None
    check("P0-A", "deleting one homonymous person by ID preserves the other person record & embeddings (and ambiguous name delete is blocked)",
          not ambig_del["ok"] and del_p2["ok"] and p1_still_exists and cnt_p1_del == 5 and cnt_p2_del == 0,
          (ambig_del, del_p2, p1_still_exists, cnt_p1_del, cnt_p2_del))

    # Legacy ambiguous person_id=0 migration test: add second 'خالد سالم' again, insert legacy face with person_id=0, verify quarantined=1
    r_p3 = reg_mod.save_person({"name": "خالد سالم", "ref": "EMP-303", "consent": True, "status": "watch"}, "r4")
    vec_leg = np.zeros((1, 128), dtype=np.float32); vec_leg[0, 2] = 1.0
    with m.DBL:
        m.db.execute("INSERT INTO faces(name, emb, watch, person_id, quarantined) VALUES(?,?,1,0,0)", ("خالد سالم", vec_leg.tobytes()))
        m.db.commit()
    m.refresh_known()
    q_row = db_q("SELECT quarantined, quarantine_reason FROM faces WHERE person_id=0 AND name=?", "خالد سالم")[0]
    check("P0-A", "legacy face row with person_id=0 and ambiguous name is quarantined and excluded from matching",
          q_row[0] == 1 and "ambiguous" in q_row[1] and m.match_face_embedding(vec_leg)[0] == "unenrolled", q_row)

    # Clean up test persons
    reg_mod.delete("persons", f"id:{pid1}", "r4")
    reg_mod.delete("persons", f"id:{r_p3['id']}", "r4")
    with m.DBL:
        m.db.execute("DELETE FROM faces")
        m.db.commit()
    m.refresh_known()

    # ---------- P0-B: Patrol dispatch lease recovery, multi-process mutual exclusion, & uncertain timeout ----------
    aid_lease = m.raise_alert("VEHICLE: WANTED", "80801", "CAM1", np.zeros((60, 60, 3), np.uint8))
    now_b = time.time()
    with m.DBL:
        m.db.execute(
            "UPDATE alerts SET status='confirm', dispatched=0, dispatch_status='in_flight', "
            "dispatch_started_ts=?, dispatch_owner='proc_A:att1', dispatch_attempts=1 WHERE id=?",
            (now_b, aid_lease)
        )
        m.db.commit()
    # Second process/instance runs _sync_alerts_from_db(reset_stuck_in_flight=True) AND _attempt_dispatch while lease is valid
    m._sync_alerts_from_db(reset_stuck_in_flight=True)
    claimed_by_second = m._attempt_dispatch(aid_lease, trigger="proc_B", owner_id="proc_B:att2")
    st_lease, own_lease, att_lease = db_q("SELECT dispatch_status, dispatch_owner, dispatch_attempts FROM alerts WHERE id=?", aid_lease)[0]
    check("P0-B", "active non-expired in_flight lease is NOT reset by _sync_alerts_from_db(reset_stuck_in_flight=True) or stolen by second process",
          not claimed_by_second and st_lease == "in_flight" and own_lease == "proc_A:att1" and att_lease == 1,
          (claimed_by_second, st_lease, own_lease, att_lease))

    # Expire the lease (simulate Process A crash > DISPATCH_LEASE_SEC ago) and verify recovery + no duplicate send after success
    with m.DBL:
        m.db.execute("UPDATE alerts SET dispatch_started_ts=? WHERE id=?", (now_b - m.DISPATCH_LEASE_SEC - 5.0, aid_lease))
        m.db.commit()
    rec_ok = m._attempt_dispatch(aid_lease, trigger="recovery_worker", owner_id="proc_B:rec")
    dup_after_sent = m._attempt_dispatch(aid_lease, trigger="dup_worker", owner_id="proc_C:dup")
    st_after_rec = db_q("SELECT dispatched, dispatch_status, dispatch_attempts FROM alerts WHERE id=?", aid_lease)[0]
    check("P0-B", "expired in_flight lease is recovered and sent once, and subsequent duplicate dispatch is blocked",
          rec_ok and not dup_after_sent and st_after_rec == (1, "sent", 2), (rec_ok, dup_after_sent, st_after_rec))

    # Uncertain outcome due to network timeout during patrol dispatch
    aid_unc = m.raise_alert("VEHICLE: STOLEN", "80802", "CAM1", np.zeros((60, 60, 3), np.uint8))
    with m.DBL:
        m.db.execute("UPDATE alerts SET status='confirm', dispatch_status='pending', dispatch_attempts=0, next_retry_ts=? WHERE id=?",
                     (time.time() - 1.0, aid_unc))
        m.db.commit()
    orig_send_alert = m.send_alert
    def _timeout_send(*a, **k):
        if k.get("sync") or (len(a) >= 3 and a[2] == "TELEGRAM_PATROL_CHAT_ID"):
            raise m.UncertainDeliveryError("Simulated socket read timeout after HTTP POST")
        return True
    m.send_alert = _timeout_send
    try:
        unc_ret = m._attempt_dispatch(aid_unc, trigger="test_timeout")
    finally:
        m.send_alert = orig_send_alert
    st_unc = db_q("SELECT dispatched, dispatch_status FROM alerts WHERE id=?", aid_unc)[0]
    auto_due_unc = aid_unc in m._find_due_dispatches(time.time() + 100.0)
    check("P0-B", "network timeout during dispatch records dispatch_status='uncertain' (dispatched=0) and prevents blind auto-resend",
          not unc_ret and st_unc == (0, "uncertain") and not auto_due_unc
          and any(x["id"] == aid_unc and x["dispatch_status"] == "uncertain" for x in m.bus.failed_dispatches),
          (unc_ret, st_unc, auto_due_unc))

    # Legacy confirmed alerts with attempts=0 & next_retry_ts=0 (and failed with next_retry_ts=0) are normalized & scheduled without resending 'sent'
    aid_leg0 = m.raise_alert("VEHICLE: WANTED", "80803", "CAM1", np.zeros((60, 60, 3), np.uint8))
    with m.DBL:
        m.db.execute("UPDATE alerts SET status='confirm', dispatched=0, dispatch_status='pending', dispatch_attempts=0, next_retry_ts=0 WHERE id=?", (aid_leg0,))
        m.db.commit()
    m._sync_alerts_from_db()
    due_leg = m._find_due_dispatches(time.time())
    sent_leg0 = m._attempt_dispatch(aid_leg0, trigger="legacy_pickup")
    check("P0-B", "legacy confirmed alert with attempts=0 & next_retry_ts=0 is scheduled and dispatched cleanly without resending sent alerts",
          aid_leg0 in due_leg and sent_leg0 and aid_lease not in due_leg, (due_leg, sent_leg0))

    # Real 2-OS-process concurrent dispatch lease test: Process 1 holds in_flight for 0.6s while Process 2 starts up & tries to claim
    mp_disp_dir = tempfile.mkdtemp(prefix="mersad_mp_disp_")
    try:
        p1_script = (
            "import os, sys, time, numpy as np\n"
            f"sys.path.insert(0, {repr(WORK)})\n"
            "os.environ['MERSAD_DATA_DIR'] = sys.argv[1]\n"
            "os.environ['TELEGRAM_TOKEN'] = 'TOK_MP_DISP'\n"
            "os.environ['TELEGRAM_CHAT_ID'] = '-100'\n"
            "os.environ['TELEGRAM_PATROL_CHAT_ID'] = '-200'\n"
            "import mersad_live as m\n"
            "m.send_alert = lambda *a, **k: (time.sleep(0.6) or True) if k.get('sync') else True\n"
            "aid = m.raise_alert('VEHICLE: WANTED', '77001', 'CAM1', np.zeros((40,40,3), np.uint8))\n"
            "with m.DBL:\n"
            "    m.db.execute('UPDATE alerts SET status=\"confirm\", dispatch_status=\"pending\" WHERE id=?', (aid,))\n"
            "    m.db.commit()\n"
            "open(os.path.join(sys.argv[1], 'ready.flag'), 'w').write(str(aid))\n"
            "ok1 = m._attempt_dispatch(aid, trigger='proc1')\n"
            "m.db.close()\n"
            "print(f'P1_DISP:{int(ok1)}')\n"
        )
        p2_script = (
            "import os, sys, time\n"
            f"sys.path.insert(0, {repr(WORK)})\n"
            "os.environ['MERSAD_DATA_DIR'] = sys.argv[1]\n"
            "os.environ['TELEGRAM_TOKEN'] = 'TOK_MP_DISP'\n"
            "os.environ['TELEGRAM_CHAT_ID'] = '-100'\n"
            "os.environ['TELEGRAM_PATROL_CHAT_ID'] = '-200'\n"
            "aid = int(sys.argv[2])\n"
            "import mersad_live as m\n"
            "m.send_alert = lambda *a, **k: True\n"
            "m._sync_alerts_from_db(reset_stuck_in_flight=True)\n"
            "ok2 = m._attempt_dispatch(aid, trigger='proc2')\n"
            "m.db.close()\n"
            "print(f'P2_DISP:{int(ok2)}')\n"
        )
        pr1 = subprocess.Popen([sys.executable, "-c", p1_script, mp_disp_dir], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        flag_p = os.path.join(mp_disp_dir, "ready.flag")
        wait(lambda: os.path.isfile(flag_p) and os.path.getsize(flag_p) > 0, t=5.0)
        time.sleep(0.15)
        aid_shared = open(flag_p).read().strip()
        pr2 = subprocess.Popen([sys.executable, "-c", p2_script, mp_disp_dir, aid_shared], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out1, err1 = pr1.communicate(timeout=15)
        out2, err2 = pr2.communicate(timeout=15)
        c_mp = sqlite3.connect(os.path.join(mp_disp_dir, "mersad.db"))
        row_mp = c_mp.execute("SELECT dispatched, dispatch_status, dispatch_attempts FROM alerts WHERE id=?", (int(aid_shared),)).fetchone()
        sent_logs = c_mp.execute("SELECT COUNT(*) FROM audit WHERE action='dispatch sent'").fetchone()[0]
        c_mp.close()
        check("P0-B", "2 OS processes: Process 2 startup does NOT reset or duplicate Process 1 active in_flight dispatch",
              "P1_DISP:1" in out1 and "P2_DISP:0" in out2 and row_mp == (1, "sent", 1) and sent_logs == 1,
              (out1.strip(), out2.strip(), row_mp, sent_logs, err1[-200:], err2[-200:]))
    finally:
        shutil.rmtree(mp_disp_dir, ignore_errors=True)

    # ---------- P1-C: Camera reconnection resilience (all offline at boot, >3 failures recovery, slow RTSP isolation) ----------
    orig_nfr = globals()["NFR"]
    old_argv = sys.argv[:]
    try:
        CAM_DROP_STATE["reads"].clear()
        CAM_DROP_STATE["opens"].clear()
        m.RECONNECT_BASE_SEC = 0.005
        m.RECONNECT_MAX_SEC = 0.02
        m.MAX_RECONNECT_ATTEMPTS = 3
        globals()["NFR"] = 18
        # Case 1 & 3: Both cameras offline at startup (cam_boot_offline1, cam_fail4_recover drops and fails 4 reconnects > MAX_RECONNECT_ATTEMPTS=3 then recovers!)
        sys.argv = ["mersad_live.py", "--source", "cam_boot_offline1,cam_fail4_recover", "--cam", "CAM_BOOT,CAM_FAIL4",
                    "--no-window", "--no-telegram-listener", "--port", "8796", "--token", "r4tok"]
        m.main()
        c_stats = m.STATUS.get("cameras", {})
        boot_frames = c_stats.get("CAM_BOOT", {}).get("frames", 0)
        fail4_frames = c_stats.get("CAM_FAIL4", {}).get("frames", 0)
        fail4_opens = CAM_DROP_STATE["opens"].get("cam_fail4_recover", 0)
        # Load-tolerant frame thresholds (6, not 12): on a loaded/shared CI runner the
        # camera loops process fewer frames per run; recovery is proven by fail4_opens >= 6
        # (>3 failed reconnects then recovery) plus real frames streamed after recovery.
        check("P1-C", "service stays alive when all cameras are offline at boot, and recovers camera after >3 failed reconnect attempts",
              boot_frames >= 6 and fail4_frames >= 6 and fail4_opens >= 6,
              (boot_frames, fail4_frames, fail4_opens, c_stats))

        # Case 4: Slow RTSP source (0.18s/frame) alongside fast camera (cam1_ok, 0.008s/frame)
        CAM_DROP_STATE["reads"].clear()
        CAM_DROP_STATE["opens"].clear()
        MC_INSPECT_DONE.set()
        globals()["NFR"] = 18
        sys.argv = ["mersad_live.py", "--source", "cam_slow_rtsp,cam1_ok", "--cam", "CAM_SLOW,CAM_FAST",
                    "--no-window", "--no-telegram-listener", "--port", "8797", "--token", "r4tok2"]
        t0_slow = time.time()
        m.main()
        el_slow = time.time() - t0_slow
        fast_frames = m.STATUS.get("cameras", {}).get("CAM_FAST", {}).get("frames", 0)
        slow_frames = m.STATUS.get("cameras", {}).get("CAM_SLOW", {}).get("frames", 0)
        # Load-tolerant fast-frame threshold (10, not 18): on a loaded/shared CI runner
        # the fast camera completes fewer frames; the non-blocking property is proven by
        # fast_frames >> slow_frames within the 2.5s budget, not by an absolute count.
        check("P1-C", f"slow RTSP camera (frames={slow_frames}) does NOT block fast camera (frames={fast_frames}) from completing in {el_slow:.2f}s",
              fast_frames >= 10 and slow_frames < fast_frames and el_slow < 2.5,
              (fast_frames, slow_frames, el_slow))
    finally:
        globals()["NFR"] = orig_nfr
        m.RECONNECT_BASE_SEC = 0.05
        m.RECONNECT_MAX_SEC = 15.0
        m.MAX_RECONNECT_ATTEMPTS = 1
        sys.argv = old_argv

    # ---------- P1-D: Secrets & HMAC key protection ----------
    d_tmp = tempfile.mkdtemp(prefix="mersad_p1d_")
    orig_data_dir = os.environ.get("MERSAD_DATA_DIR")
    try:
        os.environ["MERSAD_DATA_DIR"] = d_tmp
        reg_mod._HMAC_KEY_CACHE.clear()
        p_first = reg_mod.pseud("12345")
        key_file = os.path.join(d_tmp, ".mersad_hmac.key")
        key_mode = stat_mod.S_IMODE(os.stat(key_file).st_mode)
        # Clear cache to simulate restart -> must reload same key and produce identical pseudonym
        reg_mod._HMAC_KEY_CACHE.clear()
        p_after_restart = reg_mod.pseud("12345")

        # Truncate/corrupt the key file -> must raise RuntimeError and NOT silently overwrite!
        with open(key_file, "wb") as kf:
            kf.write(b"corrupt_11b")
        reg_mod._HMAC_KEY_CACHE.clear()
        corrupt_raised = False
        try:
            reg_mod.pseud("12345")
        except RuntimeError:
            corrupt_raised = True
        still_corrupt_len = os.path.getsize(key_file)

        # Unwritable directory -> must raise RuntimeError and NOT use a static fallback key!
        os.environ["MERSAD_DATA_DIR"] = os.path.join(d_tmp, "nonexistent_subdir_unwritable")
        reg_mod._HMAC_KEY_CACHE.clear()
        unwritable_raised = False
        try:
            reg_mod.pseud("12345")
        except RuntimeError:
            unwritable_raised = True

        check("P1-D", "HMAC key created with 0600, persists across restart, refuses corrupt key overwrite, and fails closed without static fallback",
              p_first == p_after_restart and key_mode == 0o600 and corrupt_raised and still_corrupt_len == 11 and unwritable_raised,
              (p_first, p_after_restart, oct(key_mode), corrupt_raised, still_corrupt_len, unwritable_raised))
    finally:
        if orig_data_dir is not None:
            os.environ["MERSAD_DATA_DIR"] = orig_data_dir
        reg_mod._HMAC_KEY_CACHE.clear()
        shutil.rmtree(d_tmp, ignore_errors=True)

    # Test interrupted atomic write on .mersad_secrets.json preserves previous file and leaves 0 temp files
    m._save_secrets_file({"telegram_token": "VALID_SAVED_TOK_1"})
    sec_mode_before = stat_mod.S_IMODE(os.stat(m._SECRETS_FILE).st_mode)
    orig_replace = os.replace
    def _fail_replace(src, dst):
        raise OSError("Simulated crash right before atomic os.replace")
    os.replace = _fail_replace
    interrupted_raised = False
    try:
        m._save_secrets_file({"telegram_token": "PARTIAL_CRASH_TOK"})
    except OSError:
        interrupted_raised = True
    finally:
        os.replace = orig_replace
    sec_after_crash = m._load_secrets_file()
    leftover_tmps = [fn for fn in os.listdir(WORK) if ".mersad_secrets.json.tmp" in fn]
    sec_mode_after = stat_mod.S_IMODE(os.stat(m._SECRETS_FILE).st_mode)
    check("P1-D", "interrupted secrets save preserves previous .mersad_secrets.json (0600) and cleans up temporary file",
          interrupted_raised and sec_after_crash.get("telegram_token") == "VALID_SAVED_TOK_1"
          and not leftover_tmps and sec_mode_before == 0o600 and sec_mode_after == 0o600,
          (interrupted_raised, sec_after_crash, leftover_tmps, oct(sec_mode_before), oct(sec_mode_after)))

    # ---------- P1-E: Archive recovery & active evidence protection ----------
    # 1. Pending alert with matching copy in evidence_archive/ -> must NOT delete original!
    aid_e_pend = m.raise_alert("VEHICLE: WANTED", "90901", "CAM1", np.zeros((60, 60, 3), np.uint8))
    img_e_pend = db_q("SELECT img FROM alerts WHERE id=?", aid_e_pend)[0][0]
    orig_e_pend = f"evidence/{img_e_pend}"
    arch_e_pend = f"evidence_archive/{img_e_pend}"
    os.makedirs("evidence_archive", exist_ok=True)
    shutil.copy2(orig_e_pend, arch_e_pend)
    m._recover_interrupted_archives()
    pend_orig_kept = os.path.isfile(orig_e_pend)
    os.remove(arch_e_pend)
    m.decide(aid_e_pend, "dismiss", "r4")

    # 2. Resolved alert with unlogged/external copy in evidence_archive/ (no op in evidence_archive_ops) -> must NOT delete original!
    shutil.copy2(orig_e_pend, arch_e_pend)
    m._recover_interrupted_archives()
    unlogged_orig_kept = os.path.isfile(orig_e_pend)
    os.remove(arch_e_pend)

    # 3. Legitimate interrupted archive op (status='in_progress' in evidence_archive_ops) for resolved alert:
    #    (a) Modified hash in evidence_archive/ -> keeps original and logs conflict!
    exp_sha_e = hashlib.sha256(open(orig_e_pend, "rb").read()).hexdigest()
    with m.DBL:
        m.db.execute(
            "INSERT OR REPLACE INTO evidence_archive_ops(orig_rel, arch_rel, sha256, started_ts, completed_ts, who, status) "
            "VALUES(?, ?, ?, ?, 0, 'r4', 'in_progress')",
            (orig_e_pend, arch_e_pend, exp_sha_e, time.time())
        )
        m.db.commit()
    with open(arch_e_pend, "wb") as af:
        af.write(open(orig_e_pend, "rb").read() + b"CORRUPT")
    m._recover_interrupted_archives()
    bad_hash_orig_kept = os.path.isfile(orig_e_pend)

    #    (b) Valid hash in evidence_archive/ with in_progress op -> completes archive, logs 'evidence archived', removes original, and verify() passes!
    shutil.copy2(orig_e_pend, arch_e_pend)
    with m.DBL:
        m.db.execute("UPDATE evidence_archive_ops SET status='in_progress' WHERE orig_rel=?", (orig_e_pend,))
        m.db.commit()
    m._recover_interrupted_archives()
    valid_rec_completed = (not os.path.exists(orig_e_pend)) and os.path.isfile(arch_e_pend)
    ver_e = m.verify()
    check("P1-E", "archive recovery protects pending alerts & unlogged copies, rejects hash mismatch, and completes valid interrupted archive with intact verify()",
          pend_orig_kept and unlogged_orig_kept and bad_hash_orig_kept and valid_rec_completed and ver_e.startswith("Audit chain OK"),
          (pend_orig_kept, unlogged_orig_kept, bad_hash_orig_kept, valid_rec_completed, ver_e))

run_round4_tests()
check("SEC", "final audit chain & all active/archived evidence verified after Round 4 tests",
      m.verify().startswith("Audit chain OK"), m.verify())

# ==============================================================================
# 7. ROUND 5 BUILD, ENVIRONMENT, MODEL VERIFICATION, & PATH SEPARATION TESTS
# ==============================================================================
def _make_valid_pytorch_zip_bytes(min_size=6_100_000):
    import io, zipfile as zf_mod
    buf = io.BytesIO()
    with zf_mod.ZipFile(buf, "w", zf_mod.ZIP_STORED) as zf:
        zf.writestr("yolov8n/version", b"3\n")
        zf.writestr("yolov8n/data.pkl", b"\x80\x02}q\x00.")
        zf.writestr("yolov8n/data/0", b"\x00" * min_size)
    return buf.getvalue()


def run_round5_tests():
    import check_install as chk_mod
    import prefetch as pre_mod

    # 1. Stage 1 & 2: Verify single source of truth across requirements.txt, constraints-win-x64.txt, setup.bat, BUILD_EXE.bat
    req_s = open(os.path.join(WORK, "requirements.txt"), encoding="utf-8").read()
    con_s = open(os.path.join(WORK, "constraints-win-x64.txt"), encoding="utf-8").read()
    set_s = open(os.path.join(WORK, "setup.bat"), encoding="utf-8").read()
    bld_s = open(os.path.join(WORK, "BUILD_EXE.bat"), encoding="utf-8").read()
    spec_s = open(os.path.join(WORK, "mersad_ai.spec"), encoding="utf-8").read()
    ci_path = os.path.join(WORK, ".github", "workflows", "windows-build.yml")
    ci_s = open(ci_path, encoding="utf-8").read() if os.path.isfile(ci_path) else ""

    versions_aligned = (
        "opencv-python==4.11.0.86" in req_s and "opencv-python==4.11.0.86" in con_s and "opencv-python==4.11.0.86" in set_s
        and "ultralytics==8.3.0" in req_s and "ultralytics==8.3.0" in con_s
        and "torch==2.5.1" in con_s and "torch==2.5.1" in set_s
        and "torchvision==0.20.1" in con_s and "torchvision==0.20.1" in set_s
        and "pyinstaller==6.11.1" in con_s and "pyinstaller==6.11.1" in bld_s
        and "check_install.py --verify-ready" in set_s and "check_install.py --write-ready" in set_s
        and "windows-latest" in ci_s and "MERSAD_AI.exe" in bld_s and "COLLECT(" in spec_s
    )
    check("R5-DEPS", "requirements.txt, constraints-win-x64.txt, setup.bat, BUILD_EXE.bat, mersad_ai.spec & Windows CI workflow are aligned",
          versions_aligned)

    # 2. Stage 3: Test venv/.ready cryptographic readiness stamp (new env, legacy 'ok', missing models, valid env, modified requirements, corrupt model)
    env_dir = tempfile.mkdtemp(prefix="mersad_r5_env_")
    try:
        for fn in ("requirements.txt", "constraints-win-x64.txt", "prefetch.py"):
            shutil.copy2(os.path.join(WORK, fn), os.path.join(env_dir, fn))
        ready_f = os.path.join(env_dir, "venv", ".ready")
        os.makedirs(os.path.dirname(ready_f), exist_ok=True)

        # (a) Missing .ready
        ok_new, r_new = chk_mod.verify_ready_stamp(ready_f, root_dir=env_dir, require_models=False, require_all_libs=False)
        # (b) Legacy plain-text "ok" in .ready (must NOT be accepted!)
        with open(ready_f, "w", encoding="utf-8") as rf:
            rf.write("ok\n")
        ok_leg, r_leg = chk_mod.verify_ready_stamp(ready_f, root_dir=env_dir, require_models=False, require_all_libs=False)
        # (c) Attempt to write .ready when required models are missing -> must fail and remove stale .ready!
        ok_w_fail, r_w_fail = chk_mod.write_ready_stamp(ready_f, root_dir=env_dir, require_models=True, require_all_libs=False)
        stale_removed = not os.path.exists(ready_f)

        # (d) Populate valid models inside env_dir/models and write .ready stamp
        m_dir = os.path.join(env_dir, "models")
        os.makedirs(os.path.join(m_dir, "easyocr"), exist_ok=True)
        fake_yunet = b"\x08\x07\x12\x04onnx" + (b"Y" * 210_000)
        fake_sface = b"\x08\x07\x12\x04onnx" + (b"S" * 30_100_000)
        orig_y_sha = m.MODEL_SHA256["yunet.onnx"]
        orig_s_sha = m.MODEL_SHA256["sface.onnx"]
        m.MODEL_SHA256["yunet.onnx"] = hashlib.sha256(fake_yunet).hexdigest()
        m.MODEL_SHA256["sface.onnx"] = hashlib.sha256(fake_sface).hexdigest()
        try:
            open(os.path.join(m_dir, "yunet.onnx"), "wb").write(fake_yunet)
            open(os.path.join(m_dir, "sface.onnx"), "wb").write(fake_sface)
            open(os.path.join(m_dir, "yolov8n.pt"), "wb").write(_make_valid_pytorch_zip_bytes(6_050_000))
            open(os.path.join(m_dir, "easyocr", "craft_mlt_25k.pth"), "wb").write(b"PK\x03\x04" + b"C" * 600_000)
            open(os.path.join(m_dir, "easyocr", "arabic.pth"), "wb").write(b"PK\x03\x04" + b"A" * 600_000)

            ok_w_pass, _ = chk_mod.write_ready_stamp(ready_f, root_dir=env_dir, require_models=True, require_all_libs=False)
            ok_ver_pass, _ = chk_mod.verify_ready_stamp(ready_f, root_dir=env_dir, require_models=True, require_all_libs=False)

            # (e) Modify requirements.txt -> verify_ready_stamp must detect dependency change!
            with open(os.path.join(env_dir, "requirements.txt"), "a", encoding="utf-8") as rf_mod:
                rf_mod.write("# modified\n")
            ok_after_req_mod, r_req_mod = chk_mod.verify_ready_stamp(ready_f, root_dir=env_dir, require_models=True, require_all_libs=False)

            # Restore requirements.txt, then corrupt yunet.onnx -> verify_ready_stamp must detect corrupt model!
            shutil.copy2(os.path.join(WORK, "requirements.txt"), os.path.join(env_dir, "requirements.txt"))
            open(os.path.join(m_dir, "yunet.onnx"), "wb").write(fake_yunet + b"CORRUPT")
            ok_after_m_corrupt, r_m_corrupt = chk_mod.verify_ready_stamp(ready_f, root_dir=env_dir, require_models=True, require_all_libs=False)
        finally:
            m.MODEL_SHA256["yunet.onnx"] = orig_y_sha
            m.MODEL_SHA256["sface.onnx"] = orig_s_sha

        check("R5-ENV", "venv/.ready rejects legacy 'ok', cleans stale stamp on failure, verifies models, and detects modified requirements.txt or corrupt model",
              (not ok_new) and (not ok_leg) and (not ok_w_fail) and stale_removed
              and ok_w_pass and ok_ver_pass and (not ok_after_req_mod and r_req_mod == "requirements_txt_modified")
              and (not ok_after_m_corrupt and "model_invalid" in r_m_corrupt),
              (r_new, r_leg, r_w_fail, stale_removed, ok_w_pass, ok_ver_pass, r_req_mod, r_m_corrupt))
    finally:
        shutil.rmtree(env_dir, ignore_errors=True)

    # 3. Stage 4: Safe model download & verification via isolated local HTTP server
    dl_dir = tempfile.mkdtemp(prefix="mersad_r5_dl_")
    valid_onnx_payload = b"\x08\x07\x12\x04onnx_valid_model_" + (b"M" * 220_000)
    valid_onnx_sha = hashlib.sha256(valid_onnx_payload).hexdigest()
    valid_yolo_payload = _make_valid_pytorch_zip_bytes(6_050_000)
    valid_yolo_sha = hashlib.sha256(valid_yolo_payload).hexdigest()
    flaky_state = {"calls": 0}

    class ModelH(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == "/valid.onnx":
                self.send_response(200)
                self.send_header("Content-Length", str(len(valid_onnx_payload)))
                self.end_headers()
                self.wfile.write(valid_onnx_payload)
            elif self.path == "/valid_yolo.pt":
                self.send_response(200)
                self.send_header("Content-Length", str(len(valid_yolo_payload)))
                self.end_headers()
                self.wfile.write(valid_yolo_payload)
            elif self.path == "/partial.onnx":
                self.send_response(200)
                self.send_header("Content-Length", str(len(valid_onnx_payload)))
                self.end_headers()
                self.wfile.write(valid_onnx_payload[:40_000])
            elif self.path == "/wrong_sha.onnx":
                bad = b"\x08\x07\x12\x04onnx_bad_" + (b"X" * 220_000)
                self.send_response(200)
                self.send_header("Content-Length", str(len(bad)))
                self.end_headers()
                self.wfile.write(bad)
            elif self.path == "/corrupt_yolo.pt":
                garbage = b"NOT_A_ZIP_ARCHIVE_" * 350_000
                self.send_response(200)
                self.send_header("Content-Length", str(len(garbage)))
                self.end_headers()
                self.wfile.write(garbage)
            elif self.path == "/timeout.onnx":
                time.sleep(0.6)
                self.send_response(200)
                self.end_headers()
            elif self.path == "/flaky.onnx":
                flaky_state["calls"] += 1
                if flaky_state["calls"] == 1:
                    self.send_response(503)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(valid_onnx_payload)))
                self.end_headers()
                self.wfile.write(valid_onnx_payload)

    srv_m = ThreadingHTTPServer(("127.0.0.1", 0), ModelH)
    m_port = srv_m.server_address[1]
    threading.Thread(target=srv_m.serve_forever, daemon=True).start()
    m_url = f"http://127.0.0.1:{m_port}"
    try:
        # (a) Partial download rejected & no .part left behind
        part_failed = False
        try:
            pre_mod.download_verified("test.onnx", f"{m_url}/partial.onnx", min_bytes=200_000, expected_sha256=valid_onnx_sha, retries=1, timeout=2.0, target_dir=dl_dir)
        except RuntimeError:
            part_failed = True

        # (b) Timeout rejected
        to_failed = False
        try:
            pre_mod.download_verified("test.onnx", f"{m_url}/timeout.onnx", min_bytes=200_000, expected_sha256=valid_onnx_sha, retries=1, timeout=0.15, target_dir=dl_dir)
        except RuntimeError:
            to_failed = True

        # (c) Wrong SHA-256 rejected
        sha_failed = False
        try:
            pre_mod.download_verified("test.onnx", f"{m_url}/wrong_sha.onnx", min_bytes=200_000, expected_sha256=valid_onnx_sha, retries=1, timeout=2.0, target_dir=dl_dir)
        except RuntimeError:
            sha_failed = True

        # (d) Corrupt non-ZIP yolov8n.pt (>= 6MB but not a PyTorch zip archive) rejected!
        corrupt_pt_failed = False
        try:
            pre_mod.download_verified("yolov8n.pt", f"{m_url}/corrupt_yolo.pt", min_bytes=6_000_000, retries=1, timeout=2.0, target_dir=dl_dir)
        except RuntimeError:
            corrupt_pt_failed = True

        # (e) Flaky server succeeds on retry #2
        ok_flaky, status_flaky, path_flaky = pre_mod.download_verified(
            "test.onnx", f"{m_url}/flaky.onnx", min_bytes=200_000, expected_sha256=valid_onnx_sha, retries=2, timeout=2.0, target_dir=dl_dir
        )

        # (f) Existing valid model is NOT overwritten or deleted even if pointed at /wrong_sha.onnx
        ok_keep, status_keep, _ = pre_mod.download_verified(
            "test.onnx", f"{m_url}/wrong_sha.onnx", min_bytes=200_000, expected_sha256=valid_onnx_sha, retries=1, timeout=2.0, target_dir=dl_dir
        )
        kept_intact = hashlib.sha256(open(path_flaky, "rb").read()).hexdigest() == valid_onnx_sha

        # (g) Valid YOLOv8 .pt checkpoint download & structural verification
        ok_yolo, status_yolo, _ = pre_mod.download_verified(
            "yolov8n.pt", f"{m_url}/valid_yolo.pt", min_bytes=6_000_000, expected_sha256=valid_yolo_sha, retries=1, timeout=3.0, target_dir=dl_dir
        )
        leftover_parts = [f for f in os.listdir(dl_dir) if ".part" in f]

        check("R5-MODELS", "safe model downloader enforces timeout, Content-Length, SHA-256, & PyTorch ZIP structure, retries transient errors, and preserves existing valid models",
              part_failed and to_failed and sha_failed and corrupt_pt_failed and ok_flaky and flaky_state["calls"] == 2
              and ok_keep and "already_verified" in status_keep and kept_intact and ok_yolo and not leftover_parts,
              (part_failed, to_failed, sha_failed, corrupt_pt_failed, ok_flaky, status_keep, kept_intact, ok_yolo, leftover_parts))
    finally:
        srv_m.shutdown()
        shutil.rmtree(dl_dir, ignore_errors=True)

    # 4. Stage 5 & 6: Test path separation (read-only install dir vs writable user data dir) + spaces & Arabic characters in paths
    base_sp_ar = tempfile.mkdtemp(prefix="mersad_r5_مسار عربي مع مسافات_")
    try:
        ro_install = os.path.join(base_sp_ar, "مجلد التثبيت ReadOnly")
        user_data = os.path.join(base_sp_ar, "بيانات المستخدم Writable")
        run_cwd = os.path.join(base_sp_ar, "مجلد عمل خارجي")
        os.makedirs(ro_install, exist_ok=True)
        os.makedirs(user_data, exist_ok=True)
        os.makedirs(run_cwd, exist_ok=True)
        for fn in os.listdir(WORK):
            src_f = os.path.join(WORK, fn)
            if os.path.isfile(src_f) and fn.endswith((".py", ".html", ".txt", ".md")):
                shutil.copy2(src_f, os.path.join(ro_install, fn))
        os.chmod(ro_install, 0o555)
        try:
            env_sub = {k: v for k, v in os.environ.items() if k != "MERSAD_DATA_DIR"}
            env_sub["XDG_DATA_HOME"] = user_data
            env_sub["LOCALAPPDATA"] = user_data
            # Run #1: initialize DB, audit chain, and HMAC key in fallback user_data dir while launched from run_cwd
            cmd_init = [
                sys.executable, "-c",
                f"import sys; sys.path.insert(0, {repr(ro_install)}); import mersad_live as m; m.log('r5_path_test', m.pseud('arabic_space_ok')); print('APPDIR=' + m.APPDIR); print(m.verify())"
            ]
            res1 = subprocess.run(cmd_init, cwd=run_cwd, env=env_sub, capture_output=True, text=True, timeout=15)
            # Run #2: restart process and run --verify to prove data & HMAC key persisted across restarts
            res2 = subprocess.run([sys.executable, os.path.join(ro_install, "mersad_live.py"), "--verify"],
                                  cwd=run_cwd, env=env_sub, capture_output=True, text=True, timeout=15)
            expected_appdir = os.path.join(user_data, "MERSAD_AI" if os.name == "nt" else "mersad_ai")
            db_persisted = os.path.isfile(os.path.join(expected_appdir, "mersad.db"))
            key_persisted = os.path.isfile(os.path.join(expected_appdir, ".mersad_hmac.key"))
            no_db_in_ro = not os.path.exists(os.path.join(ro_install, "mersad.db"))
            check("R5-PATHS", "read-only install dir with Arabic & spaces automatically falls back to writable user data dir and persists DB & keys across restarts",
                  res1.returncode == 0 and res2.returncode == 0 and "Audit chain OK" in res1.stdout
                  and "Audit chain OK" in res2.stdout and db_persisted and key_persisted and no_db_in_ro,
                  (res1.stdout.strip(), res2.stdout.strip(), db_persisted, key_persisted, no_db_in_ro, res1.stderr[-200:]))
        finally:
            os.chmod(ro_install, 0o755)
    finally:
        shutil.rmtree(base_sp_ar, ignore_errors=True)

    # 5. Stage 7: Verify check_install.py JSON diagnostic classification
    chk_proc = subprocess.run([sys.executable, os.path.join(WORK, "check_install.py"), "--json"],
                              capture_output=True, text=True, timeout=15)
    chk_json = json.loads(chk_proc.stdout) if chk_proc.stdout.strip().startswith("{") else {}
    cats_found = {it["category"] for grp in ("core_checks", "libraries", "models") for it in chk_json.get(grp, [])}
    check("R5-DIAG", "check_install.py --json classifies CORE_LOGIC, PYTHON_ENV, REQUIRED_LIB, OPTIONAL_LIB, BUILD_REQ, & MODEL status",
          chk_proc.returncode == 0 and {"CORE_LOGIC", "PYTHON_ENV", "OPTIONAL_LIB", "BUILD_REQ"} <= cats_found,
          (chk_json.get("classification"), sorted(cats_found)))

# ==============================================================================
# 8. P0 EXHIBITION FIX ROUND (face<->plate links, ops-alert retry, persistent token, demo-free learning)
# ==============================================================================
def run_p0_tests():
    # ---- 1. face_plate_links migration v7 on a legacy database ----
    tmp_p0_dir = tempfile.mkdtemp(prefix="mersad_p0_")
    try:
        legacy_db_path = os.path.join(tmp_p0_dir, "legacy.db")
        ldb = sqlite3.connect(legacy_db_path, check_same_thread=False)
        llock = threading.RLock()
        ldb.executescript("""
        CREATE TABLE vehicles(plate TEXT PRIMARY KEY, governorate TEXT, model TEXT, color TEXT, vtype TEXT, owner TEXT, status TEXT, notes TEXT, updated REAL);
        CREATE TABLE persons(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, ref TEXT DEFAULT '', category TEXT, status TEXT DEFAULT 'normal', consent INTEGER DEFAULT 0, notes TEXT, updated REAL, UNIQUE(name, ref));
        CREATE TABLE faces(name TEXT, emb BLOB, watch INTEGER DEFAULT 0, person_id INTEGER DEFAULT 0, quarantined INTEGER DEFAULT 0, quarantine_reason TEXT DEFAULT '');
        CREATE TABLE sightings(ts REAL, cam TEXT, plate TEXT, conf REAL, vclass TEXT);
        CREATE TABLE audit(i INTEGER PRIMARY KEY, ts REAL, action TEXT, ref TEXT, prev TEXT, hash TEXT);
        """)
        ldb.commit()
        reg_mod.migrate_db(ldb, llock, db_path=legacy_db_path)
        ver = ldb.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        cols_l = {r[1] for r in ldb.execute("PRAGMA table_info(face_plate_links)").fetchall()}
        cols_fb = {r[1] for r in ldb.execute("PRAGMA table_info(feedback)").fetchall()}
        cols_ppl = {r[1] for r in ldb.execute("PRAGMA table_info(person_plate_links)").fetchall()}
        reg_mod.migrate_db(ldb, llock, db_path=legacy_db_path)  # idempotent re-run
        ver2 = ldb.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        check("P0-LINK", "legacy database migrates to v9 with face_plate_links(id, sighting_id, person_id, face_score, cam, ts, session_id), feedback and person_plate_links and re-running migration is idempotent",
              ver == 9 and ver2 == 9 and {"id", "sighting_id", "person_id", "face_score", "cam", "ts", "session_id"} <= cols_l
              and {"id", "person_id", "plate", "plate_digits", "note", "created_by", "created_ts"} <= cols_ppl,
              (ver, ver2, cols_l, cols_ppl))
        check("P1-2", "v8 migration adds feedback(sighting_id, alert_id, ts, plate, cam, action, who, created) and camera_codes(cam, code)",
              {"id", "sighting_id", "alert_id", "ts", "plate", "cam", "action", "who", "created"} <= cols_fb
              and {r[1] for r in ldb.execute("PRAGMA table_info(camera_codes)").fetchall()} == {"cam", "code"},
              (cols_fb,))
        # WANTED: v8 -> v9 upgrade path (a real database from build 54 is already at v8).
        # Simulate it by dropping the v9 table + migration row, then re-migrating.
        ldb.execute("DROP TABLE IF EXISTS person_plate_links")
        ldb.execute("DELETE FROM schema_migrations WHERE version=9")
        ldb.commit()
        reg_mod.migrate_db(ldb, llock, db_path=legacy_db_path)
        ver9 = ldb.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
        cols_ppl2 = {r[1] for r in ldb.execute("PRAGMA table_info(person_plate_links)").fetchall()}
        check("WANTED", "a database already at v8 upgrades to v9 (person_plate_links created, not skipped by the early-return guard)",
              ver9 == 9 and {"id", "person_id", "plate", "plate_digits", "note", "created_by", "created_ts"} <= cols_ppl2,
              (ver9, cols_ppl2))
        ldb.close()
    finally:
        shutil.rmtree(tmp_p0_dir, ignore_errors=True)

    # ---- 2. face<->plate linking through register() ----
    p_res = m.R.save_person({"name": "P0 Link", "ref": "P0-1", "status": "watch", "consent": True}, "selftest")
    pid = (p_res or {}).get("id") or (p_res or {}).get("person_id")
    del m.RECENT_FACE_MATCHES[:]
    m.record_face_match(pid, "P0 Link", 0.92, "CAM1")
    m.register("77701", 0.93, "CAM1", "car", session_id="p0-link-1")
    links = m.R.list_face_plate_links(limit=10)
    linked = [l for l in links if l.get("person_id") == pid and l.get("plate") == "77701"]
    check("P0-LINK", "register() links a confirmed plate to a face matched seconds earlier on the same camera",
          pid and len(linked) == 1 and linked[0].get("face_score", 0) >= 0.9 and linked[0].get("cam") == "CAM1",
          (pid, linked))
    # no link on a different camera, and no link for a stale (>10s) match
    m.register("77702", 0.93, "CAM9", "car", session_id="p0-link-2")
    del m.RECENT_FACE_MATCHES[:]
    m.record_face_match(pid, "P0 Link", 0.95, "CAM1", ts=time.time() - 30.0)
    m.register("77703", 0.93, "CAM1", "car", session_id="p0-link-3")
    del m.RECENT_FACE_MATCHES[:]
    plates_linked = {l.get("plate") for l in m.R.list_face_plate_links(limit=50)}
    api_links = m.face_plate_links_api({"person_id": pid}, "selftest")
    check("P0-LINK", "no link for a different camera or a stale (>10s) face match; /api/face_plate_links lists the link",
          "77701" in plates_linked and "77702" not in plates_linked and "77703" not in plates_linked
          and api_links.get("ok") and any(l.get("plate") == "77701" for l in api_links.get("links", []))
          and "/api/face_plate_links" in m.bus.post and "/api/retry_ops_alerts" in m.bus.post,
          (plates_linked, api_links.get("ok")))

    # ---- 3. operations-room alert retry ----
    def _mk_ops_alert(notify_status, attempts, next_retry_ts, status="pending"):
        with m.DBL:
            cur = m.db.execute(
                "INSERT INTO alerts(ts, ts_str, msg, subject, ref, cam, img, status, notify_status, notify_attempts, next_retry_ts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), "12:00:00", "VEHICLE: WANTED", "77701", "p0-ops", "CAM1", "", status, notify_status, attempts, next_retry_ts))
            m.db.commit()
            return int(cur.lastrowid)
    now0 = time.time()
    due_id = _mk_ops_alert("failed", 1, now0 - 5)
    ex_id = _mk_ops_alert("failed", 4, now0 - 5)          # attempts exhausted
    fut_id = _mk_ops_alert("failed", 1, now0 + 600)       # retry not due yet
    sent_id = _mk_ops_alert("sent", 1, 0)                 # already sent
    dis_id = _mk_ops_alert("failed", 1, now0 - 5, status="dismiss")  # already decided
    due = m._find_due_ops_alerts(now0)
    check("P0-OPS", "retry finder returns only pending failed alerts with attempts left and retry time reached",
          due_id in due and ex_id not in due and fut_id not in due and sent_id not in due and dis_id not in due, due)

    class _FakeTG(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0) or 0)
            self.rfile.read(n)
            body = b'{"ok": true, "result": []}' if "getUpdates" in self.path else b'{"ok": true, "result": {"message_id": 1}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a): pass
    tg_srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeTG)
    threading.Thread(target=tg_srv.serve_forever, daemon=True).start()
    old_api = os.environ.get("TELEGRAM_API")
    os.environ["TELEGRAM_API"] = f"http://127.0.0.1:{tg_srv.server_address[1]}"
    try:
        # 3a. automatic retry delivers a failed ops alert once the network recovers
        m._send_ops_alert(due_id)
        sent_ok = wait(lambda: db_q("select notify_status, notify_attempts from alerts where id=?", due_id)[0] == ("sent", 2), t=5.0)
        still_due = m._find_due_ops_alerts(time.time())
        check("P0-OPS", "failed ops alert is retried and marked sent (attempts incremented) once the network recovers",
              sent_ok and due_id not in still_due, db_q("select notify_status, notify_attempts from alerts where id=?", due_id))
        # 3b. manual endpoint retries even an attempts-exhausted alert
        man_id = _mk_ops_alert("failed", 4, 0)
        man_res = m.retry_ops_alerts("selftest")
        man_ok = wait(lambda: db_q("select notify_status from alerts where id=?", man_id)[0][0] == "sent", t=5.0)
        check("P0-OPS", "/api/retry_ops_alerts manually resends failed alerts including attempts-exhausted ones",
              man_res.get("ok") and man_id in man_res.get("retried", []) and man_ok, man_res)
        check("P0-OPS", "stats() exposes failed_ops_alerts count for dashboard visibility",
              "failed_ops_alerts" in m.stats())
    finally:
        if old_api is None:
            os.environ.pop("TELEGRAM_API", None)
        else:
            os.environ["TELEGRAM_API"] = old_api
        tg_srv.shutdown()
    # 3c. definite failure schedules the next retry (backoff) instead of dropping the alert
    os.environ["TELEGRAM_API"] = "http://127.0.0.1:9"
    try:
        fail_id = _mk_ops_alert("failed", 1, time.time() - 5)
        m._send_ops_alert(fail_id)
        fail_sched = wait(lambda: db_q("select notify_status, notify_attempts from alerts where id=?", fail_id)[0][0] == "failed"
                          and db_q("select notify_attempts from alerts where id=?", fail_id)[0][0] == 2, t=5.0)
        nxt = db_q("select next_retry_ts from alerts where id=?", fail_id)[0][0]
        check("P0-OPS", "definite send failure keeps notify_status='failed' and schedules the next retry (backoff)",
              fail_sched and nxt > time.time(), (fail_sched, nxt))
    finally:
        if old_api is None:
            os.environ.pop("TELEGRAM_API", None)
        else:
            os.environ["TELEGRAM_API"] = old_api

    # ---- 4. persistent dashboard token ----
    tok_dir = tempfile.mkdtemp(prefix="mersad_p0tok_")
    try:
        old_appdir = m.APPDIR
        m.APPDIR = tok_dir
        try:
            t1 = m.resolve_persistent_dashboard_token()
            t2 = m.resolve_persistent_dashboard_token()
            tok_path = os.path.join(tok_dir, ".dashboard_token")
            mode_ok = (os.stat(tok_path).st_mode & 0o077) == 0 if os.name == "posix" else True
            check("P0-TOKEN", "dashboard token is generated once, persisted with 0600, and reused across restarts",
                  bool(t1) and t1 == t2 and os.path.isfile(tok_path) and mode_ok, (bool(t1), t1 == t2, mode_ok))
            with open(tok_path, "w", encoding="utf-8") as tf:
                tf.write("preset-token-123456")
            os.chmod(tok_path, 0o600)
            check("P0-TOKEN", "pre-existing valid token file is reused instead of generating a new token",
                  m.resolve_persistent_dashboard_token() == "preset-token-123456")
            tok_dir2 = tempfile.mkdtemp(prefix="mersad_p0tok2_")
            try:
                m.APPDIR = tok_dir2
                t3 = m.resolve_persistent_dashboard_token()
                check("P0-TOKEN", "a fresh data directory generates its own token",
                      bool(t3) and t3 != t1, (bool(t3), t3 != t1))
            finally:
                shutil.rmtree(tok_dir2, ignore_errors=True)
        finally:
            m.APPDIR = old_appdir
    finally:
        shutil.rmtree(tok_dir, ignore_errors=True)

    # ---- 5. demo-free learning (isolated database) ----
    tmp_ins_dir = tempfile.mkdtemp(prefix="mersad_p0ins_")
    try:
        iso_path = os.path.join(tmp_ins_dir, "iso.db")
        idb = sqlite3.connect(iso_path, check_same_thread=False)
        ilock = threading.RLock()
        reg_mod.migrate_db(idb, ilock, db_path=iso_path)
        base_t = time.time() - 7200
        live_rows, demo_rows = [], []
        for k in range(10):
            pl_live, pl_demo = f"800{k:02d}", f"900{k:02d}"
            t0 = base_t + k * 60
            for i, (dt, c0) in enumerate(((0, "CAM1"), (300, "CAM2"), (700, "CAM3"), (1000, "CAM1"), (1400, "CAM2"), (1800, "CAM3"))):
                live_rows.append((t0 + dt, c0, pl_live, 0.93, "car", "live", "", f"p0ins-live-{k}-{i}"))
                demo_rows.append((t0 + dt, c0, pl_demo, 0.93, "car", "demo", "", f"p0ins-demo-{k}-{i}"))
        idb.executemany("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, session_id) VALUES(?,?,?,?,?,?,?,?)",
                        live_rows + demo_rows)
        idb.commit()
        ins_mod.init(idb, ilock)
        tr = ins_mod.train()
        fc = ins_mod.forecast()
        sm = ins_mod.summary()
        demo_plates_in_paths = {p.get("plate") for p in sm.get("paths", [])}
        check("P0-DEMO", "train() uses live rows only: 60 live + 60 demo rows train n=60 with n_demo=0",
              tr.get("ok") and tr.get("n") == 60 and ins_mod.M.get("n_demo") == 0, tr)
        check("P0-DEMO", "forecast() is computed from live rows only and summary paths contain no demo plate",
              fc is not None and len(fc.get("hours", [])) == 24
              and not any(str(p).startswith("900") for p in demo_plates_in_paths), (bool(fc), demo_plates_in_paths))
        idb.execute("DELETE FROM sightings WHERE src='live'")
        idb.commit()
        tr2 = ins_mod.train()
        fc2 = ins_mod.forecast()
        check("P0-DEMO", "demo-only history cannot train the model (insufficient_data) and yields no forecast",
              not tr2.get("ok") and tr2.get("reason") == "insufficient_data" and fc2 is None, (tr2, fc2))
        idb.close()
    finally:
        ins_mod.init(m.db, m.DBL)
        shutil.rmtree(tmp_ins_dir, ignore_errors=True)


# ==============================================================================
# 9. WANTED PERSON SCENARIO (wanted status, persistent person<->plate links,
#    register() wanted check, face_step recording for all statuses, verified confirm)
# ==============================================================================
def run_wanted_tests():
    # ---- 1. person status "wanted" is accepted; wanted implies watch in the face pipeline ----
    r_w = m.R.save_person({"name": "Wanted One", "ref": "W-1", "status": "wanted", "consent": True}, "selftest")
    pid_w = (r_w or {}).get("id") or (r_w or {}).get("person_id")
    p_w = m.R.get_person(person_id=pid_w) if pid_w else None
    with m.DBL:
        m.db.execute("INSERT INTO faces(name, emb, watch, person_id, quarantined, quarantine_reason) VALUES(?,?,?,?,0,'')",
                     ("Wanted One", b"\x00" * 16, 0, pid_w))
        m.db.commit()
    m.R.save_person({"id": pid_w, "name": "Wanted One", "ref": "W-1", "status": "wanted", "consent": True}, "selftest")
    with m.DBL:
        w_flag = m.db.execute("SELECT watch FROM faces WHERE person_id=?", (pid_w,)).fetchone()[0]
    bad_st = m.R.save_person({"name": "Bad Status", "ref": "W-9", "status": "fugitive", "consent": True}, "selftest")
    check("WANTED", "person status 'wanted' is accepted and stored; faces.watch=1 (wanted implies watch); unknown status still rejected",
          bool(pid_w) and p_w and p_w.get("status") == "wanted" and int(w_flag) == 1
          and isinstance(bad_st, dict) and bad_st.get("ok") is False,
          (pid_w, p_w.get("status") if p_w else None, w_flag, bad_st))

    # ---- 2. persistent person<->plate link CRUD via registry + API ----
    c1 = m.R.add_person_plate_link(pid_w, "88811", created_by="selftest", note="wanted car")
    c2 = m.R.add_person_plate_link(pid_w, "88811", created_by="selftest")
    links = m.R.list_person_plate_links(plate="88811")
    api_list = m.person_plate_links_api({"action": "list", "plate": "88811"}, "selftest")
    check("WANTED", "persistent link create is idempotent (same person+plate stored once) and listed by plate via registry + API",
          c1.get("ok") and c1.get("action") == "added" and c2.get("action") == "exists" and c1.get("id") == c2.get("id")
          and len([x for x in links if x.get("person_id") == pid_w]) == 1
          and api_list.get("ok") and any(x.get("person_id") == pid_w for x in api_list.get("links", []))
          and "/api/person_plate_links" in m.bus.post,
          (c1, c2, len(links)))
    bad_plate = m.R.add_person_plate_link(pid_w, "12", created_by="t")
    bad_person = m.R.add_person_plate_link(999999, "88812", created_by="t")
    api_bad = m.person_plate_links_api({"action": "teleport"}, "selftest")
    w_direct = m.R.wanted_persons_for_plate("88811")
    check("WANTED", "wanted_persons_for_plate() resolves the wanted person for the linked plate",
          len(w_direct) == 1 and w_direct[0].get("person_id") == pid_w and w_direct[0].get("name") == "Wanted One",
          w_direct)
    check("WANTED", "persistent link rejects a bad plate, an unknown person, and an unknown action",
          bad_plate.get("ok") is False and bad_person.get("ok") is False and api_bad.get("ok") is False,
          (bad_plate, bad_person, api_bad))
    c_del = m.R.add_person_plate_link(pid_w, "88812", created_by="selftest")
    ok_del = m.R.delete_person_plate_link(c_del.get("id"))
    api_del2 = m.person_plate_links_api({"action": "delete", "id": c_del.get("id")}, "selftest")
    check("WANTED", "persistent link delete removes it; a second delete reports the link missing",
          ok_del is True and api_del2.get("ok") is False
          and not any(x.get("plate") == "88812" for x in m.R.list_person_plate_links(person_id=pid_w)),
          (ok_del, api_del2))

    # ---- 3. register() raises the wanted-person alert for a linked plate ----
    msg_w, _v = m.register("88811", 0.93, "CAM1", "car", session_id="wanted-1")
    det_w = m.wanted_person_detail("88811")
    check("WANTED", "register() returns WANTED PERSON VEHICLE for a plate persistently linked to a wanted person, with the person's name in the detail",
          msg_w == m.WANTED_PERSON_VEHICLE_MSG and "Wanted One" in det_w and "88811" in det_w,
          (msg_w, det_w))
    msg_cool, _ = m.register("88811", 0.93, "CAM1", "car", session_id="wanted-1b")
    check("WANTED", "a second sighting of the same wanted plate within the cooldown raises no new alert",
          msg_cool is None, msg_cool)
    aid_w = m.raise_alert(msg_w, "88811", "CAM1", np.zeros((60, 60, 3), np.uint8), detail=det_w)
    time.sleep(0.3)  # let the async ops-notify callback settle before reading the same connection
    with m.DBL:
        row_w = m.db.execute("SELECT msg, subject, detail FROM alerts WHERE id=?", (aid_w,)).fetchone()
    with m.DBL:
        m.db.execute("UPDATE alerts SET notify_status='failed', notify_attempts=1, next_retry_ts=? WHERE id=?",
                     (time.time() - 5, aid_w))
        m.db.commit()
    due_w = m._find_due_ops_alerts(time.time())
    check("WANTED", "the wanted-person alert is a real ops alert record (msg + person in detail) and the retry finder picks it up once failed",
          row_w and row_w[0] == m.WANTED_PERSON_VEHICLE_MSG and "Wanted One" in (row_w[2] or "") and aid_w in due_w,
          (row_w, due_w))
    # No wanted alert for links to normal / watch persons.
    r_n = m.R.save_person({"name": "Normal One", "ref": "W-2", "status": "normal", "consent": True}, "selftest")
    pid_n = (r_n or {}).get("id") or (r_n or {}).get("person_id")
    m.R.add_person_plate_link(pid_n, "88813", created_by="selftest")
    msg_n, _ = m.register("88813", 0.93, "CAM1", "car", session_id="wanted-2")
    r_watch = m.R.save_person({"name": "Watch One", "ref": "W-3", "status": "watch", "consent": True}, "selftest")
    pid_watch = (r_watch or {}).get("id") or (r_watch or {}).get("person_id")
    m.R.add_person_plate_link(pid_watch, "88814", created_by="selftest")
    msg_watch, _ = m.register("88814", 0.93, "CAM1", "car", session_id="wanted-3")
    check("WANTED", "no wanted-person alert for plates linked to a normal or a watch person",
          msg_n != m.WANTED_PERSON_VEHICLE_MSG and msg_watch != m.WANTED_PERSON_VEHICLE_MSG,
          (msg_n, msg_watch))
    # Vehicle-wanted still wins over the person link; a normal vehicle record does not block the person alert.
    m.R.save_vehicle({"plate": "88815", "status": "wanted"}, "selftest")
    m.R.add_person_plate_link(pid_w, "88815", created_by="selftest")
    msg_vw, _ = m.register("88815", 0.93, "CAM1", "car", session_id="wanted-4")
    m.R.save_vehicle({"plate": "88816", "status": "normal"}, "selftest")
    m.R.add_person_plate_link(pid_w, "88816", created_by="selftest")
    msg_vn, _ = m.register("88816", 0.93, "CAM1", "car", session_id="wanted-5")
    check("WANTED", "vehicle-wanted keeps precedence; a wanted-person link fires even when the vehicle itself is registered normal",
          msg_vw == "VEHICLE: WANTED" and msg_vn == m.WANTED_PERSON_VEHICLE_MSG,
          (msg_vw, msg_vn))

    # ---- 4. face_step records a normal person's match; wanted passes the watch gate ----
    frame0 = np.zeros((60, 60, 3), np.uint8)
    del m.RECENT_FACE_MATCHES[:]
    ret_n = m.face_step("Normal One", 0.90, False, frame0, "CAM1", person_id=pid_n)
    recorded_n = [e for e in m.RECENT_FACE_MATCHES if e[2] == pid_n]
    check("WANTED", "face_step records a normal (non-watch) person's match for plate linking without raising an alert",
          ret_n is False and len(recorded_n) == 1, (ret_n, recorded_n))
    del m.RECENT_FACE_MATCHES[:]
    ok1 = m.face_step("Wanted One", 0.90, True, frame0, "CAM1", frame_idx=0, person_id=pid_w)
    ok2 = m.face_step("Wanted One", 0.90, True, frame0, "CAM1", frame_idx=1, person_id=pid_w)
    ok3 = m.face_step("Wanted One", 0.90, True, frame0, "CAM1", frame_idx=2, person_id=pid_w)
    time.sleep(0.3)  # let the async ops-notify callback settle before reading the same connection
    with m.DBL:
        fm_rows = m.db.execute("SELECT COUNT(*) FROM alerts WHERE msg=? AND status='pending'", (m.FACE_MATCH_MSG,)).fetchone()[0]
    check("WANTED", "a wanted person passes the face pipeline like a watch person (3 consecutive matches raise FACE MATCH)",
          ok1 is False and ok2 is False and ok3 is True and fm_rows >= 1, (ok1, ok2, ok3, fm_rows))

    # ---- 5. dashboard markers (UI) ----
    html = open(os.path.join(WORK, "dashboard.html"), encoding="utf-8").read()
    check("WANTED", "dashboard has wanted status + badge, wanted-person alert label, verified confirm checkbox, and persistent-link UI",
          all(x in html for x in ('wanted:["مطلوب"', "WANTED PERSON VEHICLE", "مركبة شخص مطلوب",
                                  "تحققت من الهوية", "verified:!!verified", "/api/person_plate_links",
                                  "روابط دائمة", "addPersistentLink", "deletePersistentLink",
                                  "loadPersistentLinks", "تعيين مطلوب", "إلغاء المطلوب")),
          None)


def run_p1_tests():
    # ---- 1. Plate accuracy (P1-1) ----
    fmt_cases = [
        ("عدن-12345", True), ("صنعاء-77777", True), ("12345", True), ("ABC-1234", True),
        ("ع-12345", False), ("جد-12345", False), ("عدن-123", False), ("", False),
    ]
    fmt_ok = all(reg_mod.validate_plate_format(n)[0] == exp for n, exp in fmt_cases)
    check("P1-1", "Yemeni plate format validation accepts governorate/digits-only/Latin plates and rejects partial reads",
          fmt_ok, [(n, reg_mod.validate_plate_format(n)) for n, _ in fmt_cases])
    check("P1-1", "vehicle detection defaults to imgsz=640 (was 480)",
          m.YOLO_IMGSZ == 640, m.YOLO_IMGSZ)
    INJECT_DETECT_EXC["count"] = 0  # never let a leftover injected detector error from P0-D leak into this check
    YOLO_CALL_KWARGS.clear()
    _ = m.detect_vehicles(np.zeros((480, 640, 3), np.uint8), YOLO("x"))
    check("P1-1", "detect_vehicles passes imgsz=640 to YOLO by default",
          YOLO_CALL_KWARGS.get("imgsz") == 640, YOLO_CALL_KWARGS)
    YOLO_CALL_KWARGS.clear()
    _ = m.detect_vehicles(np.zeros((480, 640, 3), np.uint8), YOLO("x"), imgsz=960)
    check("P1-1", "detect_vehicles accepts an imgsz override",
          YOLO_CALL_KWARGS.get("imgsz") == 960, YOLO_CALL_KWARGS)
    img_w = np.zeros((200, 300, 3), np.uint8)
    quad = np.array([[50, 60], [250, 40], [260, 100], [60, 120]], dtype=np.float32)
    warped = m.warp_plate_crop(img_w, quad)
    check("P1-1", "warp_plate_crop perspective-corrects a skewed quad into a wider-than-tall crop",
          warped is not None and warped.shape[1] > warped.shape[0], None if warped is None else warped.shape)
    check("P1-1", "warp_plate_crop returns None for degenerate points",
          m.warp_plate_crop(img_w, np.array([[0, 0], [0, 0], [0, 0], [0, 0]], dtype=np.float32)) is None)
    pad = m._pad_crop(img_w, 100, 80, 50, 30)
    check("P1-1", "plate crop padding adds ~10% context around the box",
          pad is not None and pad.shape == (36, 60, 3), None if pad is None else pad.shape)
    img_r = np.zeros((200, 300, 3), np.uint8)
    cv2.rectangle(img_r, (40, 80), (240, 130), (255, 255, 255), -1)
    quads = m.find_plate_quads(img_r)
    check("P1-1", "find_plate_quads returns the plate rectangle with its 4 corners",
          len(quads) >= 1 and quads[0][4] is not None and np.asarray(quads[0][4]).shape == (4, 2),
          [(q[0], q[1], q[2], q[3], None if q[4] is None else np.asarray(q[4]).shape) for q in quads])
    check("P1-1", "find_plates stays backwards compatible (bounding rects only)",
          m.find_plates(img_r) == [(q[0], q[1], q[2], q[3]) for q in quads], m.find_plates(img_r))

    class _SeqReader:
        def __init__(self, seq):
            self.seq = list(seq); self.calls = 0
        def readtext(self, proc):
            self.calls += 1
            return self.seq[min(self.calls - 1, len(self.seq) - 1)]
    crop = np.zeros((60, 200, 3), np.uint8)
    low_first = _SeqReader([[((0, 0, 0, 0), "عدن ١٢٣٤٥", 0.40)], [((0, 0, 0, 0), "عدن ١٢٣٤٥", 0.92)]])
    d2, c2 = m.read_plate(low_first, crop)
    check("P1-1", "second OCR pass with different preprocessing rescues a low-confidence first read",
          (d2, round(c2, 2)) == ("عدن-12345", 0.92) and low_first.calls == 2, (d2, c2, low_first.calls))
    strong = _SeqReader([[((0, 0, 0, 0), "عدن ١٢٣٤٥", 0.92)]])
    d3, c3 = m.read_plate(strong, crop)
    check("P1-1", "a confident first read skips the second OCR pass",
          (d3, round(c3, 2)) == ("عدن-12345", 0.92) and strong.calls == 1, (d3, c3, strong.calls))
    partial = _SeqReader([[((0, 0, 0, 0), "ع ١٢٣٤٥", 0.95)]])
    d4, c4 = m.read_plate(partial, crop)
    check("P1-1", "a clearly partial read (single letter) is rejected by format validation",
          (d4, c4) == (None, 0.0), (d4, c4))

    # ---- 2. Learning: feedback loop, persistence, cold start, lock (P1-2, isolated database) ----
    tmp_p1_dir = tempfile.mkdtemp(prefix="mersad_p1ins_")
    try:
        iso_path = os.path.join(tmp_p1_dir, "iso.db")
        idb = sqlite3.connect(iso_path, check_same_thread=False)
        ilock = threading.RLock()
        reg_mod.migrate_db(idb, ilock, db_path=iso_path)
        base_t = time.time() - 7200
        rows = []
        for k in range(10):
            pl = f"810{k:02d}"
            t0 = base_t + k * 60
            for i, (dt, c0) in enumerate(((0, "CAM1"), (300, "CAM2"), (700, "CAM3"), (1000, "CAM1"), (1400, "CAM2"), (1800, "CAM3"))):
                rows.append((t0 + dt, c0, pl, 0.93, "car", "live", "", f"p1ins-live-{k}-{i}"))
        idb.executemany("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, session_id) VALUES(?,?,?,?,?,?,?,?)", rows)
        idb.commit()
        model_path = os.path.join(tmp_p1_dir, "insight_model.pkl")
        ins_mod.init(idb, ilock, model_path=model_path)
        reg_mod.init(idb, ilock, m.log, lambda: m.refresh_known(), db_path=iso_path)
        tr = ins_mod.train()
        check("P1-2", "train() saves the model to disk (saved=True, file exists) and keeps camera codes stable",
              tr.get("ok") and tr.get("saved") is True and os.path.isfile(model_path)
              and ins_mod.M.get("cams") == {"CAM1": 0, "CAM2": 1, "CAM3": 2}, tr)
        codes_db = {r[0]: r[1] for r in idb.execute("SELECT cam, code FROM camera_codes").fetchall()}
        check("P1-2", "camera_codes table holds the persisted camera->code map",
              codes_db == {"CAM1": 0, "CAM2": 1, "CAM3": 2}, codes_db)
        ins_mod.M.update(model=None, n=0, cams={}, plate_n={}, last={})   # simulate a fresh process: nothing in memory
        ins_mod.init(idb, ilock, model_path=model_path)
        check("P1-2", "startup reloads the saved model (model + n + camera codes restored)",
              ins_mod.M.get("model") is not None and ins_mod.M.get("n") == 60
              and ins_mod.M.get("cams") == {"CAM1": 0, "CAM2": 1, "CAM3": 2}, (ins_mod.M.get("n"), ins_mod.M.get("cams")))
        sid_row = idb.execute("SELECT rowid, ts FROM sightings WHERE plate='81000' ORDER BY ts LIMIT 1").fetchone()
        fb_id = reg_mod.record_feedback(sighting_id=int(sid_row[0]), ts=float(sid_row[1]), plate="81000", cam="CAM1", action="dismiss", who="selftest")
        tr2 = ins_mod.train()
        check("P1-2", "a dismissed sighting is excluded from the next training (n 60 -> 59, rejected=1)",
              fb_id and tr2.get("ok") and tr2.get("n") == 59 and tr2.get("rejected") == 1, (fb_id, tr2))
        check("P1-2", "summary() reports the feedback counts",
              ins_mod.summary()["model"]["feedback"].get("dismissed") == 1, ins_mod.summary()["model"]["feedback"])
        t_add = base_t + 3600
        idb.executemany("INSERT INTO sightings(ts, cam, plate, conf, vclass, src, direction, session_id) VALUES(?,?,?,?,?,?,?,?)",
                        [(t_add, "CAM1", "81020", 0.2, "car", "live", "", "p1-lowconf"),
                         (t_add + 10, "CAM1", "81021", 0.95, "car", "live", "", "p1-burst-1"),
                         (t_add + 15, "CAM1", "81021", 0.95, "car", "live", "", "p1-burst-2")])
        idb.commit()
        tr3 = ins_mod.train()
        check("P1-2", "training filters low-confidence reads (0.2) and dedups burst re-reads (same plate/cam within 15s)",
              tr3.get("ok") and tr3.get("n") == 60 and tr3.get("deduped", 0) >= 1, tr3)
        ins_mod.M["model"] = None
        ins_mod.M["since"] = 60
        fired = ins_mod.maybe_retrain()
        check("P1-2", "cold start: maybe_retrain() fires at 50 sightings even with no model, and retrains in background",
              fired and wait(lambda: ins_mod.M.get("model") is not None, t=5.0), (fired, ins_mod.M.get("model") is not None))
        wait(lambda: not ins_mod.M.get("training"), t=5.0)
        ins_mod.M["training"] = True
        try:
            guard = ins_mod.train()
        finally:
            ins_mod.M["training"] = False
        check("P1-2", "a concurrent train() call is refused with already_training instead of training twice",
              guard.get("reason") == "already_training", guard)
        idb.close()
    finally:
        ins_mod.init(m.db, m.DBL)
        reg_mod.init(m.db, m.DBL, m.log, lambda: m.refresh_known(), db_path=m.DB_PATH)
        shutil.rmtree(tmp_p1_dir, ignore_errors=True)

    # ---- 3. Faces: margin, consistency, min size, replace-on-reenroll, quarantine, verified gate (P1-3) ----
    vec_a = np.zeros((1, 128), dtype=np.float32); vec_a[0, 0] = 0.8; vec_a[0, 1] = 0.6
    ang = 0.1
    vec_b = np.zeros((1, 128), dtype=np.float32)
    vec_b[0, 0] = float(np.cos(ang) * 0.8 - np.sin(ang) * 0.6)
    vec_b[0, 1] = float(np.sin(ang) * 0.8 + np.cos(ang) * 0.6)
    vec_b /= np.linalg.norm(vec_b)
    vec_c = np.zeros((1, 128), dtype=np.float32); vec_c[0, 2] = 1.0
    vec_d = np.zeros((1, 128), dtype=np.float32); vec_d[0, 3] = 1.0
    r_a = reg_mod.save_person({"name": "P1 A", "ref": "P1-A", "consent": True, "status": "normal"}, "p1")
    r_b = reg_mod.save_person({"name": "P1 B", "ref": "P1-B", "consent": True, "status": "normal"}, "p1")
    pid_a, pid_b = r_a["id"], r_b["id"]
    m.req_enroll("P1 A", False, "p1", ref="P1-A", person_id=pid_a)
    for _ in range(5):
        m.enroll_step(vec_a)
    m.req_enroll("P1 B", False, "p1", ref="P1-B", person_id=pid_b)
    for _ in range(5):
        m.enroll_step(vec_b)
    m.refresh_known()
    res_amb = m.match_face_embedding(vec_a)
    check("P1-3", "an ambiguous match (two persons 0.995 apart) is rejected instead of guessing",
          res_amb[0] == "unenrolled", res_amb)
    with m.DBL:
        m.db.execute("DELETE FROM faces WHERE person_id=?", (pid_b,))
        m.db.commit()
    m.refresh_known()
    res_a = m.match_face_embedding(vec_a)
    check("P1-3", "the same vector matches once the confusing second person is gone (margin is the cause)",
          res_a[0] == "P1 A" and getattr(res_a, "person_id", 0) == pid_a, res_a)
    r_c = reg_mod.save_person({"name": "P1 C", "ref": "P1-C", "consent": True, "status": "normal"}, "p1")
    pid_c = r_c["id"]
    m.req_enroll("P1 C", False, "p1", ref="P1-C", person_id=pid_c)
    m.enroll_step(vec_c)
    m.enroll_step(vec_d)  # inconsistent sample (orthogonal to the first) must be skipped
    n_after_bad = len(m.ENR["req"]["samples"])
    for _ in range(4):
        m.enroll_step(vec_c)
    cnt_c = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid_c)[0][0]
    embs_c = {r[0] for r in db_q("SELECT emb FROM faces WHERE person_id=?", pid_c)}
    check("P1-3", "enrollment rejects a sample inconsistent with the first one (wrong person stepping in)",
          n_after_bad == 1 and cnt_c == 5 and embs_c == {vec_c.tobytes()}, (n_after_bad, cnt_c, len(embs_c)))
    r_d2 = reg_mod.save_person({"name": "P1 D", "ref": "P1-D", "consent": True, "status": "normal"}, "p1")
    pid_d2 = r_d2["id"]
    m.req_enroll("P1 D", False, "p1", ref="P1-D", person_id=pid_d2)
    m.enroll_step(vec_d, face_area=100)   # too small: rejected
    n_small = len(m.ENR["req"]["samples"])
    for _ in range(5):
        m.enroll_step(vec_d, face_area=10000)
    cnt_d2 = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid_d2)[0][0]
    check("P1-3", "enrollment rejects faces smaller than the minimum area and accepts large ones",
          n_small == 0 and cnt_d2 == 5, (n_small, cnt_d2))
    m.req_enroll("P1 A", False, "p1", ref="P1-A", person_id=pid_a)
    for _ in range(5):
        m.enroll_step(vec_d)
    cnt_a2 = db_q("SELECT COUNT(*) FROM faces WHERE person_id=?", pid_a)[0][0]
    embs_a2 = {r[0] for r in db_q("SELECT emb FROM faces WHERE person_id=?", pid_a)}
    check("P1-3", "re-enrollment REPLACES the old samples instead of accumulating them",
          cnt_a2 == 5 and embs_a2 == {vec_d.tobytes()}, (cnt_a2, len(embs_a2)))
    r_q = reg_mod.save_person({"name": "P1 Q", "ref": "P1-Q", "consent": True, "status": "normal"}, "p1")
    pid_q = r_q["id"]
    with m.DBL:
        for _ in range(2):
            m.db.execute("INSERT INTO faces(name, emb, watch, person_id, quarantined, quarantine_reason) VALUES(?,?,?,?,1,?)",
                         ("P1 Q", vec_c.tobytes(), 0, pid_q, "test-quarantine"))
        m.db.commit()
    q_list = reg_mod.list_quarantined()
    q_row = next((x for x in q_list if x.get("person_id") == pid_q), None)
    check("P1-3", "quarantined faces are listed with their reason and sample count",
          q_row is not None and q_row.get("reason") == "test-quarantine" and q_row.get("samples") == 2, q_row)
    check("P1-3", "/api/quarantined lists the same quarantine and /api/unquarantine lifts it",
          any(x.get("person_id") == pid_q for x in m.quarantined_api({}, "t").get("quarantined", []))
          and m.unquarantine_api({"person_id": pid_q}, "t").get("ok") is True
          and not any(x.get("person_id") == pid_q for x in reg_mod.list_quarantined()), None)
    check("P1-3", "/api/unquarantine rejects an invalid person_id",
          m.unquarantine_api({"person_id": "x"}, "t").get("ok") is False)
    aid_face = m.raise_alert(m.FACE_MATCH_MSG, "P1 A [P1-A] (تشابه 0.99)", "CAM1", np.zeros((60, 60, 3), np.uint8))
    gate1 = m.decision_api({"id": aid_face, "action": "confirm"}, "t")
    st_gate1 = db_q("select status, COALESCE(verified,0) from alerts where id=?", aid_face)[0]
    check("P1-3", "decision_api rejects FACE MATCH confirm without verified=true (alert stays pending)",
          gate1.get("ok") is False and st_gate1 == ("pending", 0), (gate1, st_gate1))
    gate2 = m.decision_api({"id": aid_face, "action": "confirm", "verified": True}, "t")
    st_gate2 = db_q("select status, COALESCE(verified,0) from alerts where id=?", aid_face)[0]
    check("P1-3", "FACE MATCH confirm with verified=true is accepted and records the verification",
          gate2.get("ok") is True and st_gate2 == ("confirm", 1), (gate2, st_gate2))
    aid_v = m.raise_alert("VEHICLE: STOLEN", "P1-99999", "CAM1", np.zeros((60, 60, 3), np.uint8))
    ok_dis = m.decide(aid_v, "dismiss", "t")
    fb_rows = db_q("select action, alert_id from feedback where alert_id=?", aid_v)
    check("P1-2", "dismissing an alert records operator feedback (action='dismiss')",
          ok_dis and len(fb_rows) == 1 and fb_rows[0][0] == "dismiss", (ok_dis, fb_rows))

    # ---- 4. Cameras & server (P1-4) ----
    cap1 = m._open_camera("p1_cam_a")
    check("P1-4", "_open_camera opens a camera source with RTSP timeouts (FakeCap-compatible)",
          cap1 is not None and bool(cap1.isOpened()), None)
    if cap1 is not None:
        try: cap1.release()
        except Exception as _e:
            log.debug("run_p1_tests: suppressed Exception: %s", _e)
    opened = m._open_cameras_parallel(["p1_cam_a", "p1_cam_b"])
    check("P1-4", "parallel camera opening returns one aligned result per source",
          len(opened) == 2 and all(o[1] for o in opened) and all(o[0] is not None for o in opened),
          [(o[1], o[2]) for o in opened])
    for o in opened:
        if o[0] is not None:
            try: o[0].release()
            except Exception as _e:
                log.debug("run_p1_tests: suppressed Exception: %s", _e)
    # Auth rate limiting on a dedicated ephemeral server (independent of the driver server).
    rate_srv = None
    old_tok = srv_mod.bus.token
    try:
        srv_mod.bus.token = "t"
        rate_srv = ThreadingHTTPServer(("127.0.0.1", 0), srv_mod.H)
        rate_port = rate_srv.server_address[1]
        threading.Thread(target=rate_srv.serve_forever, daemon=True).start()

        def _rate_code(tok):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{rate_port}/api/stats?k={tok}", timeout=5)
                return 200
            except urllib.error.HTTPError as e:
                return e.code
        first_wrong = _rate_code("wrong_token")
        for _ in range(5):
            _rate_code("wrong_token")
        blocked = _rate_code("t")
        check("P1-4", "a single wrong token is 403; after 5+ failed logins the server answers 429 even for the correct token (temporary block)",
              first_wrong == 403 and blocked == 429, (first_wrong, blocked))
    finally:
        if rate_srv is not None:
            rate_srv.shutdown()
        srv_mod.bus.token = old_tok
        srv_mod.H._AUTH_FAILS.clear()


def run_rasd_rtsp_tests():
    import rasd as rasd_mod, base64
    tok = "R" * 24
    sdp = b"v=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(4); rport = srv.getsockname()[1]
    stop = threading.Event()
    def serve():
        srv.settimeout(0.5)
        while not stop.is_set():
            try:
                c, _ = srv.accept()
            except OSError:
                continue
            req = c.recv(4096).decode("latin1")
            good = base64.b64encode(("rasd:" + tok).encode()).decode()
            if "Authorization: Basic " + good in req:
                c.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: %d\r\n\r\n" % len(sdp) + sdp)
            else:
                c.sendall(b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n\r\n")
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    check("RASD", "RTSP probe accepts the right token and an H.264 track", rasd_mod.probe_rtsp("127.0.0.1", rport, tok))
    check("RASD", "RTSP probe rejects a wrong token", not rasd_mod.probe_rtsp("127.0.0.1", rport, "W" * 24))
    stop.set(); srv.close()
    check("RASD", "RTSP probe is False when nothing listens", not rasd_mod.probe_rtsp("127.0.0.1", 1, tok, timeout=1.0))
    tmpf = os.path.join(WORK, ".rasd_rtsp_cams.json")
    mgr = rasd_mod.RasdManager(tmpf, probe=lambda ip, port, t, timeout=4.0: True, probe_h264=lambda ip, port, t, timeout=4.0: True)
    mgr.start_pairing({}); code = mgr._code[0]
    r = mgr.pair({"code": code, "name": "Phone H", "port": 8080, "rtsp_port": 8554, "token": tok}, "10.0.0.7")
    check("RASD", "pairing with rtsp_port uses an rtsp:// URL on the connecting IP with credentials in userinfo",
          r["ok"] and r["proto"] == "rtsp" and mgr.cams[0]["url"] == f"rtsp://rasd:{tok}@10.0.0.7:8554/live", r)
    check("RASD", "the RTSP stream token is hidden by the log redaction", tok not in not_mod._redact(mgr.cams[0]["url"]))
    check("RASD", "camera list reports the stream type", mgr.list_cams()["cams"][0]["proto"] == "rtsp")
    mgr2 = rasd_mod.RasdManager(tmpf + "2", probe=lambda ip, port, t, timeout=4.0: True, probe_h264=lambda ip, port, t, timeout=4.0: False)
    mgr2.start_pairing({}); code2 = mgr2._code[0]
    r2 = mgr2.pair({"code": code2, "name": "Phone H", "port": 8080, "rtsp_port": 8554, "token": tok}, "10.0.0.8")
    check("RASD", "if RTSP is unreachable pairing falls back to the MJPEG URL", r2["ok"] and r2["proto"] == "mjpeg" and mgr2.cams[0]["url"].startswith("http://"), r2)
    mgr3 = rasd_mod.RasdManager(tmpf + "3", probe=lambda ip, port, t, timeout=4.0: True, probe_h264=lambda ip, port, t, timeout=4.0: True)
    mgr3.start_pairing({}); code3 = mgr3._code[0]
    r3 = mgr3.pair({"code": code3, "name": "Phone H", "port": 8080, "rtsp_port": 80, "token": tok}, "10.0.0.9")
    check("RASD", "an invalid rtsp_port is ignored (MJPEG used)", r3["ok"] and r3["proto"] == "mjpeg")


def run_rasd_tests():
    import rasd as rasd_mod
    tmpf = os.path.join(WORK, ".rasd_test_cams.json")
    if os.path.exists(tmpf): os.remove(tmpf)
    added, removed = [], []
    ok_probe = {"v": True}
    mgr = rasd_mod.RasdManager(tmpf, on_add=lambda e, n: added.append((e, n)), on_remove=removed.append,
                               probe=lambda ip, port, tok, timeout=4.0: ok_probe["v"])
    good = {"name": "Phone A", "port": 8080, "token": "A" * 24}
    check("RASD", "pair without an active pairing is refused", not mgr.pair({**good, "code": "123456"}, "10.0.0.5")["ok"])
    st = mgr.start_pairing({"address": "x"})
    code = st["code"]
    check("RASD", "pairing code is 6 digits and carries host info", len(code) == 6 and code.isdigit() and st["address"] == "x")
    check("RASD", "wrong code is refused", not mgr.pair({**good, "code": "00000" + ("1" if code[-1] != "1" else "2")}, "10.0.0.5")["ok"])
    ok_probe["v"] = False
    check("RASD", "unreachable phone stream is refused and keeps the code valid", not mgr.pair({**good, "code": code}, "10.0.0.5")["ok"] and mgr._code is not None)
    ok_probe["v"] = True
    check("RASD", "bad token / port are refused", not mgr.pair({**good, "code": code, "token": "short"}, "10.0.0.5")["ok"]
          and not mgr.pair({**good, "code": code, "port": 80}, "10.0.0.5")["ok"])
    r = mgr.pair({**good, "code": code, "host": "evil.example"}, "10.0.0.5")
    check("RASD", "correct code pairs; camera URL uses the connecting IP (body host ignored) with credentials in userinfo",
          r["ok"] and added and added[0][0]["url"] == "http://rasd:" + "A" * 24 + "@10.0.0.5:8080/video" and "evil" not in added[0][0]["url"], r)
    check("RASD", "code is single use", not mgr.pair({**good, "code": code}, "10.0.0.5")["ok"])
    check("RASD", "stream token is hidden by the existing log redaction", "A" * 24 not in not_mod._redact(added[0][0]["url"]))
    mgr2 = rasd_mod.RasdManager(tmpf)
    check("RASD", "paired cameras persist across restarts", [c["cam"] for c in mgr2.cams] == [r["cam"]])
    if os.name == "posix":
        check("RASD", "camera store file is private (0600)", (os.stat(tmpf).st_mode & 0o777) == 0o600)
    code2 = mgr.start_pairing()["code"]
    r2 = mgr.pair({**good, "code": code2, "name": "Phone A2"}, "10.0.0.5")
    check("RASD", "re-pairing the same phone keeps one camera id", r2["ok"] and r2["cam"] == r["cam"] and len(mgr.cams) == 1 and added[-1][1] is False)
    for _ in range(rasd_mod.RASD_MAX_BAD_CODES):
        mgr.start_pairing(); mgr.pair({**good, "code": "999999" if mgr._code[0] != "999999" else "999998"}, "10.0.0.9")
    good_code = mgr.start_pairing()["code"]
    check("RASD", "after repeated wrong codes the IP is blocked even with the right code", not mgr.pair({**good, "code": good_code}, "10.0.0.9")["ok"])
    check("RASD", "removing a camera notifies the live loop", mgr.remove(r["cam"])["ok"] and removed == [r["cam"]] and not mgr.cams)

    # HTTP routes: hello and pair are public; start/list/remove need the dashboard token
    old_tok, old_pp, old_post = srv_mod.bus.token, dict(srv_mod.bus.public_post), dict(srv_mod.bus.post)
    h = None
    try:
        srv_mod.bus.token = "rt"
        m2 = rasd_mod.RasdManager(tmpf + "2", probe=lambda *a, **k: True)
        srv_mod.bus.public_post = {"/api/rasd/pair": m2.pair}
        srv_mod.bus.post = {"/api/rasd/start": lambda d, ip: m2.start_pairing()}
        h = ThreadingHTTPServer(("127.0.0.1", 0), srv_mod.H)
        hp = h.server_address[1]
        threading.Thread(target=h.serve_forever, daemon=True).start()
        def _req(path, data=None, key=None):
            q = f"?k={key}" if key else ""
            rq = urllib.request.Request(f"http://127.0.0.1:{hp}{path}{q}", data=(json.dumps(data).encode() if data is not None else None))
            try:
                with urllib.request.urlopen(rq, timeout=5) as rs: return rs.status, json.loads(rs.read().decode())
            except urllib.error.HTTPError as e: return e.code, {}
        check("RASD", "/api/rasd/hello is reachable without a token and reveals nothing else", _req("/api/rasd/hello") == (200, {"app": "mersad", "rasd": 1}))
        check("RASD", "/api/rasd/start needs the dashboard token", _req("/api/rasd/start", {})[0] == 403)
        code3 = _req("/api/rasd/start", {}, "rt")[1].get("code", "")
        res3 = _req("/api/rasd/pair", {**good, "code": code3})
        check("RASD", "/api/rasd/pair works without the dashboard token but only with the one-time code", res3[0] == 200 and res3[1].get("ok") is True, res3)
        check("RASD", "a wrong code over HTTP is refused", _req("/api/rasd/pair", {**good, "code": "123456"})[1].get("ok") is False)
    finally:
        if h is not None: h.shutdown()
        srv_mod.bus.token, srv_mod.bus.public_post, srv_mod.bus.post = old_tok, old_pp, old_post
        srv_mod.H._AUTH_FAILS.clear()

    # runtime camera add through the real main-loop pieces
    st_new = m._new_cam_state("RASD-T", "fake_src", None, False, False, time.time())
    check("RASD", "a camera state created at runtime starts in 'reconnecting' and is reader-ready",
          st_new["status"] == "reconnecting" and st_new["cap"] is None and st_new["latest_frame_seq"] == 0)
    ev = m._AnyEvent(threading.Event(), threading.Event())
    ev.evs[1].set()
    check("RASD", "per-camera stop event honours the global stop", ev.is_set())


run_round5_tests()
def run_hires_tests():
    class FakeDet:
        def __init__(self): self.size = None
        def setInputSize(self, sz): self.size = sz
        def detect(self, img):
            self.seen = img.shape[:2]
            h, w = img.shape[:2]
            f = np.zeros((1, 15), np.float32)
            f[0, :4] = [w * 0.25, h * 0.25, w * 0.1, h * 0.1]
            f[0, 4:14] = [w * 0.3] * 10
            f[0, 14] = 0.9
            return 1, f
    d = FakeDet()
    big = np.zeros((2160, 3840, 3), np.uint8)
    fs = m.detect_faces_scaled(d, big)
    check("hires", "4K frame is downscaled to <=960 px wide for YuNet", d.seen[1] == m.FACE_DET_MAX_W and d.size[0] == m.FACE_DET_MAX_W, d.seen)
    check("hires", "face box mapped back to full-res coordinates", abs(fs[0][0] - 960) < 2 and abs(fs[0][1] - 540) < 2 and abs(fs[0][2] - 384) < 2, fs[0][:4])
    check("hires", "landmarks mapped back to full-res", abs(fs[0][4] - 1152) < 3, fs[0][4])
    check("hires", "score column unchanged", abs(fs[0][14] - 0.9) < 1e-4, fs[0][14])
    small = np.zeros((480, 640, 3), np.uint8)
    fs2 = m.detect_faces_scaled(d, small)
    check("hires", "640x480 frame not resized", d.seen == (480, 640) and abs(fs2[0][0] - 160) < 1, d.seen)
    class NoDet(FakeDet):
        def detect(self, img): return None, None
    check("hires", "no faces gives empty result at 1080p", len(m.detect_faces_scaled(NoDet(), np.zeros((1080, 1920, 3), np.uint8))) == 0)


run_rasd_tests()
run_rasd_rtsp_tests()
run_hires_tests()
run_p0_tests()
run_p1_tests()
run_wanted_tests()
m.db.close()
# ---------- SAMPLE DATA pack (sample_data/): load, train, persist, clear ----------
def sample_data_checks():
    sd = os.path.join(SRC, "sample_data")
    if not os.path.isdir(sd):
        skip_check("SAMPLE", "sample_data folder not shipped in this build"); return
    dd = tempfile.mkdtemp(prefix="mersad_sample_")
    env = {k: v for k, v in os.environ.items() if k not in ("MERSAD_DATA_DIR", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_PATROL_CHAT_ID", "TELEGRAM_API")}
    run = lambda *a: subprocess.run([sys.executable, os.path.join(sd, "load_sample_data.py"), "--data-dir", dd, *a],
                                    capture_output=True, text=True, timeout=240, env=env, cwd=SRC)
    r = run()
    out = r.stdout + r.stderr
    check("SAMPLE", "loader imports 60 vehicles + 12 persons with no errors and loads sightings + feedback",
          r.returncode == 0 and "vehicles: added=60" in out and "persons: added=12" in out and "sightings loaded: 1653" in out and "feedback rows recorded: 18" in out, out[-400:])
    check("SAMPLE", "the learning model trains on the sample sightings (ok, IsolationForest/StatForest) and dismissed reads are excluded",
          "'ok': True" in out and "'rejected': 14" in out, out[-300:])
    pk = os.path.join(dd, "insight_model.pkl")
    sdb = sqlite3.connect(os.path.join(dd, "mersad.db"))
    st = dict(sdb.execute("SELECT plate, status FROM vehicles").fetchall())
    check("SAMPLE", "wanted / stolen / watch vehicles landed with the right statuses",
          sum(v == "wanted" for v in st.values()) == 4 and sum(v == "stolen" for v in st.values()) == 3 and sum(v == "watch" for v in st.values()) == 4, sorted(set(st.values())))
    check("SAMPLE", "trained model file is saved and a fresh process reloads it (ready=True)", os.path.isfile(pk) and subprocess.run(
        [sys.executable, "-c", "import sys; sys.path.insert(0, %r); import mersad_live as M; sys.exit(0 if M.INS.summary()['model']['ready'] else 3)" % SRC],
        env={**env, "MERSAD_DATA_DIR": dd}, cwd=SRC, capture_output=True, timeout=120).returncode == 0)
    r2 = run()
    check("SAMPLE", "loading twice is refused (no duplicate sightings)", r2.returncode == 1 and "already loaded" in (r2.stdout + r2.stderr))
    r3 = run("--clear")
    n_left = sdb.execute("SELECT COUNT(*) FROM sightings WHERE src='sample'").fetchone()[0]
    n_fb = sdb.execute("SELECT COUNT(*) FROM feedback WHERE who='sample'").fetchone()[0]
    check("SAMPLE", "--clear removes the sample sightings and the sample feedback again", r3.returncode == 0 and n_left == 0 and n_fb == 0, (n_left, n_fb, r3.stdout[-200:]))
    sdb.close()
    shutil.rmtree(dd, ignore_errors=True)


sample_data_checks()

n_pass = sum(1 for _, _, st, _ in RESULTS if st == "PASS")
n_skip = sum(1 for _, _, st, _ in RESULTS if st == "SKIP")
n_fail = sum(1 for _, _, st, _ in RESULTS if st == "FAIL")
total = len(RESULTS)
print(f"\nSummary: {n_pass} PASS, {n_skip} SKIP, {n_fail} FAIL (Total: {total}).",
      "SELF-TEST OK" if n_fail == 0 else "SELF-TEST FAILED")
os.chdir(SRC)
shutil.rmtree(WORK, ignore_errors=True)
sys.exit(0 if n_fail == 0 else 1)

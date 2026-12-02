"""رصد (Rasd) pairing for MERSAD AI.

Rasd is the companion Android app that turns a phone into an MJPEG network camera.
This module lets MERSAD add such a camera at runtime without typing URLs:

  1. The operator presses «ربط رصد» in the dashboard -> start_pairing() makes a one-time
     6-digit code (valid RASD_CODE_TTL_SEC seconds).
  2. The phone finds MERSAD on the LAN (UDP discovery, see start_discovery) or the operator types its
     address, then the app sends {code, name, port, token} to /api/rasd/pair.
  3. MERSAD takes the phone's address from the TCP connection (never from the request body, so a paired
     camera can only ever point at the device that really connected), probes /snapshot with the
     stream token, saves the camera and hands it to the live loop.

Stream contract of the Rasd app (also what MERSAD reads):
  GET /video     multipart/x-mixed-replace MJPEG (boundary=frame)
  GET /snapshot  one JPEG
  Auth: HTTP Basic (any user, password = stream token) or ?t=TOKEN.

Stdlib only. Pairing attempts are rate limited per IP; codes are single use.
"""
import hmac
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("mersad.rasd")

RASD_CODE_TTL_SEC = 300.0
RASD_MAX_BAD_CODES = 5            # wrong codes per IP before a block
RASD_BLOCK_SEC = 120.0
RASD_DISCOVERY_PORT = 47800
RASD_DISCOVERY_QUERY = b"RASD_DISCOVER_MERSAD?"
RASD_MAX_CAMERAS = 8
_NAME_RE = re.compile(r"[^0-9A-Za-z\u0600-\u06FF _.-]")


def _clean_name(s, default="جوال"):
    s = _NAME_RE.sub("", str(s or "")).strip()[:24]
    return s or default


def _cam_id(name, taken):
    base = "RASD-" + (re.sub(r"[^0-9A-Za-z]", "", name)[:10] or "PHONE").upper()
    cid, n = base, 1
    while cid in taken:
        n += 1
        cid = f"{base}-{n}"
    return cid


def build_stream_url(ip, port, token):
    """URL the live loop opens. Credentials go in userinfo so existing log redaction hides them."""
    return f"http://rasd:{token}@{ip}:{int(port)}/video"


def probe_snapshot(ip, port, token, timeout=4.0):
    """True when the phone answers /snapshot with a JPEG for this token."""
    req = urllib.request.Request(f"http://{ip}:{int(port)}/snapshot?t={token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            head = r.read(4)
            return r.status == 200 and head[:2] == b"\xff\xd8"
    except (urllib.error.URLError, OSError, ValueError):
        return False


class RasdManager:
    def __init__(self, store_path, on_add=None, on_remove=None, probe=probe_snapshot):
        self.store_path = store_path
        self.on_add, self.on_remove, self.probe = on_add, on_remove, probe
        self._lock = threading.Lock()
        self._code = None            # (code, expires_ts)
        self._bad = {}               # ip -> [count, blocked_until]
        self.cams = self._load()

    # ---- persistence (0600; the file holds stream tokens) ----
    def _load(self):
        try:
            with open(self.store_path, encoding="utf-8") as f:
                d = json.load(f)
            return [c for c in d if isinstance(c, dict) and c.get("cam") and c.get("url")][:RASD_MAX_CAMERAS]
        except (OSError, ValueError):
            return []

    def _save(self):
        payload = json.dumps(self.cams, ensure_ascii=False, indent=1).encode("utf-8")
        try:
            import registry
            registry.atomic_write_secret_bytes(self.store_path, payload)
        except Exception:                                   # fallback keeps pairing usable
            tmp = self.store_path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
            os.replace(tmp, self.store_path)

    # ---- dashboard side ----
    def start_pairing(self, host_info=None):
        with self._lock:
            code = f"{secrets.randbelow(1_000_000):06d}"
            self._code = (code, time.time() + RASD_CODE_TTL_SEC)
        out = {"ok": True, "code": code, "ttl": int(RASD_CODE_TTL_SEC)}
        out.update(host_info or {})
        return out

    def cancel_pairing(self):
        with self._lock:
            self._code = None
        return {"ok": True}

    def list_cams(self):
        return {"ok": True, "cams": [{k: c.get(k) for k in ("cam", "name", "ip", "port", "ts")} for c in self.cams],
                "pairing": self._pairing_left()}

    def _pairing_left(self):
        c = self._code
        return max(0, int(c[1] - time.time())) if c else 0

    def remove(self, cam):
        with self._lock:
            keep = [c for c in self.cams if c["cam"] != cam]
            if len(keep) == len(self.cams):
                return {"ok": False, "error": "الكاميرا غير موجودة"}
            self.cams = keep
            self._save()
        if self.on_remove:
            self.on_remove(cam)
        return {"ok": True}

    # ---- phone side (unauthenticated by dashboard token; protected by the one-time code) ----
    def pair(self, data, ip):
        now = time.time()
        with self._lock:
            b = self._bad.get(ip)
            if b and b[1] > now:
                return {"ok": False, "error": "محاولات كثيرة خاطئة. انتظر دقيقتين."}
            cur = self._code
            code = str(data.get("code", "")).strip()
            if not cur or cur[1] < now:
                self._code = None
                return {"ok": False, "error": "لا يوجد اقتران نشط. اضغط «ربط رصد» في مرصاد أولاً."}
            if not (len(code) == 6 and hmac.compare_digest(code, cur[0])):
                b = b if b and b[1] == 0 else [0, 0.0]
                b[0] += 1
                if b[0] >= RASD_MAX_BAD_CODES:
                    b[1] = now + RASD_BLOCK_SEC
                    b[0] = 0
                self._bad[ip] = b
                return {"ok": False, "error": "رمز الاقتران غير صحيح"}
            try:
                port = int(data.get("port"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "منفذ غير صالح"}
            token = str(data.get("token", ""))
            if not (1024 <= port <= 65535) or not re.fullmatch(r"[0-9A-Za-z_-]{16,64}", token):
                return {"ok": False, "error": "بيانات البث غير صالحة"}
            if len(self.cams) >= RASD_MAX_CAMERAS and not any(c["ip"] == ip and c["port"] == port for c in self.cams):
                return {"ok": False, "error": "تم الوصول للحد الأقصى من كاميرات رصد"}
        # probe outside the lock (network)
        if not self.probe(ip, port, token):
            return {"ok": False, "error": "تعذّر الوصول لبث الجوال من هذا الجهاز. تأكد أن البث يعمل وأن الشبكة واحدة."}
        name = _clean_name(data.get("name"))
        with self._lock:
            self._code = None                    # single use
            self._bad.pop(ip, None)
            same = next((c for c in self.cams if c["ip"] == ip and c["port"] == port), None)
            url = build_stream_url(ip, port, token)
            if same:                              # re-pair: refresh token/name, keep camera id
                same.update(url=url, name=name, ts=int(now))
                cam = same["cam"]
                entry, is_new = same, False
            else:
                cam = _cam_id(name, {c["cam"] for c in self.cams})
                entry = {"cam": cam, "name": name, "ip": ip, "port": port, "url": url, "ts": int(now)}
                self.cams.append(entry)
                is_new = True
            self._save()
        if self.on_add:
            self.on_add(dict(entry), is_new)
        return {"ok": True, "cam": cam, "message": "تم ربط الكاميرا بمرصاد"}


# ---- LAN discovery: phone broadcasts a UDP query, MERSAD answers with its HTTP port ----
def start_discovery(http_port, stop_event=None, name="MERSAD", udp_port=RASD_DISCOVERY_PORT):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", udp_port))
        s.settimeout(1.0)
    except OSError as e:
        log.warning("Rasd discovery disabled: %s", e)
        return None
    reply = json.dumps({"app": "mersad", "port": int(http_port), "name": name}).encode("utf-8")

    def loop():
        while not (stop_event and stop_event.is_set()):
            try:
                data, addr = s.recvfrom(256)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.strip() == RASD_DISCOVERY_QUERY:
                try:
                    s.sendto(reply, addr)
                except OSError:
                    pass
        s.close()

    t = threading.Thread(target=loop, daemon=True, name="rasd_discovery")
    t.start()
    return t

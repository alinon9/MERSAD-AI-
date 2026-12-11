"""TEST-ONLY sample entries (عينات تجريبية) for the dashboard.

Stores a face sample and a plate sample that their owners consented to, as plain image files
in one local test folder (<data dir>/test_entries/). Hard rules of this module:
- The only label is TEST_LABEL. No class, category, group, watch, wanted or alert flag exists.
- Nothing here touches face embeddings, the plate reader, the database, alerts or dispatch.
  Entries are never matched against cameras.
- No network: this module imports only the standard library, and never uploads anything.
- Deleting an entry removes its image and its record; when the last entry is gone the folder
  holds nothing at all.

Run the built-in synthetic check with: python test_entries.py
"""
import base64
import binascii
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import uuid
import zlib

TEST_LABEL = "تجريبي"
NOTICE = "هذا للتجربة فقط، بموافقة أصحابها"
FOLDER = "test_entries"
INDEX_NAME = "index.json"
KINDS = ("face", "plate")
MAX_BYTES = 1_500_000
_MAGIC = ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"))
_LOCK = threading.Lock()


def _folder(base_dir):
    return os.path.join(os.path.abspath(base_dir), FOLDER)


def _load(folder):
    path = os.path.join(folder, INDEX_NAME)
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        recs = json.load(f)
    return [r for r in recs if isinstance(r, dict)]


def _save(folder, recs):
    """Write the index atomically; with no records left the index file is removed too."""
    path = os.path.join(folder, INDEX_NAME)
    if not recs:
        if os.path.exists(path):
            os.remove(path)
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(recs, f, ensure_ascii=False)
    os.replace(tmp, path)


def _image_ext(data):
    for magic, ext in _MAGIC:
        if data.startswith(magic):
            return ext
    return None


def _decode_image(raw):
    if not isinstance(raw, str) or not raw:
        return None
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None


def add_entry(base_dir, kind, image_b64, consent=False, ip=""):
    """Add one test entry. Refused unless the operator confirms the written consent (consent=True)."""
    if consent is not True:
        return {"ok": False, "error": "يجب تأكيد أن الموافقة الكتابية موجودة قبل الإضافة"}
    if kind not in KINDS:
        return {"ok": False, "error": "نوع العينة غير صالح"}
    data = _decode_image(image_b64)
    if not data:
        return {"ok": False, "error": "تعذّر قراءة الصورة"}
    if len(data) > MAX_BYTES:
        return {"ok": False, "error": "الصورة كبيرة جداً (الحد 1.5 ميغابايت)"}
    ext = _image_ext(data)
    if ext is None:
        return {"ok": False, "error": "صيغة الصورة غير مدعومة (JPG أو PNG فقط)"}
    with _LOCK:
        folder = _folder(base_dir)
        os.makedirs(folder, exist_ok=True)
        recs = _load(folder)
        entry_id = uuid.uuid4().hex
        fname = entry_id + ext
        fpath = os.path.join(folder, fname)
        tmp = fpath + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, fpath)
        recs.append({"id": entry_id, "kind": kind, "label": TEST_LABEL, "file": fname, "added": int(time.time())})
        _save(folder, recs)
    return {"ok": True, "id": entry_id}


def list_entries(base_dir):
    """Return the entries with their images as data URLs. Only the test label is ever shown."""
    with _LOCK:
        folder = _folder(base_dir)
        recs = _load(folder) if os.path.isdir(folder) else []
        out = []
        for r in recs:
            img = ""
            fpath = os.path.join(folder, r.get("file", ""))
            if r.get("file") and os.path.basename(r["file"]) == r["file"] and os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    mime = "image/png" if r["file"].endswith(".png") else "image/jpeg"
                    img = f"data:{mime};base64," + base64.b64encode(f.read()).decode("ascii")
            out.append({"id": r.get("id", ""), "kind": r.get("kind", ""), "label": TEST_LABEL,
                        "added": r.get("added", 0), "img": img})
    return {"ok": True, "notice": NOTICE if out else "", "entries": out}


def delete_entry(base_dir, entry_id):
    """Remove one entry: its image file and its record."""
    with _LOCK:
        folder = _folder(base_dir)
        recs = _load(folder) if os.path.isdir(folder) else []
        target = [r for r in recs if r.get("id") == entry_id]
        if not target:
            return {"ok": False, "error": "العينة غير موجودة"}
        for r in target:
            fname = r.get("file", "")
            if fname and os.path.basename(fname) == fname:
                fpath = os.path.join(folder, fname)
                if os.path.isfile(fpath):
                    os.remove(fpath)
        _save(folder, [r for r in recs if r.get("id") != entry_id])
    return {"ok": True}


def _selftest():
    """Synthetic check: add a face and a plate, delete both, and confirm the folder is empty."""
    import re

    def png(w, h, rgb):
        rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
        def chunk(tag, body):
            return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))

    fails = []

    def check(name, ok):
        print(("PASS " if ok else "FAIL ") + name)
        if not ok:
            fails.append(name)

    tmp = tempfile.mkdtemp(prefix="mersad_test_entries_")
    try:
        folder = _folder(tmp)
        face_img = base64.b64encode(png(8, 8, (200, 120, 90))).decode("ascii")
        plate_img = base64.b64encode(png(16, 4, (250, 250, 250))).decode("ascii")

        r = add_entry(tmp, "face", face_img, consent=False)
        check("refused without consent", r["ok"] is False and not os.path.exists(folder))
        r = add_entry(tmp, "person", face_img, consent=True)
        check("refused unknown kind", r["ok"] is False and not os.path.exists(folder))
        r = add_entry(tmp, "face", base64.b64encode(b"GIF89a....").decode("ascii"), consent=True)
        check("refused unsupported image format", r["ok"] is False and not os.path.exists(folder))

        f_res = add_entry(tmp, "face", face_img, consent=True)
        p_res = add_entry(tmp, "plate", plate_img, consent=True)
        check("face and plate test entries added", f_res["ok"] and p_res["ok"])

        listed = list_entries(tmp)
        entries = listed["entries"]
        check("two entries listed with notice", len(entries) == 2 and listed["notice"] == NOTICE)
        check("every label is only the test label",
              all(e["label"] == TEST_LABEL for e in entries))
        check("listed records carry no extra fields",
              all(set(e) == {"id", "kind", "label", "added", "img"} for e in entries))
        check("images are returned as image data", all(e["img"].startswith("data:image/") for e in entries))
        check("files stored in the test folder only",
              sorted(os.listdir(folder)) == sorted([INDEX_NAME] + [f"{f_res['id']}.png", f"{p_res['id']}.png"]))

        d1 = delete_entry(tmp, f_res["id"])
        check("delete face entry", d1["ok"] is True and len(list_entries(tmp)["entries"]) == 1)
        check("deleting twice is refused", delete_entry(tmp, f_res["id"])["ok"] is False)
        d2 = delete_entry(tmp, p_res["id"])
        check("delete plate entry", d2["ok"] is True)

        after = list_entries(tmp)
        check("nothing listed after deleting both", after["entries"] == [] and after["notice"] == "")
        check("folder is empty after deleting both", os.path.isdir(folder) and os.listdir(folder) == [])
        check("no network or cloud imports in this module",
              not re.search(r"^\s*import (socket|urllib|requests|http)|^\s*from (urllib|http) ",
                            open(os.path.abspath(__file__), encoding="utf-8").read(), re.M))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("ALL PASSED" if not fails else f"FAILED: {len(fails)}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(_selftest())

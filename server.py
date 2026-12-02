#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 PloPp — see LICENSE and THIRD_PARTY_NOTICES.md
"""lan-scanner-service — a tiny, dependency-free web UI for a SANE network scanner.

Pages are stored exactly as the scanner's JPEG output and embedded into PDFs
without re-encoding (DCTDecode), so building a PDF is basically a file concat.
"""
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

# SANE device string, e.g. "xerox_mfp:tcp 192.168.1.50 9400" or "airscan:e0:My Printer".
# Empty = use the first scanner SANE finds at startup.
DEVICE = os.environ.get("SCANNER_DEVICE", "").strip()
DATA = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("PORT", "8090"))
SCAN_TIMEOUT = int(os.environ.get("SCAN_TIMEOUT", "300"))
SCANIMAGE = os.environ.get("SCANIMAGE", "scanimage")  # path to a specific SANE build
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PAGES = os.path.join(DATA, "pages")
INDEX = os.path.join(DATA, "pages.json")
PREVIEW = os.path.join(DATA, "preview.jpg")

RESOLUTIONS = (75, 100, 150, 200, 300, 600)
MODES = ("Color", "Gray")
GLASS_W, GLASS_H = 216.0, 297.0  # mm (scanner max ~216.07 x 297.18)
PREVIEW_RES = 75
ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")

BAND_RE = re.compile(r"size per band v: (\d+)")
PROGRESS_RE = re.compile(r"Progress: ([\d.]+)%")
DEBUG_LINE_RE = re.compile(r"^\s*\[")
_m = BACKEND = NET_HOST = NET_PORT = None


def resolve_device():
    """Pick the configured device, or auto-detect the first one SANE lists."""
    global DEVICE, BACKEND, NET_HOST, NET_PORT, _m
    if not DEVICE:
        try:
            r = subprocess.run([SCANIMAGE, "-f", "%d%n"], capture_output=True, text=True, timeout=30)
            found = [d for d in r.stdout.splitlines() if d.strip()]
        except (OSError, subprocess.TimeoutExpired):
            found = []
        DEVICE = found[0] if found else ""
    BACKEND = DEVICE.split(":", 1)[0] if DEVICE else None
    _m = re.match(r"^(\w+):tcp\s+(\S+)\s+(\d+)$", DEVICE)
    if _m:
        NET_HOST, NET_PORT = _m.group(2), int(_m.group(3))


def write_sane_config():
    """Private SANE config dir that loads only the one backend we need: fast
    startup (no USB/network probing of 80+ backends) and /etc/sane.d is untouched."""
    if not _m:
        return
    backend = _m.group(1)
    conf = os.path.join(DATA, "sane.d")
    os.makedirs(conf, exist_ok=True)
    with open(os.path.join(conf, "dll.conf"), "w") as f:
        f.write(backend + "\n")
    with open(os.path.join(conf, f"{backend}.conf"), "w") as f:
        f.write(f"tcp {NET_HOST} {NET_PORT}\n")
    os.environ["SANE_CONFIG_DIR"] = conf  # no trailing ':' → system dirs are not searched


# ---------------------------------------------------------------- JPEG / PDF

def jpeg_info(path):
    """Return (width, height, components) from a JPEG's SOF marker."""
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            raise ValueError("not a JPEG")
        while True:
            m = f.read(2)
            if len(m) < 2 or m[0] != 0xFF:
                raise ValueError("corrupt JPEG")
            marker = m[1]
            while marker == 0xFF:
                marker = f.read(1)[0]
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                continue
            seglen = int.from_bytes(f.read(2), "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                seg = f.read(seglen - 2)
                h = int.from_bytes(seg[1:3], "big")
                w = int.from_bytes(seg[3:5], "big")
                return w, h, seg[5]
            f.seek(seglen - 2, 1)


def build_pdf(pages):
    """pages: list of page dicts (from Store). Returns PDF bytes."""
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}

    def add(num, body):
        offsets[num] = len(out)
        out.extend(b"%d 0 obj\n" % num)
        out.extend(body)
        out.extend(b"\nendobj\n")

    n = len(pages)
    kids = " ".join(f"{3 + 3 * i} 0 R" for i in range(n))
    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add(2, f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    for i, p in enumerate(pages):
        pn, cn, im = 3 + 3 * i, 4 + 3 * i, 5 + 3 * i
        wpt, hpt = p["w"] * 72 / p["res"], p["h"] * 72 / p["res"]
        add(pn, (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {wpt:.2f} {hpt:.2f}] "
                 f"/Rotate {p.get('rot', 0)} /Resources << /XObject << /Im0 {im} 0 R >> >> "
                 f"/Contents {cn} 0 R >>").encode())
        content = f"q {wpt:.2f} 0 0 {hpt:.2f} 0 0 cm /Im0 Do Q".encode()
        add(cn, b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
        with open(page_path(p["id"]), "rb") as f:
            jpg = f.read()
        cs = {1: "/DeviceGray", 3: "/DeviceRGB",
              4: "/DeviceCMYK /Decode [1 0 1 0 1 0 1 0]"}.get(p["c"], "/DeviceRGB")
        add(im, (f"<< /Type /XObject /Subtype /Image /Width {p['w']} /Height {p['h']} "
                 f"/ColorSpace {cs} /BitsPerComponent 8 /Filter /DCTDecode "
                 f"/Length {len(jpg)} >>\nstream\n").encode() + jpg + b"\nendstream")
    xref = len(out)
    total = 3 + 3 * n
    out.extend(f"xref\n0 {total}\n0000000000 65535 f \n".encode())
    for k in range(1, total):
        out.extend(b"%010d 00000 n \n" % offsets[k])
    out.extend(f"trailer\n<< /Size {total} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(out)


def make_thumb(src, dst, width):
    """DCT-domain downscale with libjpeg-turbo (milliseconds). Falls back to a copy."""
    scale = 8
    while scale > 1 and width // scale < 300:
        scale //= 2
    try:
        d = subprocess.Popen(["djpeg", "-scale", f"1/{scale}", src], stdout=subprocess.PIPE)
        with open(dst, "wb") as f:
            c = subprocess.run(["cjpeg", "-quality", "80", "-optimize"],
                               stdin=d.stdout, stdout=f, check=False)
        d.stdout.close()
        if d.wait() == 0 and c.returncode == 0:
            return
    except FileNotFoundError:
        pass
    with open(src, "rb") as s, open(dst, "wb") as f:
        f.write(s.read())


def page_path(pid):
    return os.path.join(PAGES, pid + ".jpg")


def thumb_path(pid):
    return os.path.join(PAGES, pid + ".thumb.jpg")


# ---------------------------------------------------------------- scanner

class ScanError(Exception):
    pass


class Busy(Exception):
    pass


class Scanner:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.kind = None
        self.started = None
        self.cancelled = False

    def status(self):
        s = {"busy": self.lock.locked(), "kind": self.kind,
             "elapsed": round(time.time() - self.started, 1) if self.started else None}
        if self.started:
            s.update(progress=round(self.progress, 4), phase=self.phase,
                     area=self.area, band=round(self.band, 4))
        return s

    def _watch(self, stream, total_lines, errors):
        """Follow scanimage's stderr and turn it into real progress.

        Two sources, whichever is further along:
        - `scanimage -p` prints "Progress: x%" (generic, but some backends only
          deliver data at the very end);
        - the xerox_mfp backend's debug log announces every band it reads from
          the scanner ("size per band v: 128"), i.e. lines actually transferred.
        """
        lines_done, buf = 0, b""
        for chunk in iter(lambda: stream.read1(4096), b""):
            buf += chunk
            *parts, buf = re.split(rb"[\r\n]", buf)
            for raw in parts:
                line = raw.decode(errors="replace")
                m = BAND_RE.search(line)
                if m:
                    v = int(m.group(1))
                    lines_done += v
                    self.band = v / total_lines
                    self.phase = "scanning"
                    self.progress = max(self.progress, min(1.0, lines_done / total_lines))
                    continue
                m = PROGRESS_RE.search(line)
                if m:
                    self.progress = max(self.progress, min(1.0, float(m.group(1)) / 100))
                    if self.progress > 0:
                        self.phase = "scanning"
                    continue
                if line.strip() and not DEBUG_LINE_RE.match(line):
                    errors.append(line.strip())

    def scan(self, out, res, mode, area, kind):
        if not self.lock.acquire(blocking=False):
            raise Busy()
        tmp = out + ".part"
        try:
            self.kind, self.started, self.cancelled = kind, time.time(), False
            self.progress, self.band, self.phase = 0.0, 0.0, "starting"
            l, t, w, h = area
            self.area = {"l": l, "t": t, "w": w, "h": h}
            args = [SCANIMAGE, "-d", DEVICE, "--format=jpeg", "-p",
                    "--resolution", str(res), "--mode", mode,
                    "-l", str(l), "-t", str(t), "-x", str(w), "-y", str(h)]
            env = dict(os.environ)
            if BACKEND == "xerox_mfp":
                env["SANE_DEBUG_XEROX_MFP"] = "4"  # band-level progress, see _watch
            errors = []
            with open(tmp, "wb") as f:
                self.proc = subprocess.Popen(args, stdout=f, stderr=subprocess.PIPE, env=env)
                timer = threading.Timer(SCAN_TIMEOUT, self.proc.kill)
                timer.start()
                try:
                    self._watch(self.proc.stderr, max(1, round(h / 25.4 * res)), errors)
                    self.proc.wait()
                finally:
                    timer.cancel()
                timed_out = self.proc.returncode == -9 and not self.cancelled
            if self.cancelled:
                raise ScanError("Cancelled")
            if timed_out:
                raise ScanError("Scan timed out")
            if self.proc.returncode != 0 or os.path.getsize(tmp) == 0:
                raise ScanError(errors[-1] if errors else f"scanimage exited {self.proc.returncode}")
            os.replace(tmp, out)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
            self.proc, self.kind, self.started = None, None, None
            self.lock.release()

    def cancel(self):
        p = self.proc
        if p and p.poll() is None:
            self.cancelled = True
            p.terminate()
            return True
        return False


def reachable():
    if not DEVICE:
        return False
    if not NET_HOST:
        return None
    try:
        with socket.create_connection((NET_HOST, NET_PORT), timeout=0.8):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------- page store

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        try:
            with open(INDEX) as f:
                self.pages = [p for p in json.load(f) if os.path.exists(page_path(p["id"]))]
        except (OSError, ValueError):
            self.pages = []

    def _save(self):
        tmp = INDEX + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.pages, f)
        os.replace(tmp, INDEX)

    def list(self):
        with self.lock:
            return list(self.pages)

    def get(self, pid):
        with self.lock:
            return next((p for p in self.pages if p["id"] == pid), None)

    def add(self, page):
        with self.lock:
            self.pages.append(page)
            self._save()

    def update(self, pid, **kw):
        with self.lock:
            for p in self.pages:
                if p["id"] == pid:
                    p.update(kw)
                    self._save()
                    return p
        return None

    def delete(self, pids):
        with self.lock:
            keep = []
            for p in self.pages:
                if p["id"] in pids:
                    for path in (page_path(p["id"]), thumb_path(p["id"])):
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                else:
                    keep.append(p)
            self.pages = keep
            self._save()


scanner = Scanner()
store = None


def parse_area(a):
    if not a:
        return (0, 0, GLASS_W, GLASS_H)
    l = max(0.0, min(GLASS_W, float(a.get("l", 0))))
    t = max(0.0, min(GLASS_H, float(a.get("t", 0))))
    w = max(10.0, min(GLASS_W - l, float(a.get("w", GLASS_W))))
    h = max(10.0, min(GLASS_H - t, float(a.get("h", GLASS_H))))
    return tuple(round(v) for v in (l, t, w, h))


def page_name(v):
    """Free-text page label: single line, trimmed, max 120 chars."""
    return " ".join(str(v or "").split())[:120]


def safe_name(name, default):
    name = re.sub(r"[^\w\-. ]+", "", (name or "").strip())[:100].strip(" .")
    return name or default


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "lan-scanner/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("ACCESS_LOG"):
            super().log_message(fmt, *args)

    # -- helpers
    def send(self, code, body=b"", ctype="application/octet-stream", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200):
        self.send(code, json.dumps(obj).encode(), "application/json",
                  {"Cache-Control": "no-store"})

    def error(self, code, msg):
        self.json({"error": msg}, code)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except ValueError:
            return {}

    def file(self, path, ctype, cache, download=None):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return self.error(404, "not found")
        headers = {"Cache-Control": cache}
        if download:
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download)}"
        self.send(200, data, ctype, headers)

    # -- routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = u.path
        if path in ("/", "/index.html"):
            return self.file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8", "no-cache")
        if path == "/favicon.svg":
            return self.file(os.path.join(STATIC, "favicon.svg"), "image/svg+xml", "max-age=86400")
        if path == "/api/status":
            return self.json({**scanner.status(), "reachable": reachable(), "device": DEVICE,
                              "resolutions": RESOLUTIONS, "modes": MODES,
                              "glass": [GLASS_W, GLASS_H]})
        if path == "/api/pages":
            return self.json(store.list())
        if path == "/preview.jpg":
            return self.file(PREVIEW, "image/jpeg", "no-store")
        m = re.match(r"^/pages/([\w-]+?)(\.thumb)?\.jpg$", path)
        if m and ID_RE.match(m.group(1)):
            pid = m.group(1)
            p = thumb_path(pid) if m.group(2) else page_path(pid)
            dl = None
            if "dl" in q:
                pg = store.get(pid) or {}
                dl = safe_name(pg.get("name"), f"scan-{pid}") + ".jpg"
            return self.file(p, "image/jpeg", "public, max-age=31536000, immutable", dl)
        if path == "/api/pdf":
            ids = [i for i in (q.get("ids", [""])[0]).split(",") if i]
            pages = [store.get(i) for i in ids] if ids else store.list()
            pages = [p for p in pages if p]
            if not pages:
                return self.error(400, "no pages")
            name = safe_name(q.get("name", [""])[0], time.strftime("scan-%Y%m%d-%H%M%S"))
            if not name.lower().endswith(".pdf"):
                name += ".pdf"
            return self.send(200, build_pdf(pages), "application/pdf", {
                "Cache-Control": "no-store",
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
        self.error(404, "not found")

    def do_POST(self):
        path = urlparse(self.path).path
        b = self.body()
        if path in ("/api/scan", "/api/preview") and not DEVICE:
            return self.error(503, "No scanner configured (set SCANNER_DEVICE)")
        if path in ("/api/scan", "/api/preview"):
            preview = path == "/api/preview"
            try:
                res = PREVIEW_RES if preview else int(b.get("resolution", 300))
                mode = "Gray" if preview else b.get("mode", "Color")
                area = parse_area(None if preview else b.get("area"))
            except (TypeError, ValueError):
                return self.error(400, "bad parameters")
            if res not in RESOLUTIONS or mode not in MODES:
                return self.error(400, "bad resolution or mode")
            if preview:
                out = PREVIEW
            else:
                pid = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
                out = page_path(pid)
            try:
                scanner.scan(out, res, mode, area, "preview" if preview else "page")
            except Busy:
                return self.error(409, "Scanner is busy")
            except ScanError as e:
                return self.error(502, str(e))
            if preview:
                return self.json({"url": f"/preview.jpg?t={int(time.time() * 1000)}"})
            try:
                w, h, c = jpeg_info(out)
            except (ValueError, IndexError):
                os.remove(out)
                return self.error(502, "Scanner returned an unreadable image")
            make_thumb(out, thumb_path(pid), w)
            page = {"id": pid, "name": page_name(b.get("name")), "res": res, "mode": mode, "w": w, "h": h, "c": c, "rot": 0,
                    "size": os.path.getsize(out), "created": int(time.time())}
            store.add(page)
            return self.json(page, 201)
        if path == "/api/cancel":
            return self.json({"cancelled": scanner.cancel()})
        m = re.match(r"^/api/pages/([\w-]+)/rotate$", path)
        if m:
            p = store.get(m.group(1))
            if not p:
                return self.error(404, "not found")
            rot = (p.get("rot", 0) + int(b.get("deg", 90))) % 360
            return self.json(store.update(p["id"], rot=rot - rot % 90))
        m = re.match(r"^/api/pages/([\w-]+)/name$", path)
        if m:
            p = store.update(m.group(1), name=page_name(b.get("name")))
            return self.json(p) if p else self.error(404, "not found")
        if path == "/api/pages/delete":
            ids = set(b.get("ids") or [])
            store.delete(ids)
            return self.json({"deleted": len(ids)})
        self.error(404, "not found")


def main():
    global store
    os.makedirs(PAGES, exist_ok=True)
    resolve_device()
    write_sane_config()
    store = Store()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"lan-scanner listening on :{PORT} (device: {DEVICE or 'NONE - set SCANNER_DEVICE'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

"""A local socket with only QQ login status and QR operations."""

import base64
import hashlib
import json
import os
import pwd
import re
import socket
import socketserver
import struct
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

PANEL = "http://127.0.0.1:6100/api/"
MAX_REPLY = 262144
QR_URL = re.compile(r"https://txz\.qq\.com/[^\s]{1,1900}")
QR_FILE = Path("/srv/siqq/cache/qrcode.png")
QR_LIFETIME_SECONDS = 125
SCAN_GRACE_SECONDS = 180


class PanelError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Panel:
    def __init__(self):
        self.session = None
        self.last_auth = float("-inf")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _post(self, path, body, credential=None):
        headers = {"Content-Type": "application/json"}
        if credential:
            headers["Authorization"] = "Bearer " + credential
        request = urllib.request.Request(PANEL + path, data=json.dumps(body).encode(), headers=headers)
        try:
            with self.opener.open(request, timeout=5) as reply:
                raw = reply.read(MAX_REPLY + 1)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                self.session = None
            raise PanelError from None
        except OSError:
            raise PanelError from None
        if len(raw) > MAX_REPLY:
            raise PanelError
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            raise PanelError from None
        if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            if isinstance(payload, dict) and payload.get("message") == "Unauthorized":
                self.session = None
            raise PanelError
        return payload["data"]

    def post(self, path):
        now = time.monotonic()
        if self.session is None or now - self.last_auth >= 1200:
            if now - self.last_auth < 18:
                raise PanelError
            self.last_auth = now
            secret = json.loads(Path("/srv/siqq/config/webui.json").read_text())["token"]
            digest = hashlib.sha256((secret + ".napcat").encode()).hexdigest()
            response = self._post("auth/login", {"hash": digest})
            credential = response.get("Credential")
            if not isinstance(credential, str) or not re.fullmatch(r"[A-Za-z0-9+/=]{1,4096}", credential):
                raise PanelError
            self.session = credential
        return self._post("QQLogin/" + path, {}, self.session)


def png_bytes(value):
    if value.startswith("data:image/png;base64,"):
        blob = base64.b64decode(value.split(",", 1)[1], validate=True)
        if 64 <= len(blob) <= MAX_REPLY and blob.startswith(b"\x89PNG\r\n\x1a\n"):
            return blob
        raise PanelError
    if not QR_URL.fullmatch(value):
        raise PanelError
    from qrcode import QRCode

    code = QRCode(border=4)
    code.add_data(value)
    matrix = code.get_matrix()
    scale = 8
    width = len(matrix) * scale
    scanlines = bytearray()
    for row in matrix:
        stripe = b"\0" + b"".join((b"\0" if dark else b"\xff") * scale for dark in row)
        scanlines.extend(stripe * scale)

    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))

    header = struct.pack("!IIBBBBB", width, width, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b"")


class LoginQR:
    def __init__(self, panel=None):
        self.panel = panel if panel is not None else Panel()
        self.lock = threading.Lock()
        self.last_refresh = float("-inf")
        self.current_value = None
        self.current_since = None
        self.last_image_value = None
        self.image = None

    def status(self, *, replace_unconfirmed=False):
        result = self.panel.post("CheckLoginStatus")
        phase = result.get("loginPhase")
        if result.get("isLogin") is True and result.get("coreReady") is True and result.get("isOffline") is not True:
            self.current_value, self.current_since = None, None
            self.last_image_value, self.image = None, None
            return "online"
        if phase == "initializing" or result.get("qrLoginAccepted") is True:
            return "confirming"
        if phase == "qrcode_scanned":
            if replace_unconfirmed:
                return "scan"
            self._track(self._value())
            return "stale_scan" if self._age() >= SCAN_GRACE_SECONDS else "confirming"
        if phase in {"offline", "waiting_qrcode"} and (
            result.get("isLogin") is False or result.get("isOffline") is True
        ):
            return "scan"
        if phase in {"reconnecting", "generating_qrcode"}:
            return "starting"
        return "unavailable"

    def _value(self):
        value = self.panel.post("GetQQLoginQrcode").get("qrcode")
        return value if isinstance(value, str) and value else None

    def _track(self, value, *, fresh=False):
        if not value or value == self.current_value:
            return
        age = 0
        if self.current_value is None and not fresh:
            try:
                age = max(0, time.time() - QR_FILE.stat().st_mtime)
            except OSError:
                pass
        self.current_value = value
        self.current_since = time.monotonic() - age

    def _age(self):
        return time.monotonic() - self.current_since if self.current_since is not None else 0

    def query(self, action):
        with self.lock:
            manual_refresh = action == "refresh"
            phase = self.status(replace_unconfirmed=manual_refresh)
            if action == "status":
                return {"state": "scan" if phase == "stale_scan" else phase}
            if phase not in {"scan", "stale_scan"}:
                return {"state": phase}

            value = self._value()
            self._track(value)
            needs_automatic_refresh = (
                phase == "stale_scan" or not value or self._age() >= QR_LIFETIME_SECONDS
            ) and time.monotonic() - self.last_refresh >= 12
            if manual_refresh or needs_automatic_refresh:
                self.last_refresh = time.monotonic()
                result = self.panel.post("RefreshQRcode")
                if result.get("restarting"):
                    return {"state": "starting"}
                for _ in range(12):
                    current = self._value()
                    if current and current != value:
                        value = current
                        self._track(value, fresh=True)
                        break
                    time.sleep(.25)
                else:
                    return {"state": "starting"}
            elif phase == "stale_scan" or self._age() >= QR_LIFETIME_SECONDS:
                return {"state": "starting"}
            if not value:
                return {"state": "starting"}
            if value != self.last_image_value:
                self.image = base64.b64encode(png_bytes(value)).decode("ascii")
                self.last_image_value = value
            return {
                "state": "scan",
                "generation": hashlib.sha256(value.encode()).hexdigest()[:40],
                "png": self.image,
            }


def run(listener):
    controller = LoginQR()
    peer_uid = pwd.getpwnam("sibot").pw_uid

    class Control(socketserver.StreamRequestHandler):
        def handle(self):
            peer = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _, uid, _ = struct.unpack("3i", peer)
            if uid not in {0, peer_uid}:
                return
            self.request.settimeout(8)
            try:
                verb = self.rfile.readline(20)
                if verb not in {b"status\n", b"qr\n", b"refresh\n"}:
                    return
                result = controller.query(verb.decode("ascii").strip())
            except (PanelError, OSError, ValueError, KeyError):
                result = {"state": "unavailable"}
            self.wfile.write(json.dumps(result, separators=(",", ":")).encode() + b"\n")

    with socketserver.ThreadingUnixStreamServer("", Control, bind_and_activate=False) as service:
        service.socket.close()
        service.socket = listener
        service.daemon_threads = True
        service.serve_forever()


if __name__ == "__main__":
    if int(os.environ.get("LISTEN_FDS", "0")) != 1 or int(os.environ.get("LISTEN_PID", "0")) != os.getpid():
        raise SystemExit("Expected the private systemd socket")
    run(socket.socket(fileno=3))

"""Browser viewer + control API on CONTROL_PORT (27180).

  GET /            page: the Android screen, mouse/wheel/keyboard input
  GET /ws          WebSocket: fMP4 video out (Media Source Extensions), JSON input in
  GET /status      session state (running/paused/stopped/booting), viewers, idle time
  GET /screenshot  PNG    GET /start?pkg=...    GET /input/<cmd> (same as the glasses)

Opening the page wakes Android (see session.py); closing it starts the idle timer.
The browser stream is its own encoder (WEB_HEIGHT, default 720p) next to the glasses'.
"""
import base64, hashlib, json, os, shlex, socket, struct, subprocess, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from session import session, adb, SERIAL
from inject import injector
import apps

_refresh_at = [0.0]
def refresh_apps_later(delay=0):
    """Re-read the installed apps in the background (at most every 2 min)."""
    if time.time() - _refresh_at[0] < 120:
        return
    _refresh_at[0] = time.time()
    def run():
        time.sleep(delay)
        try:
            session.ensure_running()
            n = sum(1 for a in apps.refresh() if a["pinned"])
            log("apps refreshed,", n, "pinned")
        except Exception as e:
            log("apps refresh failed:", e)
    threading.Thread(target=run, daemon=True).start()

PORT = int(os.environ.get("CONTROL_PORT", "27180"))
import hmac
PASSWORD = os.environ.get("PASSWORD") or os.environ.get("TOKEN", "")
COOKIE = hmac.new(PASSWORD.encode(), b"xreal-cloud-web", hashlib.sha256).hexdigest() if PASSWORD else ""
LOGIN = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>XREAL Cloud</title>
<style>body{background:#111;color:#ddd;font:16px system-ui;display:flex;height:100vh;margin:0;align-items:center;justify-content:center}
form{display:flex;flex-direction:column;gap:12px;width:260px}input,button{font:inherit;padding:10px;border-radius:8px;border:1px solid #444;background:#1d1d1d;color:#ddd}
button{background:#2d5bd7;border:0;color:#fff;cursor:pointer}.e{color:#f77;min-height:1em}</style></head>
<body><form method="post" action="/login"><b>XREAL Cloud Android</b>
<input type="password" name="password" placeholder="Пароль" autofocus><button>Войти</button><div class="e">%s</div></form></body></html>"""
WEB_H = int(os.environ.get("WEB_HEIGHT", "720"))
WEB_QP = os.environ.get("WEB_QP", "26")
DRI = os.environ.get("DRI", "/dev/dri/renderD128")
HERE = os.path.dirname(os.path.abspath(__file__))

def log(*a):
    print("[web]", time.strftime("%H:%M:%S"), *a, flush=True)

def ws_send(sock, payload, opcode=2):
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126: head += bytes([n])
    elif n < 65536: head += bytes([126]) + struct.pack(">H", n)
    else: head += bytes([127]) + struct.pack(">Q", n)
    sock.sendall(head + payload)

def ws_recv(sock):
    """-> (opcode, payload) or None on close"""
    def exact(n):
        buf = b""
        while len(buf) < n:
            part = sock.recv(n - len(buf))
            if not part: raise OSError("closed")
            buf += part
        return buf
    b1, b2 = exact(2)
    n = b2 & 0x7f
    if n == 126: n = struct.unpack(">H", exact(2))[0]
    elif n == 127: n = struct.unpack(">Q", exact(8))[0]
    mask = exact(4) if b2 & 0x80 else b"\0\0\0\0"
    data = bytearray(exact(n))
    for i in range(n): data[i] ^= mask[i % 4]
    return b1 & 0x0f, bytes(data)

def codec_string(h264):
    i = h264.find(b"\x00\x00\x01\x67")
    if i < 0 or i + 7 > len(h264): return None
    p, c, l = h264[i + 4], h264[i + 5], h264[i + 6]
    return "avc1.%02x%02x%02x" % (p, c, l)

def web_encoder():
    w = (WEB_H * 16 // 9) // 2 * 2
    # constant frame rate without damage tracking: the fMP4 muxer only emits a frame when the
    # next one arrives, so a still screen would otherwise never show its last picture
    return ["wf-recorder", "-y", "-o", "HEADLESS-1", "-D", "-r", os.environ.get("WEB_FPS", "30"),
            "-c", "h264_vaapi", "-d", DRI,
            "-F", f"scale_vaapi=w={w}:h={WEB_H}:format=nv12:out_range=full",
            "-p", "rc_mode=CQP", "-p", f"qp={WEB_QP}", "-p", "low_power=1", "-p", "bf=0",
            "-p", "g=60", "-m", "h264", "-f", "/dev/fd/3"]

def stream_ws(sock):
    try:
        session.viewer_start("browser")
    except OSError as exc:
        log("browser wake failed:", exc)
        return
    try:
        _stream_ws(sock)
    finally:
        session.viewer_end("browser")   # also when an encoder fails to start

def _stream_ws(sock):
    logf = open("/tmp/web-encoder.log", "ab")
    enc = subprocess.Popen(["sh", "-c", 'exec "$@" 3>&1 1>&2', "sh", *web_encoder()],
                           stdout=subprocess.PIPE, stderr=logf, bufsize=0)
    try:
        mux = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-fflags", "nobuffer",
                                "-use_wallclock_as_timestamps", "1", "-f", "h264", "-i", "pipe:0",
                                "-c", "copy", "-f", "mp4", "-movflags",
                                "empty_moov+default_base_moof+frag_every_frame", "pipe:1"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=logf, bufsize=0)
    except OSError:
        enc.kill()
        enc.wait()
        raise
    alive = [True]

    def feed():
        sent_codec = False
        head = b""
        try:
            while alive[0]:
                buf = enc.stdout.read(65536)
                if not buf: break
                if not sent_codec:
                    head += buf
                    codec = codec_string(head)
                    if codec:
                        ws_send(sock, json.dumps({"codec": codec}).encode(), opcode=1)
                        sent_codec = True
                mux.stdin.write(buf)
        except OSError:
            pass
        alive[0] = False

    def pump():
        try:
            while alive[0]:
                buf = mux.stdout.read(65536)
                if not buf: break
                ws_send(sock, buf)
        except OSError:
            pass
        alive[0] = False

    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=pump, daemon=True).start()
    try:
        while alive[0]:
            msg = ws_recv(sock)
            op, data = msg
            if op == 8: break
            if op == 9: ws_send(sock, data, opcode=10); continue
            if op != 1: continue
            try:
                ev = json.loads(data)
                cmd = ev.get("cmd", "")
                session.touch()
                injector.handle(cmd.strip("/").split("/"))
            except (ValueError, OSError) as e:
                log("input", data[:80], e)
    except OSError:
        pass
    finally:
        alive[0] = False
        for p in (enc, mux):
            if p.poll() is None:
                p.terminate()
                try: p.wait(3)
                except subprocess.TimeoutExpired: p.kill()

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        elif isinstance(body, str): body = body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)

    def authorized(self, q):
        if not PASSWORD:
            return True
        cookies = dict(c.strip().split("=", 1) for c in self.headers.get("Cookie", "").split(";") if "=" in c)
        return (hmac.compare_digest(cookies.get("xc", ""), COOKIE)
                or hmac.compare_digest(q.get("token", ""), PASSWORD)
                or hmac.compare_digest(self.headers.get("X-Token", ""), PASSWORD))

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/login":
            return self.reply(404, {"error": "unknown"})
        n = min(int(self.headers.get("Content-Length", "0") or 0), 4096)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode(errors="ignore"))
        if PASSWORD and hmac.compare_digest(form.get("password", [""])[0], PASSWORD):
            self.send_response(303)
            self.send_header("Set-Cookie", f"xc={COOKIE}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Strict")
            self.send_header("Location", "/"); self.send_header("Content-Length", "0"); self.end_headers()
            log("login ok from", self.client_address[0])
            return
        log("login FAILED from", self.client_address[0])
        time.sleep(1.5)   # slow down guessing
        return self.reply(401, LOGIN % "Неверный пароль", "text/html; charset=utf-8")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = u.path
        # /p/<password>/... : for clients that can only put the password into the URL path
        # (the glasses' portal-sync and cloud-open scripts)
        if p.startswith("/p/"):
            parts = p.split("/", 3)
            q["token"] = urllib.parse.unquote(parts[2]) if len(parts) > 2 else ""
            p = "/" + (parts[3] if len(parts) > 3 else "")
        if not self.authorized(q):
            if p == "/":
                return self.reply(200, LOGIN % "", "text/html; charset=utf-8")
            return self.reply(403, {"error": "password"})
        try:
            if p == "/":
                with open(os.path.join(HERE, "viewer.html"), "rb") as f:
                    return self.reply(200, f.read(), "text/html; charset=utf-8")
            if p == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
                key = self.headers["Sec-WebSocket-Key"]
                acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.send_response(101); self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade"); self.send_header("Sec-WebSocket-Accept", acc)
                self.end_headers(); self.wfile.flush()
                self.close_connection = True
                sock = self.connection
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return stream_ws(sock)
            if p == "/wake":
                threading.Thread(target=session.wake, daemon=True).start()
                return self.reply(200, session.status())
            if p == "/portal/cards.tsv":
                # the glasses opened their portal: get Android ready meanwhile
                threading.Thread(target=session.wake, daemon=True).start()
                refresh_apps_later(delay=5)
                return self.reply(200, apps.cards_tsv(), "text/tab-separated-values; charset=utf-8")
            if p.startswith("/portal/img/cloud/"):
                name = os.path.basename(p)
                path = os.path.join(apps.IMG_DIR, name)
                if not name.endswith(".png") or not os.path.isfile(path):
                    return self.reply(404, {"error": "no picture"})
                with open(path, "rb") as f:
                    return self.reply(200, f.read(), "image/png")
            if p == "/apps":
                session.touch()
                return self.reply(200, apps.refresh())
            if p == "/apps/pin":
                apps.set_pinned(q["pkg"], q.get("on", "1") == "1")
                session.touch()
                return self.reply(200, apps.refresh())
            if p.startswith("/apps/img/"):
                name = os.path.basename(p)
                path = os.path.join(apps.IMG_DIR, name)
                if not os.path.isfile(path):
                    return self.reply(404, {"error": "no picture"})
                with open(path, "rb") as f:
                    return self.reply(200, f.read(), "image/png")
            if p == "/status":
                return self.reply(200, {**session.status(), "focus": adb("shell", "dumpsys window | grep -m1 mCurrentFocus") if session.status()["state"] == "running" else ""})
            if p.startswith("/input/"):
                session.touch()
                ok = injector.handle(p[len("/input/"):].split("/"))
                return self.reply(204 if ok else 400, b"")
            if p == "/start":
                session.touch()
                out = adb("shell", "monkey", "-p", q["pkg"], "-c", "android.intent.category.LAUNCHER", "1")
                return self.reply(200, {"out": out[-200:]})
            if p == "/screenshot":
                session.touch()
                r = subprocess.run(["adb", "-s", SERIAL, "exec-out", "screencap", "-p"], capture_output=True, timeout=20)
                return self.reply(200, r.stdout, "image/png")
            return self.reply(404, {"error": "unknown"})
        except (OSError, subprocess.SubprocessError) as e:
            log("control request failed:", e)
            return self.reply(503, {"error": "Android unavailable"})
        except KeyError as e:
            return self.reply(400, {"error": f"missing {e}"})

    def log_message(self, *a): pass

def serve():
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()

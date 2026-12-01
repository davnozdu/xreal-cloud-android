#!/usr/bin/env python3
"""Tiny HTTP control API for the emulator (input, apps, status).

GET /status                 -> boot state, foreground app
GET /tap?x=&y=              GET /swipe?x1=&y1=&x2=&y2=&ms=
GET /key?code=KEYCODE_BACK  GET /text?t=hello
GET /start?pkg=com.google.android.youtube
GET /screenshot             -> PNG
"""
import os, subprocess, json, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("CONTROL_PORT", "27180"))
TOKEN = os.environ.get("TOKEN", "")
ADB = ["adb", "-s", "emulator-5554"]

def adb(*args, binary=False, timeout=20):
    r = subprocess.run(ADB + list(args), capture_output=True, timeout=timeout)
    return r.stdout if binary else r.stdout.decode(errors="ignore").strip()

class H(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        elif isinstance(body, str): body = body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if TOKEN and q.get("token") != TOKEN and self.headers.get("X-Token") != TOKEN:
            return self.reply(403, {"error": "token"})
        try:
            p = u.path
            if p == "/status":
                return self.reply(200, {
                    "boot": adb("shell", "getprop", "sys.boot_completed"),
                    "focus": adb("shell", "dumpsys window | grep -m1 mCurrentFocus")})
            if p == "/tap":
                adb("shell", "input", "tap", q["x"], q["y"]); return self.reply(200, {"ok": 1})
            if p == "/swipe":
                adb("shell", "input", "swipe", q["x1"], q["y1"], q["x2"], q["y2"], q.get("ms", "200"))
                return self.reply(200, {"ok": 1})
            if p == "/key":
                adb("shell", "input", "keyevent", q["code"]); return self.reply(200, {"ok": 1})
            if p == "/text":
                adb("shell", "input", "text", q["t"].replace(" ", "%s")); return self.reply(200, {"ok": 1})
            if p == "/start":
                out = adb("shell", "monkey", "-p", q["pkg"], "-c", "android.intent.category.LAUNCHER", "1")
                return self.reply(200, {"out": out})
            if p == "/screenshot":
                return self.reply(200, adb("exec-out", "screencap", "-p", binary=True), "image/png")
            return self.reply(404, {"error": "unknown"})
        except KeyError as e:
            return self.reply(400, {"error": f"missing {e}"})
        except Exception as e:
            return self.reply(500, {"error": str(e)})

    def log_message(self, *a): pass

ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()

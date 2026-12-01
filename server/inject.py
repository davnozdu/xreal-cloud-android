"""Fast input injection into the emulator through scrcpy-server (control only).

Same wire format XREAL Stream uses on the phone (scrcpy 5.0.1):
  tap/X/Y          finger down+up, X/Y in 0..10000 across the picture (AirMouse)
  scroll/X/Y/D     D notches (-4..4), positive = up
  back | home | recents | power
  key/CODE[/down|up]   any Android KEYCODE_* (number or name), for remotes/gamepads
  touch/ACTION/X/Y     ACTION down|move|up, for drags
"""
import os, socket, struct, subprocess, threading, time, random

VERSION = "5.0.1"
JAR = os.environ.get("SCRCPY_JAR", "/opt/cloud/scrcpy-server.jar")
SERIAL = os.environ.get("ADB_SERIAL", "emulator-5554")
LOCAL_PORT = 27183
FINGER = -2
KEYCODE, TEXT, TOUCH, SCROLL, BACK_OR_SCREEN_ON = 0, 1, 2, 3, 4
NAMED = {"back": 4, "home": 3, "recents": 187, "power": 26, "menu": 82, "enter": 66,
         "up": 19, "down": 20, "left": 21, "right": 22, "center": 23, "play": 85,
         "volup": 24, "voldown": 25, "mute": 164}
KEYNAMES = {}  # filled lazily from KEYCODE_* names via adb is overkill; accept common ones
for n, c in {"KEYCODE_BACK": 4, "KEYCODE_HOME": 3, "KEYCODE_DPAD_UP": 19, "KEYCODE_DPAD_DOWN": 20,
             "KEYCODE_DPAD_LEFT": 21, "KEYCODE_DPAD_RIGHT": 22, "KEYCODE_DPAD_CENTER": 23,
             "KEYCODE_ENTER": 66, "KEYCODE_MEDIA_PLAY_PAUSE": 85, "KEYCODE_BUTTON_A": 96,
             "KEYCODE_BUTTON_B": 97, "KEYCODE_BUTTON_X": 99, "KEYCODE_BUTTON_Y": 100,
             "KEYCODE_BUTTON_L1": 102, "KEYCODE_BUTTON_R1": 103, "KEYCODE_BUTTON_START": 108,
             "KEYCODE_BUTTON_SELECT": 109, "KEYCODE_ESCAPE": 111}.items():
    KEYNAMES[n] = c

def log(*a):
    print("[inject]", time.strftime("%H:%M:%S"), *a, flush=True)

def adb(*args, timeout=15):
    return subprocess.run(["adb", "-s", SERIAL, *args], capture_output=True, timeout=timeout)

class Injector:
    def __init__(self):
        self.lock = threading.Lock()
        self.sock = None
        self.proc = None
        self.size = (1920, 1080)

    # ---- connection ----
    def _screen_size(self):
        out = adb("shell", "wm", "size").stdout.decode(errors="ignore")
        size = out.strip().splitlines()[-1].split(":")[-1].strip() if out.strip() else ""
        try:
            w, h = (int(v) for v in size.split("x"))
            rot = adb("shell", "dumpsys input | grep -m1 -o 'orientation=[0-9]'").stdout.decode()
            if rot.strip().endswith(("1", "3")) or w < h:   # landscape AVD reports natural portrait size
                w, h = max(w, h), min(w, h)
            return w, h
        except ValueError:
            return self.size

    def _connect(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        scid = "%08x" % random.randrange(1, 0x7fffffff)
        adb("push", JAR, "/data/local/tmp/xreal-scrcpy.jar")
        adb("forward", "--remove", f"tcp:{LOCAL_PORT}")
        adb("forward", f"tcp:{LOCAL_PORT}", f"localabstract:scrcpy_{scid}")
        cmd = (f"CLASSPATH=/data/local/tmp/xreal-scrcpy.jar app_process / com.genymobile.scrcpy.Server {VERSION}"
               f" scid={scid} log_level=info tunnel_forward=true video=false audio=false control=true"
               f" cleanup=false send_device_meta=false send_dummy_byte=true clipboard_autosync=false")
        self.proc = subprocess.Popen(["adb", "-s", SERIAL, "shell", cmd],
                                     stdout=open("/tmp/scrcpy-control.log", "ab"), stderr=subprocess.STDOUT)
        for _ in range(50):
            time.sleep(0.2)
            try:
                s = socket.create_connection(("127.0.0.1", LOCAL_PORT), timeout=2)
                if s.recv(1) == b"\0":            # dummy byte: the server really accepted
                    s.settimeout(None)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    threading.Thread(target=self._drain, args=(s,), daemon=True).start()
                    self.sock = s
                    self.size = self._screen_size()
                    log("control connected, screen", self.size)
                    return
                s.close()
            except OSError:
                pass
        raise OSError("scrcpy control did not come up")

    def _drain(self, s):
        try:
            while s.recv(4096):
                pass
        except OSError:
            pass
        with self.lock:
            if self.sock is s:
                self.sock = None

    def send(self, data):
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None:
                        self._connect()
                    self.sock.sendall(data)
                    return True
                except OSError as e:
                    log("send failed:", e)
                    self.sock = None
            return False

    # ---- messages ----
    def _pos(self, x, y):
        w, h = self.size
        return struct.pack(">iiHH", x, y, w, h)

    def _xy(self, xs, ys):
        w, h = self.size
        cl = lambda v: max(0, min(10000, int(v)))
        return cl(xs) * (w - 1) // 10000, cl(ys) * (h - 1) // 10000

    def touch(self, action, x, y):
        # action 0 down, 1 up, 2 move
        pressure = 0 if action == 1 else 0xffff
        return struct.pack(">BBq", TOUCH, action, FINGER) + self._pos(x, y) + struct.pack(">HII", pressure, 0, 0)

    def key(self, code, action):
        return struct.pack(">BBiii", KEYCODE, action, code, 0, 0)

    def handle(self, parts):
        """parts: ['tap','5000','5000'] etc. Returns True when sent."""
        if not parts or not parts[0]:
            return False
        op = parts[0]
        if self.sock is None and not self.send(b""):
            return False
        if op == "tap" and len(parts) >= 3:
            x, y = self._xy(parts[1], parts[2])
            return self.send(self.touch(0, x, y) + self.touch(1, x, y))
        if op == "touch" and len(parts) >= 4:
            act = {"down": 0, "up": 1, "move": 2}.get(parts[1])
            if act is None: return False
            x, y = self._xy(parts[2], parts[3])
            return self.send(self.touch(act, x, y))
        if op == "scroll" and len(parts) >= 3:
            x, y = self._xy(parts[1], parts[2])
            n = max(-4, min(4, int(parts[3]))) if len(parts) > 3 else 1
            v = n * 2 * 0x7fff // 16
            return self.send(struct.pack(">B", SCROLL) + self._pos(x, y) + struct.pack(">hhI", 0, v, 0))
        if op in NAMED and len(parts) == 1:
            c = NAMED[op]
            return self.send(self.key(c, 0) + self.key(c, 1))
        if op == "key" and len(parts) >= 2:
            name = parts[1]
            code = int(name) if name.isdigit() else KEYNAMES.get(name.upper()) or NAMED.get(name.lower())
            if code is None: return False
            phase = parts[2] if len(parts) > 2 else "press"
            msg = {"down": self.key(code, 0), "up": self.key(code, 1)}.get(phase, self.key(code, 0) + self.key(code, 1))
            return self.send(msg)
        if op == "text" and len(parts) >= 2:
            from urllib.parse import unquote
            t = unquote("/".join(parts[1:])).encode()[:300]
            return self.send(struct.pack(">BI", TEXT, len(t)) + t)
        return False

injector = Injector()

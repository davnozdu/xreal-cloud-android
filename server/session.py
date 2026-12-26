"""Android on demand: the emulator runs only while someone uses it.

  running --(IDLE_PAUSE_MIN without viewers/input)--> paused   (VM stopped, RAM kept,
                                                               resumes in < 1 s)
  paused  --(IDLE_STOP_MIN  without viewers/input)--> stopped  (emulator exits and saves a
                                                               quick-boot snapshot)
  stopped --(a viewer or input)--> booting from the snapshot (~10-20 s; cold boot ~60 s)

Viewers (glasses /live, browser page) call viewer_start(), which blocks until Android is up.
BOOT_ON_START=1 starts Android with the container; 0 (default) waits for the first viewer.
"""
import os, subprocess, threading, time

PAUSE_MIN = float(os.environ.get("IDLE_PAUSE_MIN", "10"))
STOP_MIN = float(os.environ.get("IDLE_STOP_MIN", "60"))
SERIAL = os.environ.get("ADB_SERIAL", "emulator-5554")
RUN_EMU = "/tmp/run-emu.sh"

def log(*a):
    print("[session]", time.strftime("%H:%M:%S"), *a, flush=True)

def adb(*args, timeout=15):
    try:
        r = subprocess.run(["adb", "-s", SERIAL, *args], capture_output=True, timeout=timeout)
        return r.stdout.decode(errors="ignore").strip() if r.returncode == 0 else ""
    except subprocess.TimeoutExpired:
        return ""

def emulator_alive():
    return subprocess.run(["pgrep", "-f", "qemu-system"], capture_output=True).returncode == 0

class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        # one transition at a time (boot / resume / pause / stop): the idle loop and a new
        # viewer used to race, and a resume could run before a queued pause
        self.op = threading.Lock()
        self.viewers = 0
        self.last = time.monotonic()
        self.state = "unready" if emulator_alive() else "stopped"
        self.checked_at = float("-inf")
        self.booting = False
        threading.Thread(target=self._idle_loop, daemon=True).start()
        if os.environ.get("BOOT_ON_START", "0") == "1":
            threading.Thread(target=self.wake, daemon=True).start()

    # ---- state changes ----
    def _boot(self, alive):
        t0 = time.monotonic()
        if not alive:
            log("starting Android")
            subprocess.run(["swaymsg", "exec", RUN_EMU], capture_output=True, check=True, timeout=15)
        adb("wait-for-device", timeout=120)
        while time.monotonic() - t0 < 240:
            if adb("shell", "getprop", "sys.boot_completed") == "1":
                break
            time.sleep(1)
        else:
            raise TimeoutError("Android did not finish booting")
        adb("shell", "settings", "put", "system", "screen_off_timeout", "2147483647")
        adb("shell", "svc", "power", "stayon", "true")
        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        # back/home/recents bar at the bottom (hidden by Android in fullscreen video)
        adb("shell", "cmd", "overlay", "enable-exclusive", "--category",
            "com.android.internal.systemui.navbar.threebutton")
        # media at full level inside Android; the glasses set the loudness
        adb("shell", "cmd", "media_session", "volume", "--stream", "3", "--set", "15")
        log(f"Android up in {time.monotonic() - t0:.0f} s")

    def ensure_running(self):
        """Blocks until Android is usable."""
        with self.op:
            with self.cond:
                self.last = time.monotonic()
                state = self.state
            alive = emulator_alive()
            if state == "running" and alive:
                self.checked_at = time.monotonic()
                return
            if state == "paused" and alive:
                out = adb("emu", "avd", "start")
                if "OK" not in out.splitlines():
                    raise OSError("Android resume failed")
                with self.lock:
                    self.state = "running"
                    self.last = self.checked_at = time.monotonic()
                return
            with self.lock:
                self.booting = True
            up = False
            try:
                self._boot(alive)
                up = emulator_alive() and adb("shell", "getprop", "sys.boot_completed") == "1"
                if not up:
                    raise OSError("Android stopped during startup")
            except subprocess.SubprocessError as exc:
                raise OSError("Android launch failed") from exc
            finally:
                with self.cond:
                    self.state = "running" if up else "unready"
                    self.booting = False
                    self.last = self.checked_at = time.monotonic()
                    self.cond.notify_all()

    def wake(self):
        """Background warm-up without registering a viewer."""
        try:
            self.ensure_running()
        except (OSError, subprocess.SubprocessError) as exc:
            log("wake failed:", exc)

    def touch(self):
        # AirMouse can send dozens of events per second. Avoid spawning pgrep
        # for each packet, but always synchronize with pending idle transitions.
        with self.op, self.lock:
            self.last = time.monotonic()
            if self.state == "running" and self.last - self.checked_at < 1:
                return
        self.ensure_running()

    def viewer_start(self, kind):
        with self.lock:
            self.viewers += 1
            self.last = time.monotonic()
        log("viewer +", kind, "now", self.viewers)
        try:
            self.ensure_running()
        except Exception:
            self.viewer_end(kind)       # a failed wake must not keep Android awake forever
            raise

    def viewer_end(self, kind):
        with self.lock:
            self.viewers = max(0, self.viewers - 1)
            self.last = time.monotonic()
        log("viewer -", kind, "now", self.viewers)

    def status(self):
        with self.lock:
            return {"state": "booting" if self.booting else self.state, "viewers": self.viewers,
                    "idle_s": int(time.monotonic() - self.last),
                    "pause_after_min": PAUSE_MIN, "stop_after_min": STOP_MIN}

    def _idle_decision(self):
        with self.lock:
            if self.booting or self.viewers:
                return None
            idle = (time.monotonic() - self.last) / 60
            if self.state in ("running", "paused", "unready") and STOP_MIN > 0 and idle > STOP_MIN:
                return "stop"
            if self.state == "running" and PAUSE_MIN > 0 and idle > PAUSE_MIN:
                return "pause"
        return None

    def _idle_loop(self):
        while True:
            time.sleep(15)
            if not self._idle_decision():
                continue
            with self.op:
                # decided again under the transition lock: a viewer may have arrived
                action = self._idle_decision()
                if action == "pause":
                    out = adb("emu", "avd", "stop")
                    log(f"pause after {PAUSE_MIN:g} min idle:", out[:40])
                    if "OK" in out.splitlines():
                        with self.lock:
                            self.state = "paused"
                elif action == "stop":
                    log(f"stop after {STOP_MIN:g} min idle (saving snapshot)")
                    adb("emu", "avd", "start")          # a paused VM cannot save its snapshot
                    adb("emu", "kill", timeout=120)
                    for _ in range(120):
                        if not emulator_alive():
                            break
                        time.sleep(1)
                    if emulator_alive():
                        subprocess.run(["pkill", "-f", "qemu-system"])
                    alive = emulator_alive()
                    with self.lock:
                        self.state = "unready" if alive else "stopped"
                    log("Android still stopping" if alive else "Android stopped")

session = Session()

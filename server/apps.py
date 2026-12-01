"""Apps for the glasses portal: which Android apps are pinned, their names and icons.

Pinned = installed apps from the VIDEO_APPS list (auto) plus/minus the user's choice
saved in /data/pinned.json ({"add": [...], "remove": [...]}), edited from the browser.
Names and icons come from Android itself (helper/IconDump.java run with app_process);
each icon becomes a 16:9 card picture (PNG) in /data/portal/img.
"""
import glob, hashlib, json, os, shutil, subprocess, tempfile, threading
from session import adb

DATA = "/data"
PIN_FILE = f"{DATA}/pinned.json"
IMG_DIR = f"{DATA}/portal/img"
META_FILE = f"{DATA}/portal/apps.json"

VIDEO_APPS = [
    "com.google.android.youtube", "com.google.android.apps.youtube.kids",
    "org.xbmc.kodi", "com.plexapp.android", "com.edde746.plezy", "org.videolan.vlc",
    "com.netflix.mediaclient", "tv.twitch.android.app", "org.jellyfin.mobile",
    "com.mxtech.videoplayer.ad", "com.mxtech.videoplayer.pro", "is.xyz.mpv",
    "ru.kinopoisk", "ru.rutube.app", "ru.ivi.client", "ru.more.play", "ru.okko.android",
    "com.amazon.avod.thirdpartyclient", "com.disney.disneyplus", "com.hbo.hbonow",
    "com.wbd.stream", "com.apple.atve.androidtv.appletv", "com.crunchyroll.crunchyroid",
    "com.vk.vkvideo", "com.google.android.videos",
]

lock = threading.Lock()

def log(*a):
    print("[apps]", *a, flush=True)

def launchable():
    out = adb("shell", "cmd", "package", "query-activities", "--brief", "-a", "android.intent.action.MAIN",
              "-c", "android.intent.category.LAUNCHER", timeout=30)
    pkgs = []
    for line in out.splitlines():
        line = line.strip()
        if "/" in line and not line.startswith("priority"):
            p = line.split("/")[0]
            if p not in pkgs:
                pkgs.append(p)
    return pkgs

def load_pins():
    try:
        with open(PIN_FILE) as f:
            d = json.load(f)
        return set(d.get("add", [])), set(d.get("remove", []))
    except (OSError, ValueError):
        return set(), set()

def save_pins(add, remove):
    with open(PIN_FILE, "w") as f:
        json.dump({"add": sorted(add), "remove": sorted(remove)}, f, indent=1)

def load_meta():
    try:
        with open(META_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

ICONDUMP = "/opt/cloud/icondump.jar"

def package_version(pkg):
    out = adb("shell", "dumpsys", "package", pkg, "|", "grep", "-m1", "lastUpdateTime")
    return out.split("=", 1)[-1].strip()

def describe_many(pkgs, meta):
    """Labels + card pictures; Android draws the icons (IconDump via app_process)."""
    todo = []
    for pkg in pkgs:
        version = package_version(pkg)
        old = meta.get(pkg)
        if old and old.get("version") == version and os.path.exists(f"{IMG_DIR}/{old['img']}"):
            continue
        todo.append((pkg, version))
    if not todo:
        return
    adb("push", ICONDUMP, "/data/local/tmp/icondump.jar")
    adb("shell", "mkdir -p /data/local/tmp/icons && rm -f /data/local/tmp/icons/*")
    out = adb("shell", "CLASSPATH=/data/local/tmp/icondump.jar app_process / IconDump /data/local/tmp/icons "
              + " ".join(p for p, _ in todo), timeout=120)
    labels = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0] == "OK":
            labels[parts[1]] = parts[2]
        elif parts and parts[0] == "ERR":
            log("icon", line)
    tmp = tempfile.mkdtemp()
    try:
        subprocess.run(["adb", "-s", "emulator-5554", "pull", "/data/local/tmp/icons/.", tmp],
                       capture_output=True, timeout=60)
        os.makedirs(IMG_DIR, exist_ok=True)
        for pkg, version in todo:
            label = labels.get(pkg) or (meta.get(pkg) or {}).get("label") or pkg
            h = hashlib.sha1(f"{pkg}{version}".encode()).hexdigest()[:8]
            img = f"{pkg}-{h}.png"
            out_png = f"{IMG_DIR}/{img}"
            icon = f"{tmp}/{pkg}.png"
            if os.path.exists(icon):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x1e2430:s=480x270",
                                "-i", icon, "-filter_complex",
                                "[1]scale=190:190:flags=lanczos[i];[0][i]overlay=(W-w)/2:(H-h)/2:format=auto",
                                "-frames:v", "1", out_png], capture_output=True, timeout=30)
            if not os.path.exists(out_png):
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x1e2430:s=480x270",
                                "-vf", f"drawtext=text='{label[:1].upper()}':fontcolor=white:fontsize=150:"
                                "x=(w-tw)/2:y=(h-th)/2:fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                                "-frames:v", "1", out_png], capture_output=True, timeout=30)
            for stale in glob.glob(f"{IMG_DIR}/{pkg}-*.png"):
                if stale != out_png:
                    os.remove(stale)
            meta[pkg] = {"label": label, "img": img, "version": version}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def refresh():
    """Re-read installed apps; returns [{pkg,label,img,pinned,video}] for all launchable apps."""
    with lock:
        pkgs = launchable()
        add, remove = load_pins()
        meta = load_meta()
        try:
            describe_many(pkgs, meta)   # all launchable apps: the admin page shows every icon
        except Exception as e:
            log("icons:", e)
        result = []
        for pkg in pkgs:
            pinned = (pkg in add) or (pkg in VIDEO_APPS and pkg not in remove)
            entry = meta.get(pkg)
            result.append({"pkg": pkg, "label": (entry or {}).get("label", pkg),
                           "img": (entry or {}).get("img", ""), "pinned": pinned,
                           "video": pkg in VIDEO_APPS})
        os.makedirs(os.path.dirname(META_FILE), exist_ok=True)
        with open(META_FILE, "w") as f:
            json.dump(meta, f)
        return result

def set_pinned(pkg, pinned):
    add, remove = load_pins()
    add.discard(pkg); remove.discard(pkg)
    if pinned and pkg not in VIDEO_APPS: add.add(pkg)
    if not pinned and pkg in VIDEO_APPS: remove.add(pkg)
    save_pins(add, remove)

def cards_tsv():
    """Portal catalogue for the glasses (cached data, no Android needed)."""
    meta = load_meta()
    add, remove = load_pins()
    lines = ["# XREAL Cloud: pinned Android apps (title, subtitle, action, picture)"]
    pins = [p for p in meta if (p in add) or (p in VIDEO_APPS and p not in remove)]
    order = {p: i for i, p in enumerate(VIDEO_APPS)}
    for pkg in sorted(pins, key=lambda p: (order.get(p, 999), meta[p]["label"].lower())):
        e = meta[pkg]
        title = e["label"].replace("\t", " ")
        lines.append(f"{title}\tCloud\tapp:/usrdata/opt/bin/cloud-open.sh {pkg}\timg/cloud/{e['img']}")
    return "\n".join(lines) + "\n"

#!/usr/bin/env python3
"""Video + AirMouse endpoint for the XREAL live player, one port (27191).

  GET /live                    -> 200, raw H.264 (Annex B) until the viewer leaves
  GET /live/input/<cmd>        -> 204 after injecting (tap/X/Y, scroll/X/Y/D, back, key/..)
  raw TCP (no request within 0.5 s) -> raw H.264, for tcp://host:27191

One viewer at a time: a new one takes over. Every viewer gets a fresh encoder,
so its stream starts with SPS/PPS + IDR.
"""
import os, socket, subprocess, threading, time, shlex
from inject import injector
from session import session
import web

PORT = int(os.environ.get("VIDEO_PORT", "27191"))
FPS = os.environ.get("FPS", "60")
BITRATE = int(os.environ.get("BITRATE_KBPS", "12000")) * 1000
GOP = os.environ.get("GOP", str(int(FPS) * 2))
DRI = os.environ.get("DRI", "/dev/dri/renderD128")
# PASSWORD (or TOKEN): HTTP paths must start with /<PASSWORD>/, UDP datagrams with
# "<PASSWORD> " or "/<PASSWORD>/... ", raw TCP is refused
TOKEN = os.environ.get("PASSWORD") or os.environ.get("TOKEN", "")

def encoder_cmd():
    if os.environ.get("ENCODER_CMD"):
        return shlex.split(os.environ["ENCODER_CMD"])
    # codec options; /data/encoder.args (read at every new viewer) may override them with
    # "-p key=value" and add other wf-recorder arguments, e.g. "-p rc_mode=CQP -p qp=22"
    # CQP by default: low-power VBR on Jasper Lake undershot to <1 Mbit/s and smeared motion
    opts = {"rc_mode": os.environ.get("RC_MODE", "CQP"), "b": str(BITRATE),
            "maxrate": str(BITRATE * 3 // 2), "low_power": "1", "g": GOP, "bf": "0",
            "coder": "cavlc"}   # the glasses' decoder keeps up better than with CABAC
    if opts["rc_mode"] == "CQP":
        opts["qp"] = os.environ.get("QP", "22")
    extra = []
    try:
        with open("/data/encoder.args") as f:
            args = shlex.split(f.read())
    except OSError:
        args = []
    i = 0
    while i < len(args):
        if args[i] == "-p" and i + 1 < len(args) and "=" in args[i + 1]:
            k, v = args[i + 1].split("=", 1)
            opts[k] = v
            i += 2
        else:
            extra.append(args[i])
            i += 1
    if opts.get("rc_mode") == "CQP":
        for k in ("b", "maxrate"):
            opts.pop(k, None)
    # CFR ("-r") re-emits the last picture in bursts after every still moment; the glasses
    # then have to chew through duplicates. VFR sends only real (damaged) frames.
    rate = [] if ("--vfr" in extra or os.environ.get("VFR", "1") == "1") else ["-r", FPS]
    extra = [x for x in extra if x != "--vfr"]
    params = [x for k, v in opts.items() for x in ("-p", f"{k}={v}")]
    return ["wf-recorder", "-y", "-o", "HEADLESS-1", *rate, "-c", "h264_vaapi", "-d", DRI,
            *params, *extra, "-m", "h264", "-f", "/dev/fd/3"]

def log(*a):
    print("[stream]", time.strftime("%H:%M:%S"), *a, flush=True)

lock = threading.Lock()
current = {"proc": None, "sock": None}

def stop_current():
    p, s = current["proc"], current["sock"]
    current["proc"] = current["sock"] = None
    if p and p.poll() is None:
        p.terminate()
        try: p.wait(3)
        except subprocess.TimeoutExpired: p.kill()
    if s:
        try: s.shutdown(socket.SHUT_RDWR); s.close()
        except OSError: pass

def stream_to(conn, addr):
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 512 * 1024)
    try:
        session.viewer_start("glasses")
    except OSError as exc:
        log("video wake failed:", exc)
        conn.close()
        return
    try:
        _stream_to(conn, addr)
    finally:
        session.viewer_end("glasses")
        conn.close()

def _stream_to(conn, addr):
    with lock:
        stop_current()
        # wf-recorder prints status text to stdout: the video goes through fd 3 instead,
        # stdout/stderr to the log (one stray line corrupts the first IDR for the glasses)
        logf = open("/tmp/encoder.log", "ab")
        proc = subprocess.Popen(["sh", "-c", 'exec "$@" 3>&1 1>&2', "sh", *encoder_cmd()],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=logf, bufsize=0)
        current["proc"], current["sock"] = proc, conn
    log("viewer", addr, "encoder pid", proc.pid)
    sent, t0, last = 0, time.time(), time.time()
    try:
        while True:
            buf = proc.stdout.read(65536)
            if not buf:
                log("encoder ended rc", proc.poll()); break
            conn.sendall(buf)
            sent += len(buf)
            if time.time() - last >= 10:
                log(f"{addr[0]} {sent * 8 / (time.time() - t0) / 1e6:.1f} Mbit/s avg")
                last = time.time()
    except OSError as e:
        log("viewer gone", addr, e)
    finally:
        with lock:
            if current["sock"] is conn:
                stop_current()

AUDIO_KBPS = os.environ.get("AUDIO_KBPS", "160")

def pulse_env():
    """A plain PulseAudio client: with the server's PULSE_RUNTIME_PATH inherited, the
    capture hung on the daemon's autospawn lock and never produced a sample."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PULSE_")}
    env["PULSE_SERVER"] = "unix:/tmp/pulse/native"
    env["PULSE_CLIENTCONFIG"] = "/tmp/pulse/client.conf"
    try:
        with open("/tmp/pulse/client.conf", "w") as f:
            f.write("autospawn = no\n")
    except OSError:
        pass
    return env

def audio_to(conn, addr, path=""):
    """Android's sound (PulseAudio null sink monitor). Default: raw PCM s16le 48 kHz stereo
    (1.5 Mbit/s, no codec delay, steady even in silence: AAC sent ~500 B/s of silence, so the
    player's probe waited until something played). AUDIO_FORMAT=aac for slow links."""
    aac = os.environ.get("AUDIO_FORMAT", "pcm") == "aac" or path.endswith(".aac")
    ctype = b"audio/aac" if aac else b"audio/L16; rate=48000; channels=2"
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + ctype + b"\r\nCache-Control: no-store\r\n"
                 b"Connection: close\r\n\r\n")
    # AAC: a -94 dB noise floor keeps frames full-size in silence (pure digital silence
    # encoded to ~500 B/s and the player's start waited for data)
    codec = (["-filter_complex", "[0:a]aresample=48000[a];anoisesrc=c=white:a=0.00002:r=48000[n];"
              "[a][n]amix=inputs=2:duration=first:normalize=0[out]", "-map", "[out]",
              "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-f", "adts"] if aac else ["-f", "s16le"])
    try:
        session.viewer_start("audio")
    except OSError as exc:
        log("audio wake failed:", exc)
        conn.close()
        return
    proc = None
    try:
        proc = subprocess.Popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-fflags", "nobuffer",
                                 "-f", "pulse", "-fragment_size", "1920", "-i", "android.monitor",
                                 "-ac", "2", "-ar", "48000", *codec, "-flush_packets", "1", "pipe:1"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=open("/tmp/audio-encoder.log", "ab"),
                                bufsize=0, env=pulse_env())
        log("audio listener", addr, "pid", proc.pid)
        while True:
            buf = proc.stdout.read(3840)          # 20 ms of PCM
            if not buf:
                break
            conn.sendall(buf)
    except OSError:
        pass
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try: proc.wait(3)
            except subprocess.TimeoutExpired: proc.kill()
        try: conn.close()
        except OSError: pass
        session.viewer_end("audio")
        log("audio listener gone", addr)

def reply(conn, status, body=b"", ctype="text/plain"):
    conn.sendall(f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                 "Connection: close\r\n\r\n".encode() + body)
    conn.close()

def serve(conn, addr):
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn.settimeout(0.5)
    head = None
    try:
        head = conn.recv(4096)
        if not head:
            conn.close()
            return
        deadline = time.monotonic() + 2
        while b"\r\n" not in head:
            left = deadline - time.monotonic()
            if left <= 0 or len(head) >= 4096:
                conn.close()
                return
            conn.settimeout(left)
            part = conn.recv(4096 - len(head))
            if not part:
                conn.close()
                return
            head += part
    except socket.timeout:
        if head is not None:
            conn.close()
            return
        head = b""
    except OSError:
        conn.close(); return
    conn.settimeout(None)
    if not head:                                   # raw TCP viewer
        if TOKEN:
            conn.close(); return
        return stream_to(conn, addr)
    line = head.split(b"\r\n", 1)[0].decode(errors="ignore").split()
    if len(line) < 2 or line[0] not in ("GET", "HEAD"):
        return reply(conn, "400 Bad Request")
    path = line[1].split("?", 1)[0]
    if TOKEN:
        if not path.startswith(f"/{TOKEN}/"):
            return reply(conn, "403 Forbidden")
        path = path[len(TOKEN) + 1:]
    if "/input/" in path:
        parts = path.split("/input/", 1)[1].split("/")
        try:
            session.touch()
            ok = injector.handle(parts)
        except (ValueError, OSError) as e:
            log("input", parts, e); ok = False
        return reply(conn, "204 No Content" if ok else "400 Bad Request")
    if path.rstrip("/").endswith(("/audio", "/audio.aac")):
        if line[0] == "HEAD":
            return reply(conn, "200 OK", b"", "audio/L16")
        return audio_to(conn, addr, path)
    if True:   # any other path is the video (the launcher asks for /media/<session>)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/h264\r\nCache-Control: no-store\r\n"
                     b"Connection: close\r\n\r\n")
        if line[0] == "HEAD":
            conn.close(); return
        return stream_to(conn, addr)
    return reply(conn, "404 Not Found")

def udp_input():
    """Low-latency input: one datagram = "[prefix ]command", the command as in the HTTP
    path after /input/ (e.g. "tap/5000/5000", "key/KEYCODE_BUTTON_A/down"). The prefix is
    the player's stream path (e.g. "/<PASSWORD>/live") or the password itself; with a
    password set it must carry it. "ping" -> "pong" (capability probe), "wake" starts
    Android ahead of time. No reply otherwise (fire and forget)."""
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.bind(("0.0.0.0", PORT))
    log("udp input on", PORT)
    while True:
        data, addr = u.recvfrom(2048)
        text = data.decode(errors="ignore").strip()
        for line in text.splitlines():
            prefix, _, cmd = line.strip().rpartition(" ")
            if cmd == "ping":              # players probe for UDP input support
                u.sendto(b"pong xreal-cloud 1", addr)
                continue
            if TOKEN and not (prefix == TOKEN or prefix.startswith(f"/{TOKEN}/")):
                continue
            if cmd == "wake":              # glasses came online: start Android ahead of time
                threading.Thread(target=session.wake, daemon=True).start()
                u.sendto(("awake " + session.status()["state"]).encode(), addr)
                continue
            try:
                session.touch()
                injector.handle(cmd.strip("/").split("/"))
            except (ValueError, OSError) as e:
                log("udp input", cmd, e)

def main():
    threading.Thread(target=udp_input, daemon=True).start()
    threading.Thread(target=web.serve, daemon=True).start()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT)); srv.listen(16)
    log("listening on", PORT, "cmd:", " ".join(encoder_cmd()))
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=serve, args=(conn, addr), daemon=True).start()

if __name__ == "__main__":
    main()

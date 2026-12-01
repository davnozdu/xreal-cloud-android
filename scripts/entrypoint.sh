#!/bin/bash
# Boot order: SDK (first run) -> AVD -> sway headless -> emulator -> servers.
set -euo pipefail

W=${WIDTH:-1920}; H=${HEIGHT:-1080}; FPS=${FPS:-60}; DPI=${DPI:-240}
API=${API_LEVEL:-34}; RAM=${RAM_MB:-6144}; CPUS=${CPUS:-4}
IMG="system-images;android-${API};google_apis_playstore;x86_64"
SDK=$ANDROID_SDK_ROOT
CMDLINE_URL=${CMDLINE_URL:-https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip}
log(){ echo "[cloud] $(date +%T) $*"; }

mkdir -p "$SDK" "$ANDROID_AVD_HOME" "$ANDROID_EMULATOR_HOME" "$HOME"

# ---- 1. SDK, emulator, Google Play image (first start only) ----
if [ ! -x "$SDK/cmdline-tools/latest/bin/sdkmanager" ]; then
  log "downloading Android command-line tools"
  for i in 1 2 3 4 5; do
    curl -fsSL --speed-limit 20000 --speed-time 30 -C - "$CMDLINE_URL" -o /tmp/clt.zip && break
    log "download stalled, retry $i"; sleep 3
  done
  rm -rf "$SDK/cmdline-tools"; mkdir -p "$SDK/cmdline-tools"
  unzip -q /tmp/clt.zip -d "$SDK/cmdline-tools"; mv "$SDK/cmdline-tools/cmdline-tools" "$SDK/cmdline-tools/latest"
  rm /tmp/clt.zip
fi
SDKM="$SDK/cmdline-tools/latest/bin/sdkmanager"
if [ ! -d "$SDK/system-images/android-${API}/google_apis_playstore/x86_64" ] || [ ! -x "$SDK/emulator/emulator" ]; then
  log "accepting SDK licences and installing emulator + $IMG (several GB, first start only)"
  yes | "$SDKM" --licenses >/dev/null || true
  for i in 1 2 3; do "$SDKM" --install "platform-tools" "emulator" "$IMG" && break; log "sdkmanager failed, retry $i"; done
fi
export PATH="$SDK/platform-tools:$SDK/emulator:$PATH"

# ---- 2. AVD ----
AVD=cloud
CFG="$ANDROID_AVD_HOME/$AVD.avd/config.ini"
if [ ! -f "$CFG" ]; then
  log "creating AVD $AVD"
  echo no | "$SDK/cmdline-tools/latest/bin/avdmanager" create avd -n "$AVD" -k "$IMG" -d pixel_tablet
fi
# a container that was killed leaves emulator locks behind ("multiple emulators")
find "$ANDROID_AVD_HOME/$AVD.avd" -maxdepth 2 -name '*.lock' -exec rm -rf {} + 2>/dev/null || true
setcfg(){ grep -q "^$1=" "$CFG" && sed -i "s|^$1=.*|$1=$2|" "$CFG" || echo "$1=$2" >> "$CFG"; }
setcfg hw.lcd.width "$W"; setcfg hw.lcd.height "$H"; setcfg hw.lcd.density "$DPI"
setcfg hw.initialOrientation landscape; setcfg hw.ramSize "$RAM"; setcfg hw.cpu.ncore "$CPUS"
setcfg hw.gpu.enabled yes; setcfg hw.gpu.mode host; setcfg hw.keyboard yes
setcfg showDeviceFrame no; setcfg skin.dynamic yes; setcfg skin.name "${W}x${H}"; setcfg skin.path "_no_skin"
setcfg disk.dataPartition.size "${DATA_SIZE:-16G}"; setcfg hw.audioOutput yes; setcfg hw.audioInput no
setcfg hw.camera.back none; setcfg hw.camera.front none; setcfg fastboot.forceColdBoot no

# ---- 3. headless sway on the iGPU ----
export XDG_RUNTIME_DIR=/tmp/xdg; mkdir -p -m 700 $XDG_RUNTIME_DIR
export WLR_BACKENDS=headless WLR_HEADLESS_OUTPUTS=1 WLR_LIBINPUT_NO_DEVICES=1
export WLR_RENDERER=${WLR_RENDERER:-gles2} WLR_RENDER_DRM_DEVICE=${DRI:-/dev/dri/renderD128}
sed -e "s/@W@/$W/; s/@H@/$H/; s/@FPS@/$FPS/" /opt/cloud/sway.conf > /tmp/sway.conf
log "starting sway ${W}x${H}@${FPS} on $WLR_RENDER_DRM_DEVICE"
sway -c /tmp/sway.conf > /tmp/sway.log 2>&1 &
for i in $(seq 50); do ls $XDG_RUNTIME_DIR/wayland-* >/dev/null 2>&1 && break; sleep 0.2; done
export WAYLAND_DISPLAY=$(basename $(ls $XDG_RUNTIME_DIR/wayland-? | head -1))
export SWAYSOCK=$(ls $XDG_RUNTIME_DIR/sway-ipc.* | head -1)

# ---- audio: PulseAudio with a null sink; the emulator plays into it, /audio streams its monitor ----
export PULSE_RUNTIME_PATH=/tmp/pulse PULSE_SERVER=unix:/tmp/pulse/native
mkdir -p /tmp/pulse
pulseaudio --daemonize=yes --exit-idle-time=-1 --disallow-exit --system=false --use-pid-file=no \
  -n --load="module-native-protocol-unix socket=/tmp/pulse/native auth-anonymous=1" \
  --load="module-null-sink sink_name=android rate=48000 channels=2 sink_properties=device.description=android" \
  --load="module-always-sink" > /tmp/pulse.log 2>&1 || log "pulseaudio failed (no audio)"
pactl set-default-sink android > /dev/null 2>&1 || true

# adb key lives in $HOME/.android (persisted) and must exist before the emulator boots
adb start-server >/dev/null 2>&1 || true
cp -f "$HOME/.android/adbkey" "$HOME/.android/adbkey.pub" "$ANDROID_EMULATOR_HOME/" 2>/dev/null || true

# ---- 4. emulator (inside sway, so it gets Xwayland's DISPLAY) ----
# -feature -Vulkan: with guest Vulkan, Chrome/WebView video stayed black (frames lost on the
# Vulkan path to the host GPU); GLES draws it. Host video decoders stay on.
EMU_ARGS="-avd $AVD -gpu ${EMU_GPU:-host} ${EMU_FEATURES:--feature -Vulkan} -fixed-scale -no-boot-anim -no-metrics \
 -netdelay none -netspeed full -camera-back none -camera-front none -ports 5554,5555 ${EMU_EXTRA:-}"
echo "#!/bin/bash
# vblank_mode=0: no GLX vsync wait in the emulator window (it otherwise repaints at ~30 Hz)
export QEMU_AUDIO_DRV=pa PULSE_SERVER=unix:/tmp/pulse/native
export vblank_mode=${EMU_VBLANK:-0} QT_QPA_PLATFORM=xcb ANDROID_SDK_ROOT=$SDK ANDROID_AVD_HOME=$ANDROID_AVD_HOME ANDROID_EMULATOR_HOME=$ANDROID_EMULATOR_HOME
exec $SDK/emulator/emulator $EMU_ARGS > /tmp/emulator.log 2>&1" > /tmp/run-emu.sh
chmod +x /tmp/run-emu.sh
log "emulator command ready (started on demand by the session manager): $EMU_ARGS"

# ---- 5. adb for the LAN (scrcpy / Google sign-in) and the servers ----
# adb on the LAN gives full control of Android without a password: off unless ADB_LAN=1
[ "${ADB_LAN:-0}" = 1 ] && socat TCP-LISTEN:27155,fork,reuseaddr TCP:127.0.0.1:5555 &
[ "${ANNOUNCE:-1}" = 1 ] && python3 /opt/cloud/server/announce.py &
# keep the emulator window fullscreen and its toolbar parked (whenever it runs)
(
  while true; do
    # the display window must stay visible (a hidden window gives no frames to capture)
    swaymsg '[title="^Android Emulator"] move container to workspace 1, floating disable' >/dev/null 2>&1
    swaymsg '[title="^Android Emulator"] fullscreen enable' >/dev/null 2>&1
    # the emulator's own side toolbar (power/volume/rotate/back/home): hidden; Android's
    # navigation bar at the bottom does the job and hides itself in fullscreen video
    # any other floating window (toolbar, its pop-ups, Extended Controls), whatever its title
    swaymsg '[floating title="^(?!Android Emulator)"] move scratchpad' >/dev/null 2>&1
    sleep 3
  done
) &
log "video on :27191, control on :27180, adb on :27155"
cd /opt/cloud/server
exec python3 stream.py

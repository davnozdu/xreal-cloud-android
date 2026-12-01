# XREAL Cloud Android: Android emulator (Google Play) rendered on the host iGPU,
# captured from a headless sway output and encoded with VAAPI (Quick Sync),
# served as raw H.264 over TCP to the XREAL One Pro live player.
#
# The Android SDK, emulator and Google Play system image are NOT part of this
# image: they are downloaded on first start into /data (Android SDK licence).
# ---- helper dex (icons drawn by Android itself), built with the SDK at image build time ----
FROM eclipse-temurin:21-jdk AS dex
ARG CMDLINE_URL=https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip
RUN apt-get update && apt-get install -y --no-install-recommends unzip curl && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /sdk/cmdline-tools && curl -fsSL "$CMDLINE_URL" -o /tmp/c.zip \
 && unzip -q /tmp/c.zip -d /sdk/cmdline-tools && mv /sdk/cmdline-tools/cmdline-tools /sdk/cmdline-tools/latest \
 && yes | /sdk/cmdline-tools/latest/bin/sdkmanager --sdk_root=/sdk --licenses >/dev/null \
 && /sdk/cmdline-tools/latest/bin/sdkmanager --sdk_root=/sdk "platforms;android-34" "build-tools;35.0.0" >/dev/null
COPY helper/ /src/
RUN mkdir -p /out/classes && cd /src \
 && javac -source 8 -target 8 -nowarn -bootclasspath /sdk/platforms/android-34/android.jar -d /out/classes IconDump.java \
 && java -cp /sdk/build-tools/35.0.0/lib/d8.jar com.android.tools.r8.D8 --min-api 26 \
      --lib /sdk/platforms/android-34/android.jar --output /out/icondump.jar /out/classes/IconDump.class

FROM debian:trixie-slim
LABEL org.opencontainers.image.source=https://github.com/davnozdu/xreal-cloud-android \
      org.opencontainers.image.description="Android (Google Play) in Docker streamed to XREAL One Pro glasses" \
      org.opencontainers.image.licenses=MIT

ENV DEBIAN_FRONTEND=noninteractive
RUN sed -i 's/^Components: main$/Components: main contrib non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources \
 && apt-get update && apt-get install -y --no-install-recommends \
      sway xwayland wf-recorder ffmpeg \
      libgl1-mesa-dri libegl1 libgles2 libgl1 mesa-vulkan-drivers mesa-utils \
      mesa-va-drivers intel-media-va-driver-non-free vainfo libva-drm2 \
      openjdk-21-jre-headless unzip curl ca-certificates python3 python3-zeroconf socat procps iproute2 \
      pulseaudio pulseaudio-utils \
      libpulse0 libnss3 libxcomposite1 libxcursor1 libxi6 libxtst6 libxkbfile1 libxdamage1 \
      libxrandr2 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
      libxcb-render-util0 libxcb-xinerama0 libxcb-xkb1 libxcb-randr0 libxcb-shape0 \
      libxcb-cursor0 libdbus-1-3 libfontconfig1 libbsd0 libx11-xcb1 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

ENV LIBVA_DRIVER_NAME=iHD \
    ANDROID_SDK_ROOT=/data/sdk \
    ANDROID_HOME=/data/sdk \
    ANDROID_AVD_HOME=/data/avd \
    ANDROID_EMULATOR_HOME=/data/emu-home \
    HOME=/data/home \
    ADB_VENDOR_KEYS=/data/home/.android/adbkey \
    PATH=/data/sdk/platform-tools:/data/sdk/emulator:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

ARG SCRCPY_VERSION=5.0.1
ARG SCRCPY_SHA256=764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536
RUN mkdir -p /opt/cloud && curl -fsSL -o /opt/cloud/scrcpy-server.jar \
      https://github.com/Genymobile/scrcpy/releases/download/v${SCRCPY_VERSION}/scrcpy-server-v${SCRCPY_VERSION} \
 && echo "${SCRCPY_SHA256}  /opt/cloud/scrcpy-server.jar" | sha256sum -c -

COPY --from=dex /out/icondump.jar /opt/cloud/icondump.jar
COPY scripts/ /opt/cloud/
COPY server/ /opt/cloud/server/
RUN chmod +x /opt/cloud/*.sh

VOLUME /data
# 27191 video (raw H.264), 27180 control HTTP, 27155 adb (for scrcpy / sign-in)
EXPOSE 27191/tcp 27191/udp 27180 27155
ENTRYPOINT ["/opt/cloud/entrypoint.sh"]

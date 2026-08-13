FROM python:3.10.20-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    QT_X11_NO_MITSHM=1

# ffmpeg provides ffmpeg/ffprobe and the h264_nvenc encoder frontend. NVIDIA's
# container runtime injects the host driver and libnvidia-encode at run time.
# The remaining libraries cover OpenCV, Qt6/XCB, X11 GUI forwarding, and the
# optional live-camera USB path. Offline Bag playback does not need USB access.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        libdbus-1-3 \
        libegl1 \
        libfontconfig1 \
        libfreetype6 \
        libgl1 \
        libglib2.0-0 \
        libice6 \
        libsm6 \
        libusb-1.0-0 \
        libx11-6 \
        libx11-xcb1 \
        libxcb-cursor0 \
        libxcb-icccm4 \
        libxcb-image0 \
        libxcb-keysyms1 \
        libxcb-randr0 \
        libxcb-render-util0 \
        libxcb-render0 \
        libxcb-shape0 \
        libxcb-shm0 \
        libxcb-sync1 \
        libxcb-util1 \
        libxcb-xfixes0 \
        libxcb-xinerama0 \
        libxcb-xkb1 \
        libxcb1 \
        libxext6 \
        libxi6 \
        libxkbcommon-x11-0 \
        libxkbcommon0 \
        libxrender1 \
        tini \
        xauth \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-docker.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --upgrade --retries 10 --timeout 120 "pip==26.1.1" \
    && python -m pip install --retries 10 --timeout 120 \
        --requirement requirements-docker.txt

COPY . .

# Orbbec SDK writes a relative Log/ directory by default. Keep this location
# writable when the container runs with the host UID/GID instead of root.
RUN mkdir -p /app/Log \
    && chmod 1777 /app/Log

# The vendored Orbbec extension is specifically CPython 3.10, Linux x86_64.
RUN test "$(uname -m)" = "x86_64" \
    && test -f tools/orbbec_loader/third_party/pyorbbecsdk/pyorbbecsdk.cpython-310-x86_64-linux-gnu.so \
    && python tools/check_docker_environment.py

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "program", "gui"]

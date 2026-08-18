FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LIBVA_DRIVER_NAME=iHD

# ffmpeg with vaapi, Intel iHD VAAPI driver for Arc (via non-free package in Ubuntu multiverse), Python
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates tzdata software-properties-common \
        python3 python3-pip \
        ffmpeg \
        intel-media-va-driver-non-free \
        libva-drm2 libva2 vainfo \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps
COPY requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

# App code
COPY app /app/app
COPY templates /app/templates

# Non-root user 1000:1000 matches your Plex/Sonarr/Radarr containers.
# Ubuntu 24.04 ships with a default `ubuntu` user at uid 1000 and no `render` group; fix both.
RUN userdel -r ubuntu 2>/dev/null || true \
    && groupadd -g 992 render 2>/dev/null || true \
    && useradd -m -u 1000 -o -s /bin/bash media \
    && usermod -aG video,render media \
    && mkdir -p /data && chown -R 1000:1000 /data /app

USER 1000:1000

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

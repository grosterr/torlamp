# Torlamp transcoder: a TorrServer-compatible proxy that downsizes 4K / HDR
# video to 1080p SDR H.264 on an NVIDIA GPU (NVDEC + scale_cuda + tonemap +
# NVENC) for weak players. Everything else is passed through untouched.
# jellyfin-ffmpeg is used because it ships tonemap_cuda and Dolby Vision
# handling that stock Debian ffmpeg lacks.
FROM python:3.12-slim-bookworm

ARG JELLYFIN_FFMPEG=jellyfin-ffmpeg7
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl gnupg; \
    curl -fsSL https://repo.jellyfin.org/jellyfin_team.gpg.key \
      | gpg --dearmor -o /usr/share/keyrings/jellyfin.gpg; \
    echo "deb [signed-by=/usr/share/keyrings/jellyfin.gpg arch=$(dpkg --print-architecture)] https://repo.jellyfin.org/debian bookworm main" \
      > /etc/apt/sources.list.d/jellyfin.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends ${JELLYFIN_FFMPEG}; \
    apt-get purge -y gnupg; apt-get autoremove -y; \
    rm -rf /var/lib/apt/lists/*

ENV PATH="/usr/lib/jellyfin-ffmpeg:${PATH}" \
    PYTHONUNBUFFERED=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY transcode_plan.py torlamp_transcoder.py /app/

WORKDIR /app
EXPOSE 8091
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8091/transcoder/health || exit 1
CMD ["python", "/app/torlamp_transcoder.py"]

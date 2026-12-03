FROM python:3.12-slim

LABEL org.opencontainers.image.title="PlexAmp RePlay" \
      org.opencontainers.image.description="A story-style year-in-music recap built from your Plex listening history" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    REPLAY_DATA_DIR=/data \
    REPLAY_HOST=0.0.0.0 \
    REPLAY_PORT=8765

WORKDIR /app
# Standard library only: nothing to install.
COPY replay /app/replay
COPY web /app/web

VOLUME ["/data"]
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/api/status', timeout=4).status==200 else 1)"

CMD ["python", "-m", "replay", "serve"]

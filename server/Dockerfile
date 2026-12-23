# Pinned to a digest; Dependabot (.github/dependabot.yml) proposes updates.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 rect \
    && mkdir /data && chown rect /data

COPY rect ./rect
COPY static ./static

USER rect
VOLUME /data
EXPOSE 8899 8021
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8021/health', timeout=4)"]
CMD ["python", "-m", "rect"]

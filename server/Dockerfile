FROM python:3.12-slim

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
CMD ["python", "-m", "rect"]

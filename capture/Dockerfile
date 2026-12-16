FROM python:3.12-slim

RUN pip install --no-cache-dir rctclient==0.0.3

ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY capture.py .

EXPOSE 8899
CMD ["python", "capture.py"]

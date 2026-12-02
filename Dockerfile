FROM python:3.12-alpine

# Only the SANE backend this scanner needs + libjpeg-turbo tools for instant thumbnails.
RUN apk add --no-cache sane-utils sane-backend-xerox_mfp libjpeg-turbo-utils

WORKDIR /app
COPY server.py .
COPY static ./static

ENV DATA_DIR=/data PORT=8090 PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8090
HEALTHCHECK --interval=60s --timeout=3s CMD wget -qO- http://127.0.0.1:8090/api/pages >/dev/null || exit 1
CMD ["python", "server.py"]

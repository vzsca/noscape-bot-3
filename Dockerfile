FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NOSCAPE_DATA_DIR=/data \
    NOSCAPE_LOG_FILE=""

WORKDIR /app

RUN groupadd --system --gid 10001 noscape \
    && useradd --system --uid 10001 --gid noscape --home-dir /nonexistent --shell /usr/sbin/nologin noscape \
    && mkdir -p /data \
    && chown -R noscape:noscape /data

COPY requirements-runtime.txt ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements-runtime.txt
COPY . .

USER 10001:10001
VOLUME ["/data"]
CMD ["python", "main.py"]

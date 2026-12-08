# I-Mage: HDR photo hosting. `admin` runs the web admin (port 8090, LAN only); the other commands are
# run-and-exit jobs: scan / inspect / render / build / publish / serve / setup-bucket / share / user.
FROM python:3.12-slim AS build
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --target=/install -r requirements.txt

FROM python:3.12-slim
LABEL org.opencontainers.image.title="I-Mage" \
      org.opencontainers.image.description="Self-hosted HDR photo hosting: gain-map renditions, static site on S3, encrypted shares, web admin" \
      org.opencontainers.image.source="https://git.jermanoid.com/jermanoid/I-Mage"
WORKDIR /app
COPY --from=build /install /usr/local/lib/python3.12/site-packages
COPY app/ .

# Runs unprivileged. /library and /config can be mounted read-only; /data holds renditions (local disk, not NFS).
RUN groupadd -g 1000 image && useradd -u 1000 -g 1000 -M -s /usr/sbin/nologin image \
    && mkdir -p /data && chmod 1777 /data
ENV LIBRARY_DIR=/library \
    DATA_DIR=/data \
    CONFIG_DIR=/config \
    SERVE_BIND=0.0.0.0 \
    HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
VOLUME ["/data"]
EXPOSE 8090
ENTRYPOINT ["python", "-m", "i_mage"]
CMD ["scan"]

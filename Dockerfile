FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN python -m pip install .

# KANARY runs as the user kanary (UID and GID 1000), not as root: a state directory
# mounted from the host must be writable by it (chown 1000:1000 state).
RUN groupadd --system --gid 1000 kanary \
    && useradd --system --uid 1000 --gid kanary --create-home --home-dir /home/kanary \
        --shell /usr/sbin/nologin kanary \
    && mkdir -p /etc/kanary/plugins /var/lib/kanary \
    && chown kanary:kanary /var/lib/kanary

USER kanary

EXPOSE 8000

CMD ["kanary", "/etc/kanary/plugins", "--state-db", "/var/lib/kanary/kanary.db", "--api-port", "8000"]

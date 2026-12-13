# Schwab bots -- one-shot container image.
#
#   build:  podman build -t schwab-bots .        (or: docker build -t schwab-bots .)
#   tests:  podman build --target test .
#   run:    see deploy/README.md
#
# The image holds CODE ONLY. Credentials, the Schwab token, your bots/*/config.py
# files and the logs all live on the host and are mounted in at run time, so
# nothing personal is ever baked into a layer and the image can be rebuilt or
# rolled back without touching any of it. (.dockerignore keeps the real
# config.py files out of the build; only the config.py.example templates ship.)

FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# System time-zone database, so TZ (log timestamps) works. The bots' own date
# logic uses zoneinfo + LOCAL_TIMEZONE and gets its data from pip's tzdata.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app


# --- test stage: `podman build --target test .` ------------------------------
FROM base AS test
COPY requirements.txt ./
RUN pip install -r requirements.txt
COPY . .
RUN python -m pytest -q


# --- runtime stage (the default: it is the last stage) -----------------------
FROM base AS runtime

COPY requirements-runtime.txt ./
RUN pip install -r requirements-runtime.txt

# An explicit list on purpose: no tests, no debug scripts, no host tools.
# Only config/master.py ships from config/.
COPY config/__init__.py config/master.py ./config/
COPY support/ ./support/
COPY bots/ ./bots/
COPY container/ ./container/
RUN chmod +x container/docker-entrypoint.sh

RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin bot \
 && mkdir -p /data/tokens /data/logs \
 && chown -R bot:bot /data \
 && chmod -R a+rX /app

# SCHWAB_NO_LOGIN: the container only ever loads an existing token; a missing or
# expired one fails immediately instead of trying to start a browser login.
# HOME is set because the run-time user may be a host UID with no passwd entry.
ENV TZ=America/New_York \
    HOME=/tmp \
    SCHWAB_TOKEN_PATH=/data/tokens/schwab_token.json \
    SCHWAB_LOG_DIR=/data/logs \
    SCHWAB_NO_LOGIN=1 \
    SCHWAB_ENV_FILE=/data/schwab.env

USER bot

# docker-entrypoint.sh optionally sources a mounted env file (default
# /data/schwab.env) before running the bot -- for tools with no --env-file
# equivalent, such as the UGOS Docker app's GUI. A real env var always wins
# over the file; if nothing is mounted there, this is a silent no-op.
ENTRYPOINT ["/app/container/docker-entrypoint.sh"]

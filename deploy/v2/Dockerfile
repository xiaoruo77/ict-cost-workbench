# Build from the directory created by build_context.py.
ARG PYTHON_BASE=python:3.13.18-slim-bookworm@sha256:c3f3ace1c09d3d90cb79b17c6a1037282e82df75a8870929b2cbc667ddb7898e
FROM ${PYTHON_BASE}

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-cjk fonts-wqy-zenhei tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY deploy/v2/requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --only-binary=:all: -r /tmp/requirements.lock \
    && python -m pip check

COPY server/ /app/server/
COPY scripts/ /app/scripts/
COPY plugin-builtin/ /app/plugin-builtin/
COPY plugin-examples/ /app/plugin-examples/
COPY DATA_NOTICE.md THIRD_PARTY_NOTICES.md CONTEXT_MANIFEST.json /app/
COPY deploy/v2/container_start.py deploy/v2/logging.json /app/

RUN groupadd --gid 10001 costapp \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /var/lib/ict-cost-v2 costapp \
    && install -d -m 0700 -o costapp -g costapp /var/lib/ict-cost-v2 /run/cost-v2

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/scripts:/app/server \
    COST_V2_DATA_ROOT=/var/lib/ict-cost-v2 COST_V2_PLUGIN_ROOT=/var/lib/ict-cost-v2/plugins \
    MPLCONFIGDIR=/tmp/matplotlib
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "/app/container_start.py"]

FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 deskagent \
    && useradd --uid 1000 --gid 1000 --no-create-home deskagent

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN python -m pip install --no-cache-dir . && rm -rf /build/*

WORKDIR /workspace
USER 1000:1000
ENTRYPOINT ["deskagent"]
CMD ["--help"]

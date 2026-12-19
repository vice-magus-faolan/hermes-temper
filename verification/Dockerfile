# SPDX-License-Identifier: GPL-3.0-or-later
# Official Hermes and its committed lock; build and admission caches are baked online.
FROM python:3.14-slim
# Supplied by scripts/verify-docker.sh from its tested-release table; no default.
ARG HERMES_VERSION
ARG HERMES_COMMIT
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates build-essential ripgrep && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/hermes
ENV HERMES_RUNTIME_DIR=/opt/hermes/tools
# Record the packaged base fact without installing the project.
# The doc-extract extra is already satisfied by the core package closure.
# Prime the native PM runtime seed separately for fresh Hermes homes.
RUN test -n "$HERMES_VERSION" && test "${#HERMES_COMMIT}" = 40 \
    && git clone --depth 1 --branch "v$HERMES_VERSION" https://github.com/NousResearch/hermes-agent.git . \
    && test "$(git rev-parse HEAD)" = "$HERMES_COMMIT" \
    && python -m pm.build_env --source . --out /opt/runtime --cache /opt/build-cache \
       --no-install-project --extra doc-extract --record-selection \
    && ln -s /opt/runtime /opt/hermes/.venv \
    && python -m pm.build_env --source ./pm --manager-runtime \
       --python "$(readlink -f /opt/runtime/bin/python)" --out /opt/pm-cache-prime --cache /opt/hermes/uv-cache \
    && rm -rf /opt/build-cache /opt/pm-cache-prime \
    && chown -R 65532:65532 /opt/hermes
COPY temper /candidate/temper
COPY tests /candidate/tests
COPY scripts/native_verify.py scripts/stage_unit_candidate.py /candidate/scripts/
ENV PATH="/opt/runtime/bin:$PATH" PYTHONPATH=/candidate:/opt/hermes PYTHONDONTWRITEBYTECODE=1 \
    HOME=/scratch/home HERMES_HOME=/scratch/home/hermes TMPDIR=/scratch/home/tmp XDG_CACHE_HOME=/scratch/home/cache
USER 65532:65532
WORKDIR /candidate
# The expected target arrives at run time (TEMPER_EXPECTED_HERMES_*), not from these build args.
CMD ["bash", "-euc", "install -d -m 700 \"$HOME\" \"$HERMES_HOME\" \"$TMPDIR\" \"$XDG_CACHE_HOME\"; python -m hermes_cli.main --version; python scripts/native_verify.py --check-target; python -m unittest discover -s tests -v; python scripts/native_verify.py"]

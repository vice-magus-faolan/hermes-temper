# SPDX-License-Identifier: GPL-3.0-or-later
# Official Hermes and its committed lock; build and admission caches are baked online.
FROM python:3.14-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates build-essential ripgrep && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/hermes
ENV HERMES_RUNTIME_DIR=/opt/hermes/tools
RUN git clone --depth 1 --branch v0.23.6 https://github.com/NousResearch/hermes-agent.git . \
    && test "$(git rev-parse HEAD)" = a6d60eda2aa6d0bf59189a79647ca8e35600a141 \
    && python -m pm.build_env --source . --export-requirements /opt/requirements.txt --cache /opt/hermes/uv-cache \
    && python -m pm.build_env --source . --requirements /opt/requirements.txt --lock /opt/hermes/uv.lock \
       --out /opt/runtime --cache /opt/hermes/uv-cache \
    && ln -s /opt/runtime /opt/hermes/.venv \
    && python -m pm.build_env --requirement setuptools==84.1.0 --requirement wheel==0.48.0 \
       --out /opt/build-backend --cache /opt/hermes/uv-cache \
    && chown -R 65532:65532 /opt/hermes
COPY temper /candidate/temper
COPY tests /candidate/tests
COPY scripts/native_verify.py /candidate/scripts/native_verify.py
ENV PATH="/opt/runtime/bin:$PATH" PYTHONPATH=/candidate:/opt/hermes PYTHONDONTWRITEBYTECODE=1 \
    HOME=/scratch/home HERMES_HOME=/scratch/home/hermes TMPDIR=/scratch/home/tmp XDG_CACHE_HOME=/scratch/home/cache
USER 65532:65532
WORKDIR /candidate
CMD ["bash", "-euc", "install -d -m 700 \"$HOME\" \"$HERMES_HOME\" \"$TMPDIR\" \"$XDG_CACHE_HOME\"; python -m hermes_cli.main --version; python -m unittest discover -s tests -v; python scripts/native_verify.py"]

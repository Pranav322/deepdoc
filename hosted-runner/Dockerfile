# Build context must be the repo root (see .dockerignore), so the image can see
# both deepdoc/ (installed as the deepdoc package) and hosted-runner/.
# Built for linux/arm64: Fargate Graviton is ~20% cheaper than x86 and the
# build host is Apple Silicon. Run via `hosted-runner/aws/deploy-image.sh`.
FROM python:3.12-slim

# git: clone target repos. Node.js >=18 + npm: `deepdoc deploy` shells out to
# `npx next build`. build-essential: safety net for any tree-sitter binding
# without a prebuilt wheel for the build platform.
RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl build-essential ca-certificates \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app

# Slow or flaky PyPI mirrors time out mid-wheel; give pip room before it gives up.
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
RUN pip install --no-cache-dir /app \
    && pip install --no-cache-dir -r /app/hosted-runner/requirements.txt \
    && pip install --no-cache-dir boto3

# Pre-install the generated site's npm dependencies. Every build runs `deepdoc
# deploy`, which otherwise downloads and installs ~400 MB of packages first. The
# runner copies this into the site and `deepdoc deploy` skips its own install
# (pipeline.seed_node_modules). It only applies while the site's package.json is
# byte-identical to the template's, which is the case unless that file changes
# without this layer being rebuilt.
RUN mkdir -p /opt/deepdoc-node \
    && cp "$(python -c 'import os, deepdoc; print(os.path.join(os.path.dirname(deepdoc.__file__), "site", "builder", "next_template", "package.json"))')" /opt/deepdoc-node/package.json \
    && cd /opt/deepdoc-node \
    && npm install --no-audit --no-fund --fetch-retries=5 --fetch-retry-maxtimeout=120000 --loglevel=error

WORKDIR /app/hosted-runner
CMD ["python", "job.py"]

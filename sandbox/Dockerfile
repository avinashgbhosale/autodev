FROM mcr.microsoft.com/playwright/python:v1.49.1-jammy

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates build-essential jq ripgrep unzip \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir playwright==1.49.1 pytest requests

COPY browser_server.py browserctl.py /opt/agent/
COPY git-askpass /usr/local/bin/git-askpass

RUN git config --system init.defaultBranch main \
    && git config --system --add safe.directory '*'

WORKDIR /workspace
CMD ["sleep", "infinity"]

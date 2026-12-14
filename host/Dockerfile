# Factory host: one container per GitHub owner, one Claude Remote Control per repo, approvals off, behind a firewall.
# Root only sets the firewall at start; claude runs as `node` with no capabilities and no sudo.
# Build args: TOOLS is a space-separated list of extra toolchains the repos' tests need:
#   java (Firebase emulators), php (PHP + composer), playwright (browsers + system libs), terraform (plan/validate only).
FROM node:22-bookworm-slim
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ARG TOOLS=""
# Pin these for a reproducible image: CLAUDE_CODE_VERSION=2.x.y, PLAYWRIGHT_VERSION=1.x.y.
ARG CLAUDE_CODE_VERSION=latest
ARG PLAYWRIGHT_VERSION=latest

RUN apt-get update && apt-get install -y --no-install-recommends \
      git python3 python3-venv jq curl ca-certificates gnupg iptables ipset dnsutils dnsmasq-base less procps util-linux unzip \
  && install -d -m 0755 /etc/apt/keyrings \
  && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli.gpg \
  && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli.gpg] https://cli.github.com/packages stable main" \
       > /etc/apt/sources.list.d/github-cli.list \
  && apt-get update && apt-get install -y --no-install-recommends gh \
  && rm -rf /var/lib/apt/lists/*

RUN if [[ " $TOOLS " == *" java "* ]]; then \
      apt-get update && apt-get install -y --no-install-recommends openjdk-17-jre-headless && rm -rf /var/lib/apt/lists/*; fi
RUN if [[ " $TOOLS " == *" php "* ]]; then \
      apt-get update && apt-get install -y --no-install-recommends php-cli php-mbstring php-xml php-curl php-mysql php-zip composer \
      && rm -rf /var/lib/apt/lists/*; fi
RUN if [[ " $TOOLS " == *" terraform "* ]]; then \
      curl -fsSL https://apt.releases.hashicorp.com/gpg | gpg --dearmor -o /etc/apt/keyrings/hashicorp.gpg \
      && echo "deb [signed-by=/etc/apt/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com bookworm main" \
           > /etc/apt/sources.list.d/hashicorp.list \
      && apt-get update && apt-get install -y --no-install-recommends terraform && rm -rf /var/lib/apt/lists/*; fi
# Browsers go to a shared path so `node` finds them; the firewall would block a download at run time.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN if [[ " $TOOLS " == *" playwright "* ]]; then \
      npx -y playwright@${PLAYWRIGHT_VERSION} install --with-deps chromium && chmod -R a+rX /opt/playwright; fi

# In the image (not the home volume), so a rebuild updates it; the auto-updater is off at run time.
RUN npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} && claude --version

COPY init-firewall.sh entrypoint.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/init-firewall.sh /usr/local/bin/entrypoint.sh && mkdir -p /etc/dnsmasq.d

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

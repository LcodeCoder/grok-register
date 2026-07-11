# Grok Register — desktop GUI + Chromium automation, exposed via noVNC
FROM python:3.13-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DISPLAY=:99 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# System deps: Chromium, Tk GUI, Xvfb/VNC/noVNC, window manager, fonts
RUN apt-get update && apt-get install -y --no-install-recommends \
        chromium \
        chromium-driver \
        fonts-liberation \
        fonts-noto-cjk \
        fonts-dejavu-core \
        libnss3 \
        libatk-bridge2.0-0 \
        libgtk-3-0 \
        libx11-xcb1 \
        libxcomposite1 \
        libxdamage1 \
        libxrandr2 \
        libgbm1 \
        libasound2 \
        libpangocairo-1.0-0 \
        libxshmfence1 \
        python3-tk \
        tk \
        xvfb \
        x11vnc \
        xauth \
        openbox \
        novnc \
        websockify \
        procps \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/chromium /usr/bin/google-chrome \
    && ln -sf /usr/bin/chromium /usr/bin/google-chrome-stable \
    && ln -sf /usr/share/novnc/vnc.html /usr/share/novnc/index.html

WORKDIR /app

# Python deps (pinned loosely to match project)
COPY requirements-docker.txt /app/requirements-docker.txt
RUN pip install --no-cache-dir -r /app/requirements-docker.txt

# Application source
COPY grok_register_ttk.py register_cli.py tab_pool.py cpa_export.py \
     cf_mail_debug.py optimization_checks.py pyproject.toml /app/
COPY cpa_xai /app/cpa_xai
COPY turnstilePatch /app/turnstilePatch
COPY scripts /app/scripts
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && mkdir -p /app/data /app/cpa_auths /app/screenshots /app/cookies

# noVNC (6080) — mapped to host 10007 by compose
EXPOSE 6080 5900

VOLUME ["/app/data", "/app/cpa_auths", "/app/screenshots"]

ENTRYPOINT ["/entrypoint.sh"]

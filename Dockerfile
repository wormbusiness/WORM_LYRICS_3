# ── Base ────────────────────────────────────────────────────────────────────
FROM python:3.12-slim

# ── System dependencies ──────────────────────────────────────────────────────
# ffmpeg       — video rendering + audio muxing
# libass9      — ASS subtitle rendering (used by ffmpeg ass= filter)
# fonts-noto*  — Unicode / CJK / emoji font families for multi-language lyrics
# fontconfig   — font discovery used by libass / ffmpeg
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libass9 \
        fonts-noto \
        fonts-noto-cjk \
        fonts-noto-color-emoji \
        fontconfig \
        curl \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# ── yt-dlp (latest) ──────────────────────────────────────────────────────────
RUN curl -sSL https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp \
        -o /usr/local/bin/yt-dlp \
    && chmod +x /usr/local/bin/yt-dlp

# ── Python deps ──────────────────────────────────────────────────────────────
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ── Application code ─────────────────────────────────────────────────────────
COPY bot.py .

# Railway injects PORT but the bot doesn't need it (long-polling only)
CMD ["python", "-u", "bot.py"]

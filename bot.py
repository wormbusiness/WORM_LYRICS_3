#!/usr/bin/env python3
"""
Lyric Video Telegram Bot
Searches lrclib.net for synced lyrics, downloads audio via yt-dlp,
and renders a square lyric video with FFmpeg + ASS subtitles.
"""

import os
import re
import asyncio
import logging
import tempfile
import subprocess
import textwrap
from pathlib import Path

import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)

# ─── Logging ──────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ─── Config ───────────────────────────────────────────────────────────────────

BOT_TOKEN    = os.environ["BOT_TOKEN"]
MAX_RESULTS  = 5
MAX_CLIP_SEC = 120      # 2 minutes hard cap
VIDEO_SIZE   = 720      # px, square
VIDEO_BG     = "0x1a1a2e"   # deep navy background

# ─── Conversation states ──────────────────────────────────────────────────────

SEARCHING, CONFIRMING, TIMESTAMPING = range(3)


# ══════════════════════════════════════════════════════════════════════════════
# LRCLib helpers
# ══════════════════════════════════════════════════════════════════════════════

def search_lrclib(query: str) -> list[dict]:
    try:
        r = requests.get(
            "https://lrclib.net/api/search",
            params={"q": query},
            timeout=10,
        )
        r.raise_for_status()
        return r.json()[:MAX_RESULTS]
    except Exception as exc:
        logger.error("LRCLib search failed: %s", exc)
        return []


def parse_lrc(lrc_text: str) -> list[tuple[float, str]]:
    """Parse LRC timestamped lyrics → [(seconds, text), ...]."""
    pattern = re.compile(r"\[(\d{1,3}):(\d{2})[\.:](\d{2,3})\](.*)")
    lines: list[tuple[float, str]] = []
    for raw in lrc_text.splitlines():
        m = pattern.match(raw.strip())
        if not m:
            continue
        mins, secs, frac, text = m.groups()
        # normalise centiseconds / milliseconds → fractional seconds
        frac_sec = int(frac) / (1000 if len(frac) == 3 else 100)
        t = int(mins) * 60 + int(secs) + frac_sec
        text = text.strip()
        if text:
            lines.append((t, text))
    return sorted(lines, key=lambda x: x[0])


# ══════════════════════════════════════════════════════════════════════════════
# ASS subtitle builder
# ══════════════════════════════════════════════════════════════════════════════

_ASS_HEADER = """\
[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 1
ScaledBorderAndShadow: yes
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Noto Sans,42,&H00FFFFFF,&H000000FF,&H00000000,&HA0000000,0,0,0,0,100,100,1.5,0,1,2.5,1.5,2,55,55,90,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""".format(w=VIDEO_SIZE, h=VIDEO_SIZE)


def _t(s: float) -> str:
    """Float seconds → ASS timestamp H:MM:SS.cc"""
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    sc = s % 60
    return f"{h}:{m:02d}:{sc:05.2f}"


def _wrap(text: str, max_chars: int = 28) -> str:
    """Wrap long lines with ASS hard newline \\N."""
    if len(text) <= max_chars:
        return text
    return textwrap.fill(text, width=max_chars).replace("\n", r"\N")


def build_ass(
    lyrics: list[tuple[float, str]],
    start_offset: float,
    end_offset: float,
) -> str:
    events: list[str] = []
    # Add one sentinel entry so the last lyric has a defined end time
    sentinel = [(end_offset + 5, "")]
    pairs = list(zip(lyrics, lyrics[1:] + sentinel))

    for (t_start, text), (t_next, _) in pairs:
        adj_s = t_start - start_offset
        adj_e = t_next  - start_offset

        # Skip lines entirely outside [0, duration+1]
        if adj_e < 0 or adj_s > (end_offset - start_offset) + 1:
            continue

        adj_s = max(adj_s, 0.0)
        # Clamp end to a minimum display time
        if adj_e - adj_s < 0.5:
            adj_e = adj_s + 2.0

        safe = _wrap(text)
        # Escape ASS special chars
        safe = safe.replace("{", r"\{").replace("}", r"\}")

        events.append(
            f"Dialogue: 0,{_t(adj_s)},{_t(adj_e)},Default,,0,0,0,,{safe}"
        )

    return _ASS_HEADER + "\n".join(events) + "\n"


# ══════════════════════════════════════════════════════════════════════════════
# Audio download (yt-dlp)
# ══════════════════════════════════════════════════════════════════════════════

def download_audio(track: str, artist: str, out_dir: str) -> str:
    """
    Download audio via yt-dlp, trying multiple YouTube player clients.

    Railway (and most cloud providers) run on datacenter IPs that YouTube
    blocks with HTTP 403 for the default web player.  Requesting the stream
    as an Android / iOS client returns a different, unblocked CDN URL.
    We try three clients in order and stop at the first success.
    """
    query   = f"{artist} - {track} official audio"
    out_tpl = os.path.join(out_dir, "audio.%(ext)s")

    # Each value is passed to --extractor-args
    player_clients = [
        "youtube:player_client=android",
        "youtube:player_client=ios",
        "youtube:player_client=mweb",
    ]

    base_cmd = [
        "yt-dlp",
        f"ytsearch1:{query}",
        "--extract-audio",
        "--audio-format", "mp3",
        "--audio-quality", "0",
        "-o", out_tpl,
        "--no-playlist",
        "--no-warnings",
        "--quiet",
        "--format", "bestaudio/best",
    ]

    last_err: str = ""
    for client in player_clients:
        cmd = base_cmd + ["--extractor-args", client]
        logger.info("yt-dlp attempt with %s", client)
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=180)
            candidates = list(Path(out_dir).glob("audio.*"))
            if candidates:
                logger.info("Download succeeded with %s", client)
                return str(candidates[0])
        except subprocess.CalledProcessError as exc:
            last_err = exc.stderr.decode(errors="replace")
            logger.warning("yt-dlp failed (%s): %s", client, last_err[:300])
            # Remove any partial file before retrying
            for f in Path(out_dir).glob("audio.*"):
                f.unlink(missing_ok=True)

    raise RuntimeError(
        f"All player clients failed to download audio.\nLast error: {last_err[:500]}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Timestamp parsing
# ══════════════════════════════════════════════════════════════════════════════

def _to_sec(s: str) -> float:
    s = s.strip()
    if ":" in s:
        m, sc = s.split(":", 1)
        return int(m) * 60 + float(sc)
    return float(s)


def parse_timestamp(raw: str) -> tuple[float, float]:
    raw = raw.strip().lower()
    if raw == "nil":
        return 45.0, 75.0
    if "-" not in raw:
        raise ValueError(f"Expected M:SS-M:SS, got: {raw!r}")
    left, right = raw.split("-", 1)
    return _to_sec(left), _to_sec(right)


# ══════════════════════════════════════════════════════════════════════════════
# Video renderer (FFmpeg)
# ══════════════════════════════════════════════════════════════════════════════

def render_video(
    audio_path: str,
    lyrics: list[tuple[float, str]],
    start_sec: float,
    end_sec: float,
    out_path: str,
) -> None:
    duration = end_sec - start_sec

    # Narrow lyrics to a padded window so lines near edges still show
    window = [
        (t, txt) for t, txt in lyrics
        if start_sec - 3 <= t <= end_sec + 3
    ]

    ass_path = out_path.replace(".mp4", ".ass")
    with open(ass_path, "w", encoding="utf-8") as fh:
        fh.write(build_ass(window, start_sec, end_sec))

    # Escape path for FFmpeg filter string (handle colons on Windows too)
    escaped_ass = ass_path.replace("\\", "/").replace(":", r"\:")

    cmd = [
        "ffmpeg", "-y",
        # 1) Lavfi colour video source (duration baked in)
        "-f", "lavfi",
        "-i", f"color=c={VIDEO_BG}:size={VIDEO_SIZE}x{VIDEO_SIZE}:rate=30:duration={duration}",
        # 2) Audio with seek + trim
        "-ss", str(start_sec),
        "-t", str(duration),
        "-i", audio_path,
        # Burn subtitles
        "-vf", f"ass='{escaped_ass}'",
        "-map", "0:v",
        "-map", "1:a",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "22",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        out_path,
    ]

    logger.info("FFmpeg: %s", " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, timeout=300)
    if result.returncode != 0:
        err = result.stderr.decode(errors="replace")
        logger.error("FFmpeg stderr:\n%s", err)
        raise RuntimeError(f"FFmpeg failed (code {result.returncode})")


# ══════════════════════════════════════════════════════════════════════════════
# Telegram conversation handlers
# ══════════════════════════════════════════════════════════════════════════════

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text(
        "🎵 *Lyric Video Bot*\n\n"
        "Type a song name (and artist) to search.\n"
        "_Example: Blinding Lights The Weeknd_\n\n"
        "Use /cancel at any time to reset.",
        parse_mode="Markdown",
    )
    return SEARCHING


async def handle_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.message.text.strip()
    msg = await update.message.reply_text("🔍 Searching LRCLib…")

    results = search_lrclib(query)
    if not results:
        await msg.edit_text(
            "❌ No results found. Try a different query."
        )
        return SEARCHING

    context.user_data["results"] = results

    lines = ["🎶 *Search Results:*\n"]
    keyboard: list[list[InlineKeyboardButton]] = []

    for i, r in enumerate(results, 1):
        track  = r.get("trackName",  "Unknown")
        artist = r.get("artistName", "Unknown")
        album  = r.get("albumName",  "")
        synced = bool(r.get("syncedLyrics"))
        icon   = "✅" if synced else "⚠️"

        label = f"{i}. {icon} *{track}* — {artist}"
        if album:
            label += f" \\({album}\\)"
        lines.append(label)

        keyboard.append([
            InlineKeyboardButton(
                f"{i}. {track} — {artist}",
                callback_data=f"pick:{i - 1}",
            )
        ])

    keyboard.append([InlineKeyboardButton("❌ Cancel", callback_data="cancel")])
    lines.append("\n✅ synced lyrics   ⚠️ plain lyrics only")

    await msg.edit_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return CONFIRMING


async def handle_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    cq = update.callback_query
    await cq.answer()

    if cq.data == "cancel":
        await cq.edit_message_text("❌ Cancelled. Send me a new search.")
        return SEARCHING

    idx = int(cq.data.split(":")[1])
    sel = context.user_data["results"][idx]

    if not sel.get("syncedLyrics"):
        await cq.edit_message_text(
            "⚠️ That track has no synced lyrics on LRCLib.\n"
            "Try a different result or send a new search.",
        )
        return SEARCHING

    context.user_data["selected"] = sel

    track  = sel.get("trackName",  "Unknown")
    artist = sel.get("artistName", "Unknown")
    dur    = sel.get("duration",   0)
    dur_s  = f"{int(dur)//60}:{int(dur)%60:02d}" if dur else "unknown"

    await cq.edit_message_text(
        f"✅ *{track}* — *{artist}*\n"
        f"⏱ Duration: {dur_s}\n\n"
        "Now send me the *clip timestamp range*.\n"
        "Format: `M:SS-M:SS`   e.g. `0:45-1:15`\n"
        "Or send `nil` to use the default (0:45–1:15)",
        parse_mode="Markdown",
    )
    return TIMESTAMPING


async def handle_timestamp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = update.message.text.strip()

    try:
        start_sec, end_sec = parse_timestamp(raw)
    except ValueError:
        await update.message.reply_text(
            "❌ Bad format. Use `M:SS-M:SS` (e.g. `1:00-1:30`) or `nil`.",
            parse_mode="Markdown",
        )
        return TIMESTAMPING

    if end_sec <= start_sec:
        await update.message.reply_text("❌ End time must be after start time.")
        return TIMESTAMPING

    if end_sec - start_sec > MAX_CLIP_SEC:
        await update.message.reply_text(
            f"❌ Clip too long (max {MAX_CLIP_SEC}s). Please shorten the range."
        )
        return TIMESTAMPING

    sel    = context.user_data["selected"]
    track  = sel.get("trackName",  "Unknown")
    artist = sel.get("artistName", "Unknown")
    lrc    = sel.get("syncedLyrics", "")
    ts_str = raw if raw.lower() != "nil" else "0:45–1:15"

    status = await update.message.reply_text(
        f"🎬 *{track}* — {artist}\n"
        f"⏱ Clip: {ts_str}\n\n"
        "⏳ Downloading audio from YouTube…",
        parse_mode="Markdown",
    )

    lyrics = parse_lrc(lrc)
    if not lyrics:
        await status.edit_text("❌ Could not parse synced lyrics. Try another song.")
        return SEARCHING

    with tempfile.TemporaryDirectory(prefix="lyricbot_") as tmpdir:
        try:
            audio_path = download_audio(track, artist, tmpdir)

            await status.edit_text(
                f"🎬 *{track}* — {artist}\n"
                f"⏱ Clip: {ts_str}\n\n"
                "🎵 Audio ready ✅\n"
                "⏳ Rendering lyric video…",
                parse_mode="Markdown",
            )

            out_path = os.path.join(tmpdir, "lyric_video.mp4")
            render_video(audio_path, lyrics, start_sec, end_sec, out_path)

            await status.edit_text("📤 Uploading…")

            with open(out_path, "rb") as vf:
                await update.message.reply_video(
                    video=vf,
                    caption=f"🎵 *{track}* — {artist}",
                    parse_mode="Markdown",
                    supports_streaming=True,
                )

            await status.delete()
            await update.message.reply_text(
                "✅ Done! Send another song to search for."
            )

        except (subprocess.CalledProcessError, RuntimeError) as exc:
            logger.error("Audio download error: %s", exc)
            await status.edit_text(
                "❌ Could not download audio from YouTube.\n"
                "Try a more specific search or a different song."
            )
        except Exception as exc:
            logger.exception("Render error")
            await status.edit_text(f"❌ Error: {str(exc)[:300]}")

    return SEARCHING


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text("❌ Cancelled. Send me a song to search for.")
    return SEARCHING


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start",  cmd_start),
            MessageHandler(filters.TEXT & ~filters.COMMAND, handle_search),
        ],
        states={
            SEARCHING: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_search),
            ],
            CONFIRMING: [
                CallbackQueryHandler(handle_confirm),
            ],
            TIMESTAMPING: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_timestamp),
            ],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        # allow_reentry MUST be False (the default). When True, any text message
        # matches the entry-point MessageHandler and re-triggers handle_search,
        # even while the conversation is already in the TIMESTAMPING state.
    )
    app.add_handler(conv)

    logger.info("Bot starting…")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()

# 🎵 Lyric Video Bot — Deployment Guide

A Telegram bot that turns any song into a short lyric video clip.  
It fetches synced lyrics from **LRCLib**, downloads audio via **yt-dlp / YouTube**,  
then renders a square lyric video with **FFmpeg** and sends it back to you.

---

## How It Works (User Flow)

```
You: blinding lights weeknd
Bot: [Shows 5 results with ✅/⚠️ icons]
You: [Tap result #1]
Bot: Selected ✅ Blinding Lights — The Weeknd (3:22)
     Send a timestamp range, e.g. 0:45-1:15, or nil for default
You: nil
Bot: ⏳ Downloading audio…  🎵 Rendering video…
Bot: [Sends 720×720 MP4 lyric video]
```

---

## Project Structure

```
lyric-bot/
├── bot.py            ← all bot logic
├── requirements.txt  ← Python deps (only 2!)
├── Dockerfile        ← installs ffmpeg, yt-dlp, Noto fonts
├── railway.toml      ← Railway build/deploy config
├── .gitignore
└── README.md
```

---

## Prerequisites

| Tool | Purpose | Get it |
|------|---------|--------|
| **Telegram account** | Create & own the bot | telegram.org |
| **GitHub account** | Host the repo | github.com |
| **Railway account** | Run the bot 24/7 | railway.app |

No local Python, Docker, or FFmpeg needed — Railway builds everything.

---

## Step 1 — Create a Telegram Bot

1. Open Telegram and search for **@BotFather**.
2. Send `/newbot` and follow the prompts:
   - Choose a display name (e.g. `Lyric Video Bot`)
   - Choose a username ending in `bot` (e.g. `my_lyric_video_bot`)
3. BotFather will reply with a **token** that looks like:

   ```
   123456789:AAFxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   ```

4. **Save this token** — you'll need it in Step 4.

> ⚠️ Never commit this token to Git. Treat it like a password.

---

## Step 2 — Push the Code to GitHub

### Option A — GitHub website (no terminal needed)

1. Go to [github.com/new](https://github.com/new) and create a **private** repo named `lyric-bot`.
2. On the repo page click **"uploading an existing file"**.
3. Drag and drop all four files (`bot.py`, `requirements.txt`, `Dockerfile`, `railway.toml`).
4. Click **Commit changes**.

### Option B — Terminal

```bash
cd lyric-bot
git init
git add .
git commit -m "Initial commit"
# Replace <you> with your GitHub username
git remote add origin https://github.com/<you>/lyric-bot.git
git push -u origin main
```

---

## Step 3 — Deploy on Railway

1. Sign in at [railway.app](https://railway.app) (use your GitHub account).
2. Click **"New Project"** → **"Deploy from GitHub repo"**.
3. Authorise Railway to access your repositories and select `lyric-bot`.
4. Railway auto-detects the `Dockerfile` and starts building.  
   The **first build takes ~3–5 minutes** (downloads fonts, ffmpeg, etc.).

---

## Step 4 — Set the Environment Variable

The bot reads `BOT_TOKEN` from the environment — it must be set before the  
container starts.

1. In your Railway project, click the **lyric-bot service**.
2. Go to the **Variables** tab.
3. Click **"+ New Variable"** and add:

   | Name | Value |
   |------|-------|
   | `BOT_TOKEN` | `123456789:AAFxxxxx…` (your BotFather token) |

4. Railway will automatically redeploy with the new variable.

---

## Step 5 — Verify the Bot is Running

1. Open the **Deployments** tab in Railway and wait for the status to turn green ✅.
2. Click **"View Logs"** — you should see:

   ```
   Bot starting…
   Application started
   ```

3. Open Telegram, find your bot and send `/start`.  
   It should reply with the welcome message immediately.

---

## Usage Reference

| Input | Effect |
|-------|--------|
| Any text | Searches LRCLib for matching songs |
| Tap a result | Selects that track (✅ = synced lyrics available) |
| `M:SS-M:SS` | Sets the clip range, e.g. `1:00-1:30` |
| `nil` | Uses default range 0:45–1:15 |
| `/cancel` | Resets the conversation |
| `/start` | Restarts the conversation |

**Clip limits:** minimum 1 second, maximum 2 minutes.

---

## Troubleshooting

### Bot doesn't respond
- Check Railway logs for `BOT_TOKEN` errors.
- Make sure the `BOT_TOKEN` variable is set and the deployment succeeded.
- Ensure you haven't started another instance of the bot elsewhere (only one poller allowed).

### "Could not download audio"
- The song may be age-restricted or region-blocked on YouTube.
- Try appending "audio" or "lyrics" to your search, e.g. `blinding lights audio`.
- yt-dlp is pinned to the latest release in the Dockerfile (`curl` install). If YouTube changes their API, redeploy to pick up an updated yt-dlp binary.

### Subtitles not showing / garbled text
- The Dockerfile installs `fonts-noto`, `fonts-noto-cjk`, and runs `fc-cache`.  
  If you forked and removed those lines, re-add them.
- Arabic / RTL scripts render left-to-right in ASS by default. This is a known  
  ASS limitation; the lyrics are still readable.

### "FFmpeg failed"
- Check the Railway logs for the full FFmpeg stderr output.
- This usually means the audio file is corrupted or yt-dlp timed out.  
  Try a different song or timestamp range.

### Build times out on Railway
- Railway's free tier has a 500 MB image size limit. The Noto CJK font package  
  is ~100 MB. If you don't need CJK support, remove `fonts-noto-cjk` from the  
  Dockerfile to save space and build time.

---

## Updating the Bot

Push a new commit to your GitHub repo:

```bash
git add bot.py
git commit -m "Fix: wrap long CJK lines"
git push
```

Railway detects the push and redeploys automatically.

---

## Customisation Tips

| What | Where | How |
|------|-------|-----|
| Background colour | `bot.py` → `VIDEO_BG` | Any hex, e.g. `0x000000` for black |
| Video resolution | `bot.py` → `VIDEO_SIZE` | `1080` for HD (slower render) |
| Font / size | `bot.py` → `_ASS_HEADER` | Change `Noto Sans` and `42` |
| Max clip length | `bot.py` → `MAX_CLIP_SEC` | Default 120 (seconds) |
| Default timestamp | `bot.py` → `parse_timestamp` | Change `45.0, 75.0` |
| Max search results | `bot.py` → `MAX_RESULTS` | Default 5 |

---

## Architecture Diagram

```
Telegram User
     │
     │  text message
     ▼
python-telegram-bot (long-polling)
     │
     ├─► LRCLib API  ──► synced .lrc lyrics
     │
     ├─► yt-dlp      ──► YouTube audio (.mp3)
     │
     └─► FFmpeg
           ├── lavfi color source  (720×720 black canvas)
           ├── audio input + seek/trim
           └── ass= filter (Noto Sans subtitles)
                    │
                    ▼
              lyric_video.mp4  ──► reply_video() ──► User
```

---

## Free Tier Notes

Railway's **Hobby plan** ($5/month credit) is more than enough for personal use.  
The bot uses ~0 GB networking at idle and renders a typical 30-second clip in  
under 20 seconds on their shared instances.

There is no persistent storage needed — all temp files are written to `/tmp`  
inside the container and cleaned up after each render.

---

*Built with python-telegram-bot · LRCLib · yt-dlp · FFmpeg*

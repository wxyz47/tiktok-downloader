# tiktok-downloader-bot 🎵

A Telegram bot that downloads TikTok videos **without a watermark**:
send a TikTok link, get the video back in the chat. Use `/mp3 <link>`
to get the audio only.

Short links (`vm.tiktok.com`, `vt.tiktok.com`) and full links
(`tiktok.com/@user/video/…`) are both supported. The bot is open to
everyone who can message it, with a per-user rate limit (5 downloads
per 10 minutes by default) and one download at a time per user.

## Features

- **Watermark-free video** — yt-dlp's TikTok extractor serves the clean
  stream TikTok provides for the post, sent back as a streamable MP4
- **MP3 mode** — `/mp3 <link>` extracts the sound as an MP3 file
- **Per-user rate limiting** — configurable request quota per user, and
  parallel downloads from the same user are serialized
- **Optional cookies** — drop a `cookies.txt` next to `bot.py` to get
  past region- or login-gated posts (used automatically when present)
- **Auto-compress oversized videos** — videos over Telegram's 50 MB bot
  limit are re-encoded with ffmpeg (bitrate derived from the duration)
  to fit just under the limit, instead of being refused

## Requirements

- Python **3.10+**
- **ffmpeg** (used by yt-dlp to merge / convert to MP4 and MP3)
- A Telegram bot token from [@BotFather](https://t.me/BotFather)

## Setup

1. **Get a token.** Talk to @BotFather → `/newbot` → copy the token.

2. **Clone and create a virtualenv:**

   ```bash
   git clone https://github.com/wxyz47/tiktok-downloader-bot.git
   cd tiktok-downloader-bot

   python3 -m venv venv
   venv/bin/pip install -r requirements.txt
   ```

3. **Provide the token** (never commit it):

   ```bash
   export BOT_TOKEN=123456789:AA-your-telegram-bot-token
   ```

   …or, for local development only:

   ```bash
   echo '123456789:AA...' > token.txt && chmod 600 token.txt
   ```

   See `.env.example` for all supported environment variables.

4. **Run it:**

   ```bash
   ./start.sh        # supervisor loop with auto-restart
   ```

   …or directly:

   ```bash
   venv/bin/python bot.py
   ```

   …or with systemd:

   ```ini
   # ~/.config/systemd/user/tiktok-downloader-bot.service
   [Unit]
   Description=tiktok-downloader-bot Telegram bot
   After=network-online.target

   [Service]
   WorkingDirectory=/path/to/tiktok-downloader-bot
   Environment=BOT_TOKEN=123456789:AA-your-telegram-bot-token
   ExecStart=/path/to/tiktok-downloader-bot/venv/bin/python bot.py
   Restart=always

   [Install]
   WantedBy=default.target
   ```

   ```bash
   systemctl --user enable --now tiktok-downloader-bot
   ```

## Commands

| Command | What it does |
| --- | --- |
| `/start` | Show help |
| `/help` | Show help |
| *(send a TikTok link)* | Download the video, watermark-free |
| `/mp3 <TikTok link>` | Download the audio as MP3 |

## How it works

```
TikTok link
  → URL extracted from the message (short links resolved by yt-dlp)
  → yt-dlp download (clean stream, optional cookies.txt)
  → if over Telegram's 50 MB bot limit: ffmpeg re-encode to fit
  → video / audio sent back to the chat
  → temp files deleted
```

Downloads run in a temp folder that is removed after every request.
Nothing is stored: no database, no history, no user data beyond the
in-memory rate-limit counters (reset on restart).

## Notes on TikTok downloads

- TikTok changes its APIs regularly; **keep yt-dlp up to date**
  (`venv/bin/pip install -U yt-dlp`) — most "it stopped working"
  reports are an outdated extractor.
- Some posts are **region-locked or login-gated**. For those, export a
  `cookies.txt` from a browser where you are logged in to TikTok and
  place it next to `bot.py`. Treat that file like a password: it is
  your logged-in session, and it is gitignored for that reason.
- **Photo posts**: slideshow posts that TikTok serves as a video are
  handled; pure image posts are not supported yet.
- Only download content you have the right to save, and respect
  TikTok's Terms of Service and the creators' rights.

## License

MIT — see [LICENSE](LICENSE).

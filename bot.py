"""tiktok-downloader-bot — Telegram bot that downloads TikTok videos.

Send a TikTok link, get the video back without a watermark.
Use /mp3 <link> to get the audio only.

The token is read from the BOT_TOKEN environment variable (preferred)
or from token.txt (local fallback, gitignored — never commit it).
"""

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict, deque
from pathlib import Path

from telegram import Message, Update
from telegram.constants import ParseMode
from telegram.error import NetworkError, TimedOut
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent

# --- Tunables (environment overrides, see .env.example) -------------------
MAX_VIDEO_MB = int(os.environ.get("MAX_VIDEO_MB", "50"))      # Telegram bot upload limit
RATE_LIMIT_COUNT = int(os.environ.get("RATE_LIMIT_COUNT", "5"))
RATE_LIMIT_WINDOW = int(os.environ.get("RATE_LIMIT_WINDOW", "600"))  # seconds
DOWNLOAD_TIMEOUT = int(os.environ.get("DOWNLOAD_TIMEOUT", "180"))

TIKTOK_URL_RE = re.compile(
    r"https?://(?:www\.|m\.|vm\.|vt\.)?tiktok\.com/[^\s]+", re.IGNORECASE
)

HELP_TEXT = (
    "<b>tiktok-downloader-bot</b>\n\n"
    "Send me a TikTok link and I will send the video back "
    "<b>without a watermark</b>.\n\n"
    "<b>Commands</b>\n"
    "/start — show this help\n"
    "/help — show this help\n"
    "/mp3 &lt;link&gt; — download the audio (MP3) of a TikTok video\n\n"
    "Short links (vm.tiktok.com / vt.tiktok.com) and full links "
    "(tiktok.com/@user/video/…) are both supported. "
    "Photo slideshows are sent as a video when TikTok provides one; "
    "pure image posts are not supported yet."
)

# Per-user request timestamps for rate limiting, and a lock per user so
# one user cannot run parallel downloads.
_user_hits: dict[int, deque] = defaultdict(deque)
_user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


def load_token() -> str:
    token = os.environ.get("BOT_TOKEN", "").strip()
    if token:
        return token
    token_file = BASE_DIR / "token.txt"
    if token_file.exists():
        return token_file.read_text(encoding="utf-8").strip()
    return ""


def rate_limited(user_id: int) -> bool:
    now = time.time()
    hits = _user_hits[user_id]
    while hits and hits[0] < now - RATE_LIMIT_WINDOW:
        hits.popleft()
    if len(hits) >= RATE_LIMIT_COUNT:
        return True
    hits.append(now)
    return False


def find_tiktok_url(text: str) -> str | None:
    match = TIKTOK_URL_RE.search(text or "")
    return match.group(0).rstrip(").,") if match else None


def download(url: str, audio_only: bool, workdir: Path) -> Path:
    """Download with yt-dlp and return the produced file.

    yt-dlp's TikTok extractor serves the clean (watermark-free) stream
    when it is available for the post.
    """
    outtmpl = str(workdir / "%(id)s.%(ext)s")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--no-warnings",
        "--socket-timeout", "30",
        "--retries", "3",
        "-o", outtmpl,
    ]
    # Optional cookies help with region / login-gated posts.
    cookies = BASE_DIR / "cookies.txt"
    if cookies.exists():
        cmd += ["--cookies", str(cookies)]
    # Only for networks behind a TLS-intercepting proxy (see README).
    if os.environ.get("YTDLP_NO_CHECK_CERT") == "1":
        cmd += ["--no-check-certificates"]
    if audio_only:
        cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        cmd += ["-f", "mp4/best", "--merge-output-format", "mp4"]
    cmd.append(url)

    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=DOWNLOAD_TIMEOUT
    )
    files = [p for p in workdir.iterdir() if p.is_file()]
    if result.returncode != 0 or not files:
        tail = "\n".join((result.stderr or result.stdout).splitlines()[-15:])
        raise RuntimeError(tail.strip() or "yt-dlp failed without an error message")
    # The media file is the largest output (info JSON etc. are smaller).
    return max(files, key=lambda p: p.stat().st_size)


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    return float(out.stdout.strip())


def compress_to_fit(src: Path, workdir: Path, target_mb: float) -> Path:
    """Re-encode a video so it fits target_mb, aiming just under it.

    Two-pass-style single encode: total bitrate is derived from the
    duration, audio is fixed at 96 kbps, the rest goes to the video.
    Tries again 20% lower if the first attempt is still too big.
    """
    duration = probe_duration(src)
    if duration <= 0:
        raise RuntimeError("Could not read the video duration for compression.")
    dst = workdir / "compressed.mp4"
    for factor in (0.97, 0.78, 0.6):
        total_kbps = target_mb * 8192 * factor / duration
        video_kbps = max(200, int(total_kbps - 96))
        result = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src),
             "-c:v", "libx264", "-preset", "veryfast",
             "-b:v", f"{video_kbps}k", "-maxrate", f"{video_kbps}k",
             "-bufsize", f"{video_kbps * 2}k",
             "-c:a", "aac", "-b:a", "96k",
             "-movflags", "+faststart", str(dst)],
            capture_output=True, text=True, timeout=DOWNLOAD_TIMEOUT * 2,
        )
        if result.returncode != 0:
            raise RuntimeError(
                "Compression failed:\n" + "\n".join(result.stderr.splitlines()[-10:])
            )
        if dst.stat().st_size <= target_mb * 1024 * 1024:
            return dst
    return dst


async def safe_edit(message: Message, text: str, **kwargs) -> None:
    """Edit a status message, retrying transient Telegram network errors.

    If every attempt fails the flow continues anyway — the important
    part is delivering the file, not the status text.
    """
    for attempt in range(3):
        try:
            await message.edit_text(text, **kwargs)
            return
        except (NetworkError, TimedOut):
            if attempt < 2:
                await asyncio.sleep(2 * (attempt + 1))
        except Exception:
            return


async def send_media(chat, media: Path, audio_only: bool) -> None:
    """Send the file, retrying transient network errors once."""
    for attempt in range(2):
        try:
            with media.open("rb") as fh:
                if audio_only:
                    await chat.send_audio(
                        audio=fh, filename=media.name, write_timeout=300
                    )
                else:
                    await chat.send_video(
                        video=fh, filename=media.name,
                        supports_streaming=True, write_timeout=300,
                    )
            return
        except (NetworkError, TimedOut):
            if attempt == 1:
                raise
            await asyncio.sleep(3)


async def process_link(update: Update, url: str, audio_only: bool) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if rate_limited(user.id):
        await update.message.reply_text(
            f"Slow down — max {RATE_LIMIT_COUNT} downloads per "
            f"{RATE_LIMIT_WINDOW // 60} minutes. Try again in a bit."
        )
        return

    async with _user_locks[user.id]:
        status = await update.message.reply_text(
            "Downloading audio…" if audio_only else "Downloading video…"
        )
        workdir = Path(tempfile.mkdtemp(prefix="ttdl-"))
        try:
            media = await asyncio.to_thread(download, url, audio_only, workdir)
            size_mb = media.stat().st_size / (1024 * 1024)
            if size_mb > MAX_VIDEO_MB and not audio_only:
                await safe_edit(
                    status,
                    f"That video is {size_mb:.1f} MB — over Telegram's "
                    f"{MAX_VIDEO_MB} MB bot limit. Compressing it to fit…",
                )
                media = await asyncio.to_thread(
                    compress_to_fit, media, workdir, MAX_VIDEO_MB - 1
                )
                size_mb = media.stat().st_size / (1024 * 1024)
            if size_mb > MAX_VIDEO_MB:
                await safe_edit(
                    status,
                    f"That file is {size_mb:.1f} MB even after compression — "
                    f"over Telegram's {MAX_VIDEO_MB} MB bot limit, "
                    "so I can't send it.",
                )
                return
            await safe_edit(status, "Uploading…")
            await send_media(chat, media, audio_only)
            try:
                await status.delete()
            except Exception:
                pass
        except subprocess.TimeoutExpired:
            await safe_edit(
                status,
                f"Download timed out after {DOWNLOAD_TIMEOUT}s. "
                "The link may be region-locked — try another one.",
            )
        except RuntimeError as e:
            await safe_edit(
                status,
                "Download failed. Full error from yt-dlp:\n\n"
                f"<pre>{str(e)[:3500]}</pre>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as e:  # keep the bot alive on unexpected errors
            await safe_edit(status, f"Something went wrong: {e}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP_TEXT, parse_mode=ParseMode.HTML)


async def cmd_mp3(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    url = find_tiktok_url(" ".join(context.args)) if context.args else None
    if not url:
        await update.message.reply_text("Usage: /mp3 <TikTok link>")
        return
    await process_link(update, url, audio_only=True)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    url = find_tiktok_url(update.message.text or "")
    if not url:
        await update.message.reply_text(
            "That doesn't look like a TikTok link. Send me a tiktok.com link."
        )
        return
    await process_link(update, url, audio_only=False)


def main() -> None:
    token = load_token()
    if not token:
        raise SystemExit(
            "No token found. Set BOT_TOKEN or put your token in token.txt "
            "(see README)."
        )
    app = (
        Application.builder()
        .token(token)
        .connect_timeout(30)
        .read_timeout(60)
        .write_timeout(300)
        .pool_timeout(30)
        .build()
    )

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        print(f"Handler error: {context.error!r}", flush=True)

    app.add_error_handler(on_error)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("mp3", cmd_mp3))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    print("tiktok-downloader-bot is running…")
    app.run_polling()


if __name__ == "__main__":
    main()

import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yt_dlp
from flask import Flask, Response, jsonify, render_template, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
ALLOWED_FORMATS = {"mp3", "m4a", "wav"}
ALLOWED_QUALITIES = {"128", "192", "256", "320"}
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_URL_LENGTH = 2048
MAX_DURATION_SECONDS = 30 * 60  # 30 minutes max
MAX_SOURCE_FILESIZE = 100 * 1024 * 1024  # 100 MB max source download
FFMPEG_TIMEOUT_SECONDS = 180
FILE_TTL_SECONDS = 15 * 60  # Clean up un-downloaded previews after 15 minutes

app = Flask(__name__)


def cleanup_expired_files(max_age_seconds: int = FILE_TTL_SECONDS) -> None:
    """Remove stale files from the downloads directory older than max_age_seconds."""
    now = time.time()
    for item in DOWNLOAD_DIR.iterdir():
        if not item.is_file():
            continue
        try:
            if now - item.stat().st_mtime > max_age_seconds:
                item.unlink(missing_ok=True)
        except OSError:
            pass


def validate_youtube_url(raw_url: str) -> str:
    """Validate a YouTube URL and return its canonical watch URL."""
    if not isinstance(raw_url, str):
        raise ValueError("Please provide a valid YouTube URL.")

    url = raw_url.strip()
    if not url or len(url) > MAX_URL_LENGTH:
        raise ValueError("Please provide a valid YouTube URL.")

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("URL must start with http:// or https://.")

    if parsed.username or parsed.password or parsed.port is not None:
        raise ValueError("Invalid URL format.")

    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise ValueError("Only YouTube URLs are supported.")

    video_id = None
    if host == "youtu.be":
        path_parts = [part for part in parsed.path.split("/") if part]
        if path_parts and YOUTUBE_ID_RE.match(path_parts[0]):
            video_id = path_parts[0]
    else:
        if parsed.path == "/watch":
            query_params = parse_qs(parsed.query)
            candidate = query_params.get("v", [""])[0]
            if YOUTUBE_ID_RE.match(candidate):
                video_id = candidate
        elif parsed.path.startswith(("/shorts/", "/live/", "/embed/")):
            path_parts = [part for part in parsed.path.split("/") if part]
            if len(path_parts) >= 2 and YOUTUBE_ID_RE.match(path_parts[1]):
                video_id = path_parts[1]

    if not video_id:
        raise ValueError("Could not find a valid YouTube video ID in that URL.")

    return f"https://www.youtube.com/watch?v={video_id}"


def sanitize_filename(title: str) -> str:
    """Sanitize a video title into a safe cross-platform filename stem."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    cleaned = cleaned.replace("..", "")

    if not cleaned:
        cleaned = "audio"

    if cleaned.upper() in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    return cleaned[:100].strip(" .") or "audio"


def format_duration(seconds: int | float | None) -> str:
    """Format duration in seconds into MM:SS or HH:MM:SS."""
    if not seconds or seconds < 0:
        return "0:00"
    total_seconds = int(seconds)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def map_ytdlp_error(exc: Exception) -> str:
    """Convert yt-dlp errors into clear user-facing error messages."""
    message = str(exc).lower()
    if "private video" in message:
        return "This video is private and cannot be accessed."
    if "members-only" in message or "join this channel" in message:
        return "This video is restricted to channel members."
    if "age" in message and ("confirm" in message or "sign in" in message):
        return "This video is age-restricted and cannot be retrieved."
    if "unavailable" in message or "removed" in message or "does not exist" in message:
        return "This video is unavailable or has been removed."
    if "drm" in message:
        return "DRM-protected content is not supported."
    if "file is larger than max-filesize" in message:
        return "The source audio exceeds the 100 MB size limit."
    return "Unable to retrieve media from this URL. Please verify the link and your permissions."


def fetch_video_info(canonical_url: str) -> dict:
    """Retrieve metadata for a single YouTube video without downloading it."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "allowed_extractors": ["youtube"],
        "socket_timeout": 20,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(canonical_url, download=False)

    if not info:
        raise ValueError("No media information was found for this URL.")

    if info.get("is_live") or info.get("live_status") == "is_live":
        raise ValueError("Live streams are not supported.")

    duration = info.get("duration")
    if duration and duration > MAX_DURATION_SECONDS:
        raise ValueError("Videos longer than 30 minutes exceed the processing limit.")

    formats = info.get("formats") or []
    has_audio = any(fmt.get("acodec") not in (None, "none") for fmt in formats)
    if formats and not has_audio:
        raise ValueError("No downloadable audio stream was found for this video.")

    return info


def find_ffmpeg() -> str | None:
    """Locate FFmpeg on PATH or in standard Windows installation directories."""
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe",
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
        Path("C:/Program Files/ffmpeg/bin/ffmpeg.exe"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    winget_packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
    if winget_packages.is_dir():
        for match in winget_packages.glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"):
            if match.is_file():
                return str(match)

    return None


def convert_audio_with_ffmpeg(
    source_path: Path, output_path: Path, audio_format: str, quality: str
) -> None:
    """Convert downloaded source media to the requested audio format using FFmpeg."""
    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg is not installed or not available on the system PATH.")

    command = [ffmpeg_bin, "-y", "-i", str(source_path), "-vn"]

    if audio_format == "mp3":
        command.extend(["-c:a", "libmp3lame", "-b:a", f"{quality}k"])
    elif audio_format == "m4a":
        command.extend(["-c:a", "aac", "-b:a", f"{quality}k", "-movflags", "+faststart"])
    elif audio_format == "wav":
        command.extend(["-c:a", "pcm_s16le"])
    else:
        raise ValueError("Unsupported audio format.")

    command.append(str(output_path))

    result = subprocess.run(
        command,
        shell=False,
        capture_output=True,
        text=True,
        timeout=FFMPEG_TIMEOUT_SECONDS,
    )
    if result.returncode != 0 or not output_path.is_file():
        raise RuntimeError("Audio conversion failed during FFmpeg processing.")


@app.route("/")
def index():
    """Render the TuneFetch home page."""
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    """Validate the submitted YouTube URL and return video metadata."""
    cleanup_expired_files()
    payload = request.get_json(silent=True) or {}
    raw_url = payload.get("url", "")

    try:
        canonical_url = validate_youtube_url(raw_url)
        info = fetch_video_info(canonical_url)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except yt_dlp.utils.DownloadError as exc:
        return jsonify({"error": map_ytdlp_error(exc)}), 422
    except Exception:
        return jsonify({"error": "Failed to analyze the video. Please try again."}), 500

    return jsonify(
        {
            "normalized_url": canonical_url,
            "title": info.get("title") or "Untitled Video",
            "channel": info.get("channel") or info.get("uploader") or "",
            "duration": info.get("duration") or 0,
            "duration_formatted": format_duration(info.get("duration")),
            "thumbnail": info.get("thumbnail") or "",
            "supported_formats": ["mp3", "m4a", "wav"],
            "supported_qualities": ["128", "192", "256", "320"],
        }
    )


@app.route("/process", methods=["POST"])
def process():
    """Download authorized audio via yt-dlp and convert it with FFmpeg."""
    cleanup_expired_files()
    payload = request.get_json(silent=True) or {}

    raw_url = payload.get("url", "")
    audio_format = str(payload.get("format", "")).lower().strip()
    quality = str(payload.get("quality", "")).lower().strip()

    if audio_format not in ALLOWED_FORMATS:
        return jsonify({"error": "Unsupported audio format selected."}), 400

    if audio_format != "wav" and quality not in ALLOWED_QUALITIES:
        return jsonify({"error": "Unsupported audio quality selected."}), 400

    if not find_ffmpeg():
        return (
            jsonify(
                {
                    "error": "FFmpeg was not found on your system PATH. Please install FFmpeg and restart the app."
                }
            ),
            503,
        )

    try:
        canonical_url = validate_youtube_url(raw_url)
        info = fetch_video_info(canonical_url)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except yt_dlp.utils.DownloadError as exc:
        return jsonify({"error": map_ytdlp_error(exc)}), 422
    except Exception:
        return jsonify({"error": "Failed to validate the video before processing."}), 500

    clean_title = sanitize_filename(info.get("title") or "audio")
    unique_token = uuid.uuid4().hex[:8]
    stored_filename = f"{clean_title}__{unique_token}.{audio_format}"
    download_name = f"{clean_title}.{audio_format}"
    output_path = DOWNLOAD_DIR / stored_filename

    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "format": "bestaudio/best",
                "outtmpl": os.path.join(tmp_dir, "source.%(ext)s"),
                "max_filesize": MAX_SOURCE_FILESIZE,
                "allowed_extractors": ["youtube"],
                "socket_timeout": 20,
            }

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([canonical_url])

            downloaded_files = [
                path for path in Path(tmp_dir).iterdir() if path.is_file() and not path.name.endswith(".part")
            ]
            if not downloaded_files:
                raise RuntimeError("No audio file was downloaded.")

            source_path = downloaded_files[0]
            if source_path.stat().st_size > MAX_SOURCE_FILESIZE:
                raise ValueError("The source audio exceeds the 100 MB size limit.")

            convert_audio_with_ffmpeg(source_path, output_path, audio_format, quality)
    except ValueError as exc:
        output_path.unlink(missing_ok=True)
        return jsonify({"error": str(exc)}), 400
    except yt_dlp.utils.DownloadError as exc:
        output_path.unlink(missing_ok=True)
        return jsonify({"error": map_ytdlp_error(exc)}), 422
    except subprocess.TimeoutExpired:
        output_path.unlink(missing_ok=True)
        return jsonify({"error": "Audio conversion timed out. Please try a shorter video."}), 504
    except RuntimeError as exc:
        output_path.unlink(missing_ok=True)
        return jsonify({"error": str(exc)}), 500
    except Exception:
        output_path.unlink(missing_ok=True)
        return jsonify({"error": "An unexpected error occurred while processing the audio."}), 500

    return jsonify(
        {
            "message": f"Audio ready in {audio_format.upper()} format.",
            "filename": stored_filename,
            "download_name": download_name,
            "preview_url": f"/download/{stored_filename}",
            "download_url": f"/download/{stored_filename}?download=1",
        }
    )


@app.route("/download/<filename>")
def download(filename: str):
    """Serve the processed audio file for preview or download, cleaning up after download."""
    if "/" in filename or "\\" in filename or ".." in filename:
        return jsonify({"error": "Invalid filename."}), 400

    ext = Path(filename).suffix.lower().lstrip(".")
    if ext not in ALLOWED_FORMATS:
        return jsonify({"error": "Unsupported file type."}), 400

    target_path = (DOWNLOAD_DIR / filename).resolve()
    if target_path.parent != DOWNLOAD_DIR.resolve() or not target_path.is_file():
        return jsonify({"error": "Requested audio file was not found or has expired."}), 404

    is_download = request.args.get("download") == "1"
    clean_stem = re.sub(r"__[a-f0-9]{8}$", "", target_path.stem)
    download_name = f"{clean_stem}.{ext}"

    if not is_download:
        return send_from_directory(
            DOWNLOAD_DIR,
            target_path.name,
            as_attachment=False,
            download_name=download_name,
        )

    file_size = target_path.stat().st_size
    mimetype = mimetypes.guess_type(download_name)[0] or "application/octet-stream"

    def stream_and_cleanup():
        try:
            with open(target_path, "rb") as audio_file:
                while chunk := audio_file.read(64 * 1024):
                    yield chunk
        finally:
            try:
                target_path.unlink(missing_ok=True)
            except OSError:
                pass

    response = Response(stream_and_cleanup(), mimetype=mimetype)
    response.headers["Content-Length"] = str(file_size)
    response.headers.set("Content-Disposition", "attachment", filename=download_name)
    return response


if __name__ == "__main__":
    app.run(debug=False, host="127.0.0.1", port=5000)

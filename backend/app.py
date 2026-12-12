import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from itertools import islice
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yt_dlp
from flask import Flask, Response, jsonify, render_template, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
if os.environ.get("VERCEL") == "1":
    DOWNLOAD_DIR = Path(tempfile.gettempdir()) / "tunefetch-downloads"
else:
    DOWNLOAD_DIR = PROJECT_DIR / "downloads"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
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
PLAYLIST_BATCH_SIZE = 100
FFMPEG_TIMEOUT_SECONDS = 180
FILE_TTL_SECONDS = 15 * 60  # Clean up un-downloaded previews after 15 minutes
FRONTEND_ORIGIN = "https://splendid-cucurucho-bf0eaf.netlify.app"

app = Flask(
    __name__,
    template_folder=str(PROJECT_DIR / "frontend" / "templates"),
    static_folder=str(PROJECT_DIR / "frontend" / "static"),
)


@app.after_request
def add_cors_headers(response: Response) -> Response:
    """Allow browser clients on other origins to call this public API."""
    if request.headers.get("Origin") == FRONTEND_ORIGIN:
        response.headers["Access-Control-Allow-Origin"] = FRONTEND_ORIGIN
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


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

    try:
        has_port = parsed.port is not None
    except ValueError as exc:
        raise ValueError("Invalid URL format.") from exc

    if parsed.username or parsed.password or has_port:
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


def validate_youtube_playlist_url(raw_url: str) -> str:
    """Validate a YouTube playlist URL and return its canonical URL."""
    if not isinstance(raw_url, str):
        raise ValueError("Please provide a valid YouTube playlist URL.")

    url = raw_url.strip()
    if not url or len(url) > MAX_URL_LENGTH:
        raise ValueError("Please provide a valid YouTube playlist URL.")

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("URL must start with http:// or https://.")

    try:
        has_port = parsed.port is not None
    except ValueError as exc:
        raise ValueError("Invalid URL format.") from exc

    if parsed.username or parsed.password or has_port:
        raise ValueError("Invalid URL format.")

    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise ValueError("Only YouTube URLs are supported.")

    query_params = parse_qs(parsed.query)
    playlist_id = query_params.get("list", [""])[0]
    if parsed.path != "/playlist" or not PLAYLIST_ID_RE.fullmatch(playlist_id):
        raise ValueError("Could not find a valid YouTube playlist ID in that URL.")

    return f"https://www.youtube.com/playlist?list={playlist_id}"


def validate_youtube_url_kind(raw_url: str) -> tuple[str, str]:
    """Validate a video or playlist URL and return its type and canonical URL."""
    if isinstance(raw_url, str):
        parsed = urlparse(raw_url.strip())
        query_params = parse_qs(parsed.query)
        if parsed.path == "/playlist" or (
            parsed.path == "/watch"
            and not query_params.get("v")
            and query_params.get("list")
        ):
            return "playlist", validate_youtube_playlist_url(raw_url)

    return "video", validate_youtube_url(raw_url)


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
    if "playlist" in message and (
        "does not exist" in message or "not found" in message
    ):
        return (
            "This playlist could not be found. Check that the URL is complete "
            "and the playlist is public."
        )
    if "private video" in message:
        return "This video is private and cannot be accessed."
    if "private playlist" in message:
        return "This playlist is private and cannot be accessed."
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


def fetch_playlist_info(canonical_url: str, playlist_start: int = 1) -> dict:
    """Retrieve one playlist batch and detect whether another batch follows."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": False,
        "playliststart": playlist_start,
        "playlistend": playlist_start + PLAYLIST_BATCH_SIZE,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "allowed_extractors": ["youtube", "youtube:tab"],
        "socket_timeout": 20,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(canonical_url, download=False)

    if not info or info.get("_type") not in {"playlist", "multi_video"}:
        raise ValueError("No playlist information was found for this URL.")

    extracted_entries = list(
        islice(info.get("entries") or [], PLAYLIST_BATCH_SIZE + 1)
    )
    info["has_more_entries"] = len(extracted_entries) > PLAYLIST_BATCH_SIZE
    entries = extracted_entries[:PLAYLIST_BATCH_SIZE]
    if not entries and playlist_start == 1:
        raise ValueError("This playlist does not contain any accessible videos.")

    info["entries"] = entries
    return info


def playlist_entry_url(entry: dict | None) -> str | None:
    """Return a validated canonical video URL for a playlist entry."""
    if not entry:
        return None

    video_id = entry.get("id")
    if isinstance(video_id, str) and YOUTUBE_ID_RE.fullmatch(video_id):
        return f"https://www.youtube.com/watch?v={video_id}"

    candidate = entry.get("webpage_url") or entry.get("url")
    if not isinstance(candidate, str):
        return None
    try:
        return validate_youtube_url(candidate)
    except ValueError:
        return None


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

    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        bundled_ffmpeg = Path(get_ffmpeg_exe())
        if bundled_ffmpeg.is_file():
            return str(bundled_ffmpeg)
    except (ImportError, OSError, RuntimeError):
        pass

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
        raise RuntimeError("FFmpeg is unavailable. Ensure imageio-ffmpeg is installed and redeploy the app.")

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


def process_track(
    canonical_url: str,
    info: dict,
    audio_format: str,
    quality: str,
    download_name_prefix: str = "",
) -> dict:
    """Download and convert one validated video into a uniquely named file."""
    clean_title = sanitize_filename(info.get("title") or "audio")
    download_stem = f"{download_name_prefix}{clean_title}"
    unique_token = uuid.uuid4().hex[:8]
    stored_filename = f"{download_stem}__{unique_token}.{audio_format}"
    download_name = f"{download_stem}.{audio_format}"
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
                path
                for path in Path(tmp_dir).iterdir()
                if path.is_file() and not path.name.endswith(".part")
            ]
            if not downloaded_files:
                raise RuntimeError("No audio file was downloaded.")

            source_path = downloaded_files[0]
            if source_path.stat().st_size > MAX_SOURCE_FILESIZE:
                raise ValueError("The source audio exceeds the 100 MB size limit.")

            convert_audio_with_ffmpeg(source_path, output_path, audio_format, quality)
    except Exception:
        output_path.unlink(missing_ok=True)
        raise

    return {
        "filename": stored_filename,
        "download_name": download_name,
        "download_url": f"/download/{stored_filename}?download=1",
    }


@app.route("/")
def index():
    """Render the TuneFetch home page."""
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    """Validate the submitted YouTube URL and return video metadata."""
    cleanup_expired_files()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object."}), 400
    raw_url = payload.get("url", "")

    try:
        url_type, canonical_url = validate_youtube_url_kind(raw_url)
        if url_type == "playlist":
            info = fetch_playlist_info(canonical_url)
            return jsonify(
                {
                    "type": "playlist",
                    "normalized_url": canonical_url,
                    "title": info.get("title") or "Untitled Playlist",
                    "channel": info.get("channel") or info.get("uploader") or "",
                    "entry_count": len(info["entries"]),
                    "playlist_batch_size": PLAYLIST_BATCH_SIZE,
                    "has_more_entries": info["has_more_entries"],
                    "supported_formats": ["mp3", "m4a", "wav"],
                    "supported_qualities": ["128", "192", "256", "320"],
                }
            )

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
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object."}), 400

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
                    "error": "FFmpeg is unavailable. Ensure imageio-ffmpeg is installed and redeploy the app."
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

    try:
        result = process_track(canonical_url, info, audio_format, quality)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except yt_dlp.utils.DownloadError as exc:
        return jsonify({"error": map_ytdlp_error(exc)}), 422
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Audio conversion timed out. Please try a shorter video."}), 504
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500
    except Exception:
        return jsonify({"error": "An unexpected error occurred while processing the audio."}), 500

    return jsonify(
        {
            "message": f"Audio ready in {audio_format.upper()} format.",
            "filename": result["filename"],
            "download_name": result["download_name"],
            "preview_url": f"/download/{result['filename']}",
            "download_url": result["download_url"],
        }
    )


@app.route("/process-playlist", methods=["POST"])
def process_playlist():
    """Download and convert accessible playlist videos in batches."""
    cleanup_expired_files()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object."}), 400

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
                    "error": "FFmpeg is unavailable. Ensure imageio-ffmpeg is installed and redeploy the app."
                }
            ),
            503,
        )

    try:
        canonical_url = validate_youtube_playlist_url(raw_url)
        info = fetch_playlist_info(canonical_url)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except yt_dlp.utils.DownloadError as exc:
        return jsonify({"error": map_ytdlp_error(exc)}), 422
    except Exception:
        return jsonify({"error": "Failed to validate the playlist before processing."}), 500

    tracks = []
    failures = []
    total_entries = 0
    track_number = 0
    playlist_start = 1
    batch_info = info
    while True:
        batch_entries = batch_info["entries"]
        total_entries += len(batch_entries)
        for entry in batch_entries:
            track_number += 1
            entry_data = entry if isinstance(entry, dict) else {}
            entry_title = sanitize_filename(
                entry_data.get("title") or f"Track {track_number:02d}"
            )
            canonical_video_url = playlist_entry_url(entry_data)
            if not canonical_video_url:
                failures.append(
                    {
                        "title": entry_title,
                        "error": "This playlist entry is unavailable.",
                    }
                )
                continue

            try:
                video_info = fetch_video_info(canonical_video_url)
                tracks.append(
                    process_track(
                        canonical_video_url,
                        video_info,
                        audio_format,
                        quality,
                        download_name_prefix=f"{track_number:02d} - ",
                    )
                )
            except ValueError as exc:
                failures.append({"title": entry_title, "error": str(exc)})
            except yt_dlp.utils.DownloadError as exc:
                failures.append(
                    {"title": entry_title, "error": map_ytdlp_error(exc)}
                )
            except subprocess.TimeoutExpired:
                failures.append(
                    {"title": entry_title, "error": "Audio conversion timed out."}
                )
            except Exception:
                app.logger.exception(
                    "Unexpected error processing playlist track %s", track_number
                )
                failures.append(
                    {"title": entry_title, "error": "This track could not be processed."}
                )

        if not batch_info.get("has_more_entries", False):
            break

        playlist_start += PLAYLIST_BATCH_SIZE
        try:
            batch_info = fetch_playlist_info(
                canonical_url, playlist_start=playlist_start
            )
        except ValueError as exc:
            failures.append(
                {
                    "title": f"Playlist batch starting at entry {playlist_start}",
                    "error": str(exc),
                }
            )
            break
        except yt_dlp.utils.DownloadError as exc:
            failures.append(
                {
                    "title": f"Playlist batch starting at entry {playlist_start}",
                    "error": map_ytdlp_error(exc),
                }
            )
            break
        except Exception:
            app.logger.exception(
                "Unexpected error retrieving playlist batch starting at entry %s",
                playlist_start,
            )
            failures.append(
                {
                    "title": f"Playlist batch starting at entry {playlist_start}",
                    "error": "This playlist batch could not be retrieved.",
                }
            )
            break

    if not tracks:
        return (
            jsonify(
                {
                    "error": "No tracks could be processed from this playlist.",
                    "failed": failures,
                }
            ),
            422,
        )

    message = (
        f"Processed {len(tracks)} of {total_entries} playlist tracks "
        f"in batches of up to {PLAYLIST_BATCH_SIZE}."
    )

    return jsonify(
        {
            "message": message,
            "playlist_title": info.get("title") or "Untitled Playlist",
            "tracks": tracks,
            "failed": failures,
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

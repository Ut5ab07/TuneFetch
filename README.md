# TuneFetch — Simple Audio Downloader

TuneFetch is a lightweight web application built with Python, Flask, HTML, CSS, JavaScript, `yt-dlp`, and FFmpeg. It lets you analyze a YouTube video or playlist URL (for content you own or have permission to download), choose an audio format and quality, preview a converted track, and download it. Playlist tracks are processed together and offered as individual downloads.

## Project Structure

```text
TuneFetch/
+-- backend/
|   +-- __init__.py
|   +-- app.py
|   +-- requirements.txt
|   +-- tests/
|       +-- test_playlist_support.py
+-- frontend/
|   +-- static/
|   |   +-- script.js
|   |   +-- style.css
|   +-- templates/
|       +-- index.html
+-- downloads/
+-- .vscode/
+-- README.md
+-- venv/
```

## Prerequisites

- Python 3.10+
- **FFmpeg** installed separately and available on your system `PATH`
  - Verify with:
    ```bash
    ffmpeg -version
    ```
  - On Windows, you can install FFmpeg via `winget install Gyan.FFmpeg` (then restart your terminal) or download a release build and add its `bin` folder to your system `PATH`.

## Setup Instructions

**Step 1: Create and enter the project folder**

```bash
mkdir TuneFetch
cd TuneFetch
```

**Step 2: Create virtual environment**

```bash
python -m venv venv
```

**Step 3: Activate virtual environment on Windows**

```bash
venv\Scripts\activate
```

**Step 4: Install dependencies**

```bash
pip install -r backend/requirements.txt
```

**Step 5: Verify installation**

```bash
python -c "import flask, yt_dlp; print('Setup successful')"
```

## Running the Application

Ensure the virtual environment is activated, then run:

```bash
python backend/app.py
```

Open your browser and visit:

```text
http://127.0.0.1:5000
```

## Security & Limits

- Only processes YouTube video and playlist URLs (`youtube.com`, `youtu.be`, `music.youtube.com`).
- Playlist entries are fetched and processed sequentially in batches of up to 100 until the playlist is complete. Each track excludes live streams, enforces a 30-minute duration limit, and caps source downloads at 100 MB.
- Sanitizes output filenames and prevents directory traversal on `/download/<filename>`.
- Deletes intermediate temporary files immediately and removes processed files after download (with automatic expiry for un-downloaded previews).
- Intended strictly for content you own or have permission to download.

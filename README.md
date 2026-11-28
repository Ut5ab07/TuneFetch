# TuneFetch — Simple Audio Downloader

TuneFetch is a lightweight web application built with Python, Flask, HTML, CSS, JavaScript, `yt-dlp`, and FFmpeg. It lets you analyze a YouTube video URL (for content you own or have permission to download), choose an audio format and quality, preview the converted track, and download it.

## Project Structure

```text
TuneFetch/
│
├── app.py
├── requirements.txt
├── README.md
│
├── templates/
│   └── index.html
│
├── static/
│   ├── style.css
│   └── script.js
│
└── downloads/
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
pip install -r requirements.txt
```

**Step 5: Verify installation**

```bash
python -c "import flask, yt_dlp; print('Setup successful')"
```

## Running the Application

Ensure the virtual environment is activated, then run:

```bash
python app.py
```

Open your browser and visit:

```text
http://127.0.0.1:5000
```

## Security & Limits

- Only processes YouTube video URLs (`youtube.com`, `youtu.be`, `music.youtube.com`).
- Restricts downloads to single videos (`noplaylist=True`), excludes live streams, enforces a 30-minute duration limit, and caps source downloads at 100 MB.
- Sanitizes output filenames and prevents directory traversal on `/download/<filename>`.
- Deletes intermediate temporary files immediately and removes processed files after download (with automatic expiry for un-downloaded previews).
- Intended strictly for content you own or have permission to download.

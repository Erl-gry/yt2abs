# YouTube to Audiobook — Web Interface

A self-hosted web application that converts YouTube videos and playlists into
chapterized `.m4b` audiobook files, ready to be imported into
[Audiobookshelf](https://www.audiobookshelf.org/).

---

## Table of Contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Running the application](#running-the-application)
- [Running as a systemd service](#running-as-a-systemd-service)
- [Usage](#usage)
  - [URL input](#url-input)
  - [Metadata](#metadata)
  - [Chapters](#chapters)
  - [Audiobookshelf integration](#audiobookshelf-integration)
  - [YouTube authentication](#youtube-authentication)
  - [Output folder](#output-folder)
- [Audiobookshelf setup](#audiobookshelf-setup)
- [Log file](#log-file)
- [Troubleshooting](#troubleshooting)

---

## How it works

The application provides a browser-based interface for a three-stage audio
pipeline:

**Stage 1 — Download**
yt-dlp fetches the highest-quality audio stream available for a given YouTube
URL. Single videos, playlists, and channel URLs are all supported. The video
thumbnail is downloaded separately and used as cover art.

**Stage 2 — Encoding**
FFmpeg re-encodes the downloaded audio to AAC at an adaptive bitrate that
matches the source quality without upsampling. The number of CPU threads used
by FFmpeg is capped to leave headroom for other services running on the same
machine, such as Audiobookshelf.

**Stage 3 — Muxing**
FFmpeg combines the encoded audio, cover image, chapter markers, and all
metadata tags into a single `.m4b` container file. Chapter markers are read
from YouTube's own chapter data, can be entered manually, or omitted entirely.
The output file is written directly to a configurable server-side folder,
making it immediately available to Audiobookshelf without any manual file
transfer.

Progress for each stage is streamed to the browser in real time. If the
browser tab goes to sleep or the connection is interrupted, the frontend
automatically reconnects and resumes showing the current job status when the
page becomes active again.

---

## Requirements

The following software must be installed on the server before setting up the
application.

**System packages**

- Python 3.8 or newer
- FFmpeg 4.0 or newer (includes ffprobe)
- Node.js 18 or newer (required by yt-dlp for YouTube format decryption)
- Git

On Ubuntu or Debian:

```bash
sudo apt update
sudo apt install ffmpeg python3 python3-venv git nodejs
```

On macOS with Homebrew:

```bash
brew install ffmpeg python node
```

**Python packages** (installed automatically during setup)

- flask
- yt-dlp
- Pillow
- pandas

---

## Installation

Clone the repository and set up a Python virtual environment.

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/youtube-audiobook-web.git
cd youtube-audiobook-web

# Create and activate a virtual environment
python3 -m venv venv
source venv/bin/activate  # on Windows: venv\Scripts\activate

# Install Python dependencies
pip install -r requirements.txt
```

---

## Running the application

Start the Flask development server from inside the project directory with the
virtual environment active.

```bash
cd youtube-audiobook-web
source venv/bin/activate
python app.py
```

The terminal will show the FFmpeg path, active encoder, and log file location.
Open a browser and navigate to `http://localhost:5000`. To access the
interface from another device on the same network, use the server's IP address
instead of localhost.

---

## Running as a systemd service

To keep the application running permanently in the background, create a
systemd service unit.

```bash
sudo nano /etc/systemd/system/audiobook-web.service
```

Paste the following content, replacing `YOUR_USER` and the path if needed:

```ini
[Unit]
Description=YouTube to Audiobook Web Interface
After=network.target

[Service]
Type=simple
User=YOUR_USER
WorkingDirectory=/opt/youtube-audiobook-web
ExecStart=/opt/youtube-audiobook-web/venv/bin/python app.py
Restart=on-failure
RestartSec=10
StandardOutput=append:/opt/youtube-audiobook-web/audiobook.log
StandardError=append:/opt/youtube-audiobook-web/audiobook.log

[Install]
WantedBy=multi-user.target
```

Enable and start the service:

```bash
sudo systemctl daemon-reload
sudo systemctl enable audiobook-web
sudo systemctl start audiobook-web
sudo systemctl status audiobook-web
```

After updating `app.py` or `templates/index.html`, apply the changes with:

```bash
sudo systemctl restart audiobook-web
```

---

## Usage

### URL input

Paste a YouTube URL into the URL field and click **Check** (or press Enter).
The application fetches the video title, duration, and thumbnail from YouTube
and pre-fills the metadata fields.

Supported URL types:

- Single video: `https://www.youtube.com/watch?v=VIDEO_ID`
- Playlist: `https://www.youtube.com/playlist?list=PLAYLIST_ID`
- Short URL: `https://youtu.be/VIDEO_ID`

When a playlist URL is detected, a list view appears showing all videos with
individual fields for title, author, and series. Each row can be enabled or
disabled with its checkbox. The title, author, and series fields are editable
inline. Author and series fields provide autocomplete suggestions loaded from
Audiobookshelf if the integration is configured. If the suggestions dont appear,
simply press a letter of the word you know and the filtered list will show up.

### Metadata

The metadata section provides the following fields:

| Field | Description |
|---|---|
| Title | Audiobook title. Pre-filled from the YouTube video title. |
| Author | Author or creator. Supports autocomplete from Audiobookshelf. |
| Year | Publication year. Pre-filled from the video upload date. |
| Genre | Genre tag embedded in the file. Defaults to Audiobook. |
| Category | Stored as the subtitle tag in the output file. |
| Narrator | Narrator name. Supports autocomplete from Audiobookshelf. |
| Series | Series name, optionally followed by a sequence number using the format `Series Name #3`. Supports autocomplete from Audiobookshelf. |

In playlist mode, the title, author, and series fields are available per video
in the list. Genre, category, and narrator are shared across all videos in the
playlist.

### Chapters

Three chapter modes are available:

**YouTube** — Chapter markers defined in the YouTube video description are
read automatically and embedded into the output file. This is the default
mode. If the video has no chapter markers, the file is created without
chapters.

**Custom** — Enter timestamps manually using the format `HH:MM:SS - Title`,
one entry per line. The order of entries does not matter; they are sorted
automatically.

**None** — The output file is created as a single track with no chapter
navigation.

### Audiobookshelf integration

The application can connect to a local Audiobookshelf instance to populate
the author, narrator, genre, series, and category fields with suggestions
from your existing library.

To configure the integration, open the **Audiobookshelf-Integration** section
and enter:

- **URL** — The address of your Audiobookshelf instance, for example
  `http://localhost:13378`.
- **API Token** — Found in Audiobookshelf under Settings → Users → select
  your user → API Token.

Click **Connect** to test the connection and load library data.
Suggestions from all configured libraries are merged automatically. The
indicator next to each metadata field shows how many entries are available.

Library data is cached for 10 minutes. Click **Reload** to force a refresh.

### YouTube authentication

Some videos require the user to be signed in to download. To provide
authentication, export your browser cookies from a session where you are
logged in to YouTube, then paste the full contents of the exported file into
the **YouTube-Auth** section and click **Save**.

To export cookies, install the browser extension **Get cookies.txt LOCALLY**
for Firefox or Chrome, log in to youtube.com, click the extension icon, and
export as cookies.txt. The application validates that the pasted content
contains YouTube cookie entries before saving.

### Output folder

Click **Change** next to the output path to open the server-side directory
browser. Navigate to the target folder, optionally create a new subfolder
using the input field, and click **Ok** to confirm. The selected path
is saved to `config.json` and used for all subsequent conversions.

The most convenient setup is to point the output folder directly at a folder
that Audiobookshelf monitors as a library. New audiobooks then appear in
Audiobookshelf automatically after the next library scan.

---

## Audiobookshelf setup

To make converted files immediately available in Audiobookshelf, add the
output folder as a library folder in Audiobookshelf under
**Settings → Libraries → select library → Edit → Folders**.

The `.m4b` files produced by this application embed the following tags that
Audiobookshelf reads directly:

- Title and album (book title)
- Artist and album artist (author)
- Composer (narrator)
- Genre
- Date (year)
- Grouping (series name and sequence, e.g. `Foo Bar #3`)
- Subtitle (category)
- Chapter markers with titles
- Embedded cover art
- faststart flag for immediate streaming

---

## Log file

The application writes a rotating log file to `audiobook.log` in the project
directory. The file rotates at 5 MB and keeps three backups, so the total
disk usage stays under 20 MB.

To follow the log in real time:

```bash
tail -f /opt/youtube-audiobook-web/audiobook.log
```

To search for errors or warnings:

```bash
grep "ERROR\|WARNING\|TIMEOUT" /opt/youtube-audiobook-web/audiobook.log
```

---

## Troubleshooting

**FFmpeg not found**
Verify that FFmpeg is installed and on the system PATH by running
`ffmpeg -version`. If the command is not found, install FFmpeg using the
package manager for your operating system.

**Format not available**
This usually means yt-dlp is outdated. Update it with:

```bash
source venv/bin/activate
pip install --upgrade yt-dlp
```

**Bot detection error from YouTube**
YouTube is blocking the download request. Configure YouTube cookies in the
application under the YouTube-Auth section. If cookies are
already configured, they may have expired and need to be exported again from
the browser.

**Node.js warning from yt-dlp**
If yt-dlp prints a warning about no JavaScript runtime being available,
install Node.js. Without Node.js, yt-dlp falls back to a limited API mode
that may not expose all available audio formats.

```bash
sudo apt install nodejs
```

**Audiobookshelf dropdown fields are empty**
The Audiobookshelf library has not been scanned yet. Open Audiobookshelf,
go to Settings → Libraries, select the library, and start a scan. Dropdown
data is only available after at least one scan has completed.

**Application freezes during a long playlist**
The conversion of each video in a playlist runs sequentially. If a video
fails, it is skipped and the log shows which video was affected and why. If
the entire process stops responding, check the log for a timeout message.
FFmpeg encoding is limited to a maximum of four threads to avoid saturating
the server CPU and affecting other services.

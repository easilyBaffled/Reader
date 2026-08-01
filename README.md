# AudibleWeb

Turn URLs, files, and text into podcast episodes — published to a personal RSS feed you subscribe to in any podcast app.

## What it does

1. Submit a URL, PDF, text, or markdown
2. Extracts and cleans the content
3. Converts to speech via Kokoro TTS (with voice blending)
4. Publishes MP3 + RSS feed to GitHub Pages
5. Listen in your podcast app

## Quick Start

```bash
uv sync
cp .env.example .env  # add your GitHub PAT, optional LLM/Jina keys
uv run audibleweb
```

Open http://localhost:5000

On startup AudibleWeb also prints a LAN URL (e.g. `http://192.168.1.42:5000`) and,
on macOS, a friendlier `http://<hostname>.local:5000` address — either works from
any device on the same WiFi. To set a memorable hostname (e.g. `reader.local`
instead of your Mac's default name), run:

```bash
./scripts/set-hostname.sh reader
```

## Requirements

- Python 3.12+
- FFmpeg
- Kokoro TTS server (or any OpenAI-compatible TTS API)

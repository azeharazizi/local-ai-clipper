# LOCAL AI CLIPPER 🎬⚡

> **AI-Powered Viral Short-Form Video Clipper** optimized specifically for **Apple Silicon Macs (MacBook Air M1 2020+, macOS)**.

Transform YouTube streams, podcasts, and live trading sessions into high-engagement short-form videos (TikTok, Instagram Reels, YouTube Shorts) ranked by an objective **Viral Score (0–100)**.

---

## 1. Prerequisites

Before installing, ensure your macOS machine has the following tools installed:

- **macOS Apple Silicon (M1 / M2 / M3 / M4)**
- **Python 3.11+ or 3.12** (`python3 --version`)
- **Node.js 20+** and **npm** (`node -v`, `npm -v`)
- **FFmpeg with VideoToolbox support** (`brew install ffmpeg`)
- **Apple Silicon Metal Acceleration** (built into macOS)

Verify FFmpeg VideoToolbox hardware acceleration:
```bash
ffmpeg -encoders 2>&1 | grep -i videotoolbox
# Expected output includes: h264_videotoolbox
```

---

## 2. Installation

Clone or enter the project directory:

```bash
cd "/Users/azhar/Documents/AI CLIPPER"
```

Run the automated setup script:

```bash
./scripts/setup.sh
# or: npm run setup
```

This script will automatically:
1. Initialize the Python virtual environment (`venv`).
2. Install Apple Silicon native dependencies: `mlx-whisper`, `torch`, `mediapipe`, `opencv`, `fastapi`, `google-genai`, `yt-dlp`.
3. Install frontend dependencies: Next.js, React, Remotion, Lucide.
4. Prepare local `.env` and SQLite database directories.

---

## 3. Environment Variables

Configuration is loaded from `.env` in the root directory:

```env
# Google Gemini API Configuration (Cloud AI Viral Scoring)
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash

# Backend Configuration
HOST=127.0.0.1
PORT=8000
STORAGE_DIR=./storage
DATABASE_URL=sqlite+aiosqlite:///./storage/ai_clipper.db

# Apple Silicon VideoToolbox Export Acceleration
USE_VIDEOTOOLBOX=true
```

> **Security Note:** The API key is stored strictly on your local backend and is **never** exposed to frontend JavaScript code, logs, or Git commits.

---

## 4. Gemini API Setup

1. Obtain a free API key from [Google AI Studio](https://aistudio.google.com/).
2. Set the key using either:
   - **Option A (.env)**: Edit `.env` and set `GEMINI_API_KEY=AIzaSy...`.
   - **Option B (Settings UI)**: Click the **Settings** button in the web interface, enter your key, and click **Test Connection** & **Save**.

Gemini is required for viral analysis. If Gemini is busy the app retries with exponential backoff and then tries the Gemini fallback models (`GEMINI_FALLBACK_MODELS`); if it still fails the project is marked failed with a clear error and can be retried without re-downloading or re-transcribing. No placeholder clips are ever generated.

---

## 5. Development

To run the development servers (FastAPI backend + Next.js web with hot-reloading):

```bash
./scripts/dev.sh
# or: npm run dev
```

- **Frontend UI:** [http://localhost:3000](http://localhost:3000)
- **Backend API Docs:** [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- **API Healthcheck:** [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)

---

## 6. Production Build

Build the production bundle of the Next.js application:

```bash
./scripts/build.sh
# or: npm run build
```

---

## 7. Production Start

Launch the application in full production mode:

```bash
./scripts/start.sh
# or: npm run start
```

This runs:
- Production FastAPI Uvicorn server with a single worker (one heavy job at a time) on `http://127.0.0.1:8000`.
- Production Next.js server on `http://localhost:3000`.

---

## 8. Troubleshooting

### 1. `mlx-whisper` fails to load or transcribe
- Ensure you are on an Apple Silicon Mac (`uname -m` outputs `arm64`).
- MLX uses Apple's Metal framework; ensure macOS is 13.0 (Ventura) or newer.

### 2. FFmpeg VideoToolbox error
- Check that your FFmpeg is installed via Homebrew: `brew install ffmpeg`.
- Verify with `ffmpeg -encoders | grep h264_videotoolbox`. If unavailable, set `USE_VIDEOTOOLBOX=false` in `.env` to fall back to software encoding (`libx264`).

### 3. YouTube Download Errors
- Update `yt-dlp` to the latest version:
  ```bash
  ./venv/bin/pip install --upgrade yt-dlp
  ```

### 4. Malformed AI Output or Rate Limits
- The backend features automatic JSON repair, schema enforcement with Pydantic, and automatic response caching. If rate limits occur, the UI displays clear, friendly error messages.

---

## Architecture Highlights

```
ai-clipper/
├── apps/
│   ├── web/                     # Next.js 16 + Remotion player + Glassmorphism UI
│   └── api/                     # FastAPI backend + SQLite DB + SSE real-time events
├── core/
│   ├── transcription/           # Apple Silicon mlx-whisper (local offline transcribing)
│   ├── ai/                      # AIProvider abstraction & GeminiProvider
│   ├── viral/                   # Live trade heuristics, prompts, negative scoring
│   ├── face_tracking/           # Anti-jitter face tracker & clip buffer processing
│   ├── cropping/                # Smart crop 9:16 / 1:1 / 16:9 + manual reframe
│   ├── captions/                # Word-level sync (2-4 words/line) + styling presets
│   └── rendering/               # FFmpeg Apple Silicon VideoToolbox exporter
├── storage/                     # Local-first media & SQLite storage
├── scripts/                     # setup.sh, dev.sh, build.sh, start.sh
└── .env.example
```

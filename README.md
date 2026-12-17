# ✂️ Clipper: AI viral clips from YouTube videos and live streams (local)

Paste a YouTube link and get short 9:16 clips with burned-in captions. The AI makes sure each clip
**makes sense on its own**. Paste a **live stream** link and clip moments while it is still live.
Everything runs on your Mac. No cloud, no API costs.

## Quick start

```bash
# one-time setup
brew install ollama ffmpeg uv node
ollama serve &                 # or let scripts/dev.sh start it
ollama pull qwen3:14b          # ~9 GB local LLM
cd backend && uv sync && cd ..
cd frontend && npm install && cd ..
cp .env.example .env           # defaults are fine

# run (API :8765, worker, live recorder, web app :3000)
./scripts/dev.sh
```

Then open http://localhost:3000 (if another app already uses port 3000, the script picks the next free
port and prints it). The first video also downloads the Whisper speech model (~1.6 GB).

**Only part of a video:** tick *Only part of the video* under the link box and enter From / To (e.g. `0:00:00` to
`2:00:00`, or use *First 1/2/3 h*). Clipper downloads the whole video (YouTube serves full downloads ~40x faster
than sections), cuts out that part on a keyframe, deletes the rest, and only transcribes and searches that part.
Clip times and "Open in source" links refer to the original video. The length limit
(`CLIPPER_MAX_VIDEO_MINUTES`, default 180) applies to the part, so a 10-hour video works if you pick up to 3 hours.

## Live streams

Paste a live stream link (`youtube.com/watch?v=…` of a live video, or a channel's `youtube.com/@name/live`).
Clipper records the stream to disk, transcribes it as it goes (about 15–20 s behind), and watches the chat.

- **✂️ Clip that!** (or press **C**): clips the last 30/60/90/120 s. The AI picks clean start and end points
  around that moment. A clip is usually ready about 30 s after you press the button.
- **AI auto-clips**: every ~3 minutes of stream, the AI looks at the newest stretch of transcript (plus chat
  bursts and loud moments as hints) and adds clips that pass the same "makes sense on its own" review.
- **Stop recording** when you are done, or it stops by itself when the stream ends. Afterwards,
  **Find the best clips in the full recording** runs the normal video pipeline over the whole recording.
- If the app restarts mid-stream, recording resumes automatically. The seconds it was offline are skipped.

## Post to YouTube

Open **Post to YouTube** in the header. Paste an Instagram Reel or YouTube Short link (or press
**Upload to YouTube** on any clip). Clipper then:
1. downloads the video,
2. transcribes it,
3. has the AI write a title, description (with hashtags) and tags,
4. waits for you to review and edit them,
5. uploads the video to your channel when you press **Upload to YouTube**.

**Scheduling:** under *When to publish*, pick **Now**, one of the suggested free slots, or any date and time, then
press **Schedule on YouTube**. The video uploads right away as Private, and YouTube itself makes it Public at that
time, so your Mac can be off. Set the daily slot times with `CLIPPER_SCHEDULE_TIMES` (default `09:00,13:00,18:00`,
your Mac's time). After the time passes, Clipper checks that the video really went public. To change the time
after scheduling, use YouTube Studio.

**One-time setup**
1. [Google Cloud Console](https://console.cloud.google.com/): create a project, then enable **YouTube Data API v3**.
2. Set up the **OAuth consent screen**: choose External, leave it in **Testing**, and add your Gmail under **Test users**.
3. Go to **Credentials**, choose **Create OAuth client ID** and pick **Desktop app**. Download the JSON and save it as
   `data/youtube/client_secret.json`.
4. Add an AI key to `.env` for better titles. Restart Clipper after changing `.env`.
   - Gemini (can also look at frames from the video): `CLIPPER_META_LLM=gemini` and `GEMINI_API_KEY=...`
   - Groq: `CLIPPER_META_LLM=groq` and `GROQ_API_KEY=...`
   - Without a key, the local Ollama model writes them.
5. On the Post page, press **Connect YouTube**. Google warns that the app is unverified; click
   *Advanced → Go to … (unsafe) → Allow*. It's your own app. Google asks you to do this again every 7 days
   while the app is in Testing.

**Good to know**
- **Videos kept private:** YouTube keeps videos uploaded from API projects that haven't passed its free
  [API compliance audit](https://support.google.com/youtube/contact/yt_api_form) **Private**. Clipper checks each
  upload and tells you if this happened. Apply for the audit to post publicly; it also raises the daily
  upload quota.
- **Instagram:** public reels download without logging in, but often only in low resolution. If Instagram asks
  for a login, Clipper borrows your Chrome login (`CLIPPER_COOKIES_BROWSER`). macOS asks once to allow access to
  Keychain, where Chrome keeps it.
- **Shorts:** a vertical video of 3 minutes or less is posted as a Short. Clipper warns you otherwise.
- **Rights:** only post videos you own or have permission to use. A credit line for the original creator is on by
  default for pasted links.

## Framing (facecam and face tracking)

Each clip is framed automatically, based on where the faces are (Apple Vision face detection, on-device):

- **Gameplay / screen stream with a facecam:** the facecam goes on top and the middle of the screen below,
  with captions on the seam, so the streamer's reactions are always in the clip. The facecam is found
  because it stays in the same place for most of the clip; faces in the game don't.
- **Person talking (podcast, interview, talk):** the 9:16 window follows the face and cuts cleanly when they move.
- **Anything else:** center crop.

Set `CLIPPER_LAYOUT=center` to turn this off. To re-frame clips made before a change:
`cd backend && uv run python -m app.rerender <project_id>` (keeps the same cuts and captions).

## How it works

```
Next.js (:3000) ──proxy──> FastAPI (:8765) ──> SQLite job table ──> worker
publisher (separate process): yt-dlp → mlx-whisper → AI title/description/tags → YouTube Data API upload
live recorder (separate process): ffmpeg HLS → 6 s segments → chunked mlx-whisper → "Clip that" / auto-clips
worker: yt-dlp → mlx-whisper (word timestamps) → sentences/windows
        → LLM proposer → snap to clean boundaries → LLM critic (judges each clip in isolation)
        → rank (critic + virality + YouTube "most replayed" heatmap) → FFmpeg render (9:16 + captions)
```

| Step | File |
|---|---|
| Download + audio extraction | `backend/app/pipeline/ingest.py` |
| Transcription (+ hallucination cleanup) | `backend/app/pipeline/transcribe.py` |
| Sentences and analysis windows | `backend/app/pipeline/segment.py` |
| LLM clip proposals | `backend/app/pipeline/propose.py` |
| Clean cut points (silence, filler trimming) | `backend/app/pipeline/snap.py` |
| LLM critic ("does this make sense alone?") | `backend/app/pipeline/critic.py` |
| Ranking and de-duplication | `backend/app/pipeline/rank.py` |
| 9:16 render with word-by-word captions | `backend/app/pipeline/render.py` |
| Framing: facecam split / face tracking | `backend/app/pipeline/reframe.py` |
| Orchestration and progress | `backend/app/pipeline/run.py` |
| LLM providers (Ollama / Gemini / OpenAI-compatible) | `backend/app/pipeline/llm.py` |
| Live: manager process, one session per stream | `backend/app/live/__main__.py`, `session.py` |
| Live: recorder (HLS → segments, reconnects) | `backend/app/live/capture.py`, `timeline.py` |
| Live: incremental transcription | `backend/app/live/asr.py` |
| Live: chat velocity and loudness signals | `backend/app/live/chat.py` |
| Live: "Clip that" and auto-clips | `backend/app/live/clipper.py` |
| Posting: publisher process, download, AI details, YouTube upload | `backend/app/publish/` |

**Stopping:** a "N running" pill in the header lists everything in progress (clip jobs, live recordings, YouTube posts), each with a **Stop** button, plus **Stop everything**. Project pages and the post editor have their own Stop button too. Each job runs in its own child process, so Stop takes effect immediately, even during a transcription or an encode, and ends any ffmpeg/yt-dlp it started.

Every step caches its result in `data/projects/<id>/`, so **Retry** resumes where it stopped.
**Re-find clips** reruns only the AI steps.

## Configuration (`.env`)

- **Switch LLM:** `CLIPPER_LLM_PROVIDER=gemini` with `GEMINI_API_KEY`, or `openai_compatible` for Groq,
  OpenRouter or LM Studio. See `.env.example`.
- **Stricter or looser clip quality:** `CLIPPER_CRITIC_THRESHOLD` (default 6.5).
- **Clip length:** `CLIPPER_MIN_CLIP_S` and `CLIPPER_MAX_CLIP_S`.
- **Framing:** `CLIPPER_LAYOUT=auto` (default) or `center`.
- **No Apple Silicon:** `CLIPPER_ASR_BACKEND=faster-whisper`, then `uv sync --extra cpu`.

## Tests

```bash
cd backend && uv run pytest
```

## Known limits (planned for Phase 1b/1c)

- Framing doesn't know who is speaking: in a two-person shot it follows the bigger face. A facecam that
  is switched on and off during one clip may give a plain crop for that clip.
- No title overlay or caption style choices, and no transcript-based trim editor yet.
- Live: YouTube only (chat signal is YouTube only too). Recording uses ~2 GB per hour at 1080p and stops
  after `CLIPPER_LIVE_MAX_HOURS` (default 4). Streams that haven't started yet must be pasted again once live.
- Live clips are cut from what Clipper recorded, so they start when you pasted the link (no rewinding into
  the stream's past).
- Only download content you own or have rights to. Downloading from YouTube may violate its Terms of Service.

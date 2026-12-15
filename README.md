<p align="center">
  <img src="assets/logo.png" alt="ClipApp logo" width="84">
</p>

# ClipApp

[![Build Windows installer](https://github.com/kartikksandhu/ClipApp/actions/workflows/build.yml/badge.svg)](https://github.com/kartikksandhu/ClipApp/actions/workflows/build.yml)

**Turn long videos into ready-to-post vertical clips — 100% locally on your PC.**

Paste a YouTube or Kick link (or drop a local video file) and ClipApp finds the best moments, crops them to 9:16, burns in word-by-word captions and an opening hook, and writes YouTube-ready titles, descriptions, and tags.

No accounts, no subscription, no cloud uploads. Your videos never leave your computer.

<p align="center">
  <img src="docs/example-clip.png" alt="Example vertical clip created by ClipApp" width="240"><br>
  <sub>Sample output: 3-second hook banner, active-word captions, emphasis highlights, top progress bar, and blurred 9:16 fill.</sub>
</p>

> **Website:** [kartikksandhu.github.io/ClipApp](https://kartikksandhu.github.io/ClipApp/) · **Version v0.5.2 (Beta)** · Windows 10/11 (64-bit) · Found a bug? Report it in [Issues](../../issues).

---

## Download & Install

1. Go to **[Releases](../../releases/latest)**.
2. Download **`ClipApp-Setup.exe`** and run it (no admin rights needed), **or** download **`ClipApp-portable.zip`**, extract it, and run `ClipApp.exe`.
3. **Windows SmartScreen notice:** Because the app is not code-signed yet, Windows may show *"Windows protected your PC"*. Verify the `SHA256` hash on the release page:
   ```powershell
   Get-FileHash .\ClipApp-portable.zip -Algorithm SHA256
   ```
   Then click **More info → Run anyway**.

---

## First Launch Setup

On your first launch, ClipApp detects your RAM, CPU, GPU, and free disk space and recommends the best local model tier. Models are downloaded once and stored on your PC.

<p align="center">
  <img src="docs/setup.png" alt="ClipApp first-run setup screen" width="760">
</p>

| Tier | Best for | Speech model | Local AI model | Approx. download |
|---|---|---|---|---|
| **Lite** | Older PCs (< 6 GB RAM) | Whisper `tiny` | None (speech + loudness scoring) | ~80 MB |
| **Basic** | Everyday laptops (~8 GB RAM) | Whisper `base` | Qwen 3.5 `2B` | ~1.9 GB |
| **Standard** | 12 GB+ RAM or dedicated GPU | Whisper `small` | Qwen 3.5 `4B` | ~3.9 GB |
| **High** | NVIDIA GPU with 8 GB+ VRAM | Whisper `small` | Qwen 3.5 `9B` | ~7.2 GB |

You can switch tiers anytime in **Settings**. For **Basic** and above, ClipApp uses [Ollama](https://ollama.com) locally (automatically detected or installed during setup).

---

## How to Use ClipApp

### 1. Frame & Configure in Studio

<p align="center">
  <img src="docs/home.png" alt="ClipApp Studio and Live Frame Preview" width="800"><br>
  <sub>Studio workspace with 9:16 framing presets, editing styles, subtitle translation, and live preview.</sub>
</p>

- **Source:** Paste a YouTube/Kick URL, drop a local video file (or click **Browse…**), or paste multiple links / a playlist URL (1 per line) for a **Batch Queue** (up to 10 items per batch with confirmation; auto-upload off by default).
- **Moments & Duration:** Set an optional **Moment Focus** (e.g. `"startup lessons, funny stories"`), request **1–20 clips**, tune min/max length, and adjust **AI Strictness (Min Score)**.
- **Safe Zones Preview:** Toggle **Safe Zones** above the Frame Preview to check that your hook and captions stay clear of YouTube Shorts, TikTok, and Reels UI buttons.

<p align="center">
  <img src="docs/safe-zones.png" alt="Safe Zones overlay on Frame Preview" width="800"><br>
  <sub>Safe Zones overlay showing Top UI, right-side Actions, and bottom Title & Channel Bar margins.</sub>
</p>

- **Remembered preferences:** Your Studio settings are saved automatically between runs.

### 2. Review, Re-edit & Upload Clips

Press **Make Clips** (`Ctrl+Enter` / `Cmd+Enter`) to run the 5-stage pipeline (**Download → Transcribe → Analyze → Pick → Render**). Completed clip folders are saved in `Videos\ClipApp\<video title>\` with each rendered `.mp4`, a matching `.srt` subtitle sidecar (when subtitles are enabled), `clips.json`, and `upload_info.txt`, and are automatically restored in ClipApp if you close and reopen the app.

<p align="center">
  <img src="docs/clips.png" alt="Clips Inspector with AI scores and YouTube metadata" width="800"><br>
  <sub>Clips Inspector: 4-axis AI score breakdown, editable metadata (auto-saved to disk), single-clip Re-editor, and YouTube upload.</sub>
</p>

- **AI Score Breakdown:** Each clip displays its overall AI score plus **Hook**, **Payoff**, **Standalone**, and **Emotion** ratings.
- **Single-Clip Re-editor:** Expand **Edit Trim, Style & Captions (Re-render Clip)** to nudge start/end (`-1s`/`+1s`), change framing/style/color/translation, fix caption text, and re-render just that clip.
- **Direct YouTube Upload (Optional):** Connect your channel once under **Settings → YouTube Account** (with the built-in step-by-step **Desktop app** OAuth guide) to upload or schedule staggered Shorts right from the Clips view.

### 3. Search Transcript & Create Custom Clips

Open the **Transcript** tab to search spoken lines, click any start and end segment, preview the raw audio/video snippet with **Preview Selection**, and render a custom clip from your exact range.

<p align="center">
  <img src="docs/transcript.png" alt="Transcript Search and Custom Clip creation" width="800"><br>
  <sub>Search spoken words, preview the selected range, and create extra manual clips.</sub>
</p>

---

## Framing Layouts & Styles

### 9:16 Layouts
| Layout | Best for |
|---|---|
| **Full Video** (Blurred / Solid Black) | Podcasts, interviews, tutorials, or any landscape video |
| **Facecam** (1/3 + 2/3 Split) | Gaming/reaction streams with a corner webcam |
| **Center Crop** (Full-bleed 9:16) | Talking-head clips with scene-aware **Face Tracking** (YuNet + Haar fallback) |
| **Zoom Focus** (Larger + Blur/Black) | Larger centered framing with top/bottom breathing room |
| **2-Speaker Split** (Opt-in) | Side-by-side podcasts — detects left/right speakers per scene and falls back cleanly on single-speaker or alternating-camera cuts |

### Editing Styles & Audio Polish
- **6 Caption Styles:** `Bold Impact`, `Neon Pill`, `Retention Red`, `Clean Editorial`, `Cinema Warm`, and `Podcast Box`, plus standalone color grades (`Preset`, `None`, `Vivid`, `Cinema`, `B&W`).
- **Smart Captions:** Word-by-word active highlighting, orange keyword/number emphasis, optional dead-air trimming, punch-in zooms, and whoosh SFX.
- **Subtitle Translation (Local Only):** Keep **Original**, translate into **English** via Whisper's built-in translate mode, or translate into **Spanish**, **Hindi** (using bundled `Noto Sans Devanagari`), **Hinglish** (Romanized Hindi + English), **French**, or **Portuguese** via your local Ollama model with per-group caption highlights.
- **Voice & Music Leveling:** Background music automatically ducks under speech via `sidechaincompress` and mixes cleanly with voice loudness leveling.

---

## Settings & Diagnostics

<p align="center">
  <img src="docs/settings.png" alt="ClipApp Settings modal" width="800"><br>
  <sub>Settings: output folder, tier switching, custom Ollama model picker, Force CPU toggle, cache retention, YouTube OAuth, and Diagnostics.</sub>
</p>

- **Custom Local AI & Speech Models:** Switch **Local AI Model (Ollama)** or **Speech Recognition Model (Whisper)** (including `medium` and `large-v3-turbo` for Hindi/Hinglish) independently from **Tier Default** in **Settings**.
- **Fast YouTube Mode (Default On):** Fetches existing YouTube captions first to pick moments in seconds, then downloads only the selected clip sections (`--download-sections`) instead of the entire video. When YouTube captions already contain per-word timestamps, ClipApp reuses them and skips per-clip Whisper alignment unless **Re-align Fast YouTube captions with Whisper** is enabled in Settings.
- **Download Quality:** Choose `720p`, `1080p` (default), `1440p`, or `Best available` in **Settings** without forcing H.264 over sharper VP9/AV1 YouTube streams.
- **GPU Speech Acceleration (NVIDIA):** Optional one-click **Install (~600 MB)** in **Settings → Local Model Tier** downloads CUDA 12 runtime libraries into `%LOCALAPPDATA%\ClipApp\cuda_libs` to run `faster-whisper` on your NVIDIA GPU without bloating the installer.
- **Hardware Encoding:** Automatically probes and uses `h264_nvenc`, `h264_qsv`, or `h264_amf` at 1080×1920 when available (with automatic `libx264` CPU fallback, or toggle **Force CPU encoding**).
- **Redacted Diagnostics:** Click **Diagnostics…** in Settings to inspect a redacted system/log summary (usernames, URL queries, and OAuth secrets stripped) before copying, or open the logs folder directly.

---

## Troubleshooting

| Problem | What to do |
|---|---|
| Windows SmartScreen / antivirus warning | The `.exe` is unsigned. Verify the `SHA256` checksum (`Get-FileHash`), then click **More info → Run anyway**. |
| YouTube says *"Access blocked"* / `Error 403` | In Google Cloud Console, make sure you created a **Desktop app** OAuth client (not Web application) and added your Gmail under **Audience → Test users**. |
| Window is blank | Install the [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/). |
| Slow downloads or link fails | ClipApp keeps `yt-dlp` updated automatically; private, members-only, and live streams are not supported. |
| Something else | Open **Settings → Diagnostics…**, review the redacted report, and paste it into an [Issue](../../issues). |

### Removing Models, Cache & Settings
- **In-app:** Open **Settings** (`Ctrl+,` / `Cmd+,`) → **Delete Models & Reset…**. This removes Whisper models, cache, logs, and settings (and optionally ClipApp's Ollama models) without touching your clips in `Videos\ClipApp`.
- **Manual:** Delete `%LOCALAPPDATA%\ClipApp` (and `%USERPROFILE%\.ollama\models` if you want to remove Ollama models).

---

## Build from Source

Development requires Python 3.10–3.14 plus `ffmpeg` and `yt-dlp` on `PATH` (or in `tools/`):

```powershell
pip install -r requirements-dev.txt
python -m app                      # launch desktop window
python -m app --browser            # launch in your browser
python -m app --cli <link> --tier lite
pytest -q tests
powershell -ExecutionPolicy Bypass -File build\build.ps1
```

---

## Copyright & Licenses

Copyright © 2026 Kartik Sandhu.
ClipApp is licensed under the **GNU General Public License v3.0 (GPL-3.0)**. See [LICENSE](LICENSE) for full terms.

ClipApp bundles or downloads FFmpeg, yt-dlp, faster-whisper, Whisper models, Ollama, Qwen models, Montserrat, and Noto Sans Devanagari under their respective licenses. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

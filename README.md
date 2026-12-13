# ClipApp

**Turn long videos into ready-to-post vertical clips, on your own PC.**
Paste a YouTube or Kick link (or pick a video file) and ClipApp finds the best moments, cuts them to 9:16, adds captions and a hook title, and writes a title, description and tags for each one.

No accounts, no subscription, no cloud. Your videos never leave your computer.

<p align="center">
  <img src="docs/example-clip.png" alt="Example clip made by ClipApp: hook title, highlighted captions, blurred background" width="260"><br>
  <sub>The editing style (demo footage): hook title, word-by-word captions, progress bar, blurred background.</sub>
</p>

> **Status: beta (v0.3).** It works, but it is young. Please report problems in [Issues](../../issues).
> Windows 10/11 (64-bit) only. Looking for the manual Docker + n8n setup? See [the n8n version](https://github.com/kartikksandhu/LClipping).

## Download

1. Go to **[Releases](../../releases/latest)**.
2. Download **`ClipApp-Setup.exe`** and run it. No admin rights needed.
   Prefer no installer? Download **`ClipApp-portable.zip`**, right-click it, choose *Extract All*, and run `ClipApp.exe` from the extracted folder.
3. Windows may show **"Windows protected your PC"** because the app is not code-signed yet. Click **More info → Run anyway**.

## First start

ClipApp checks your PC and picks the models that will run well on it. This download happens once.

<p align="center"><img src="docs/setup.png" alt="First-run setup screen" width="640"></p>

| Level | Best for | Speech model | AI model | Download |
|---|---|---|---|---|
| **Lite** | older or low-memory PCs (under about 6 GB RAM) | Whisper tiny | none (clips chosen from speech and loudness) | ~80 MB |
| **Basic** | everyday laptops (about 8 GB RAM) | Whisper base | Qwen3.5 2B | ~1.9 GB |
| **Standard** | 12 GB+ RAM or a graphics card | Whisper small | Qwen3.5 4B | ~3.9 GB |
| **High** | NVIDIA GPU with 8 GB+ VRAM | Whisper small | Qwen3.5 9B | ~7.2 GB |

You can change the level later in **Settings**. Downloads resume if your connection drops. For Basic and above, ClipApp uses [Ollama](https://ollama.com) to run the AI model. If you already have Ollama it is used as is. If not, ClipApp tries to install it for you (if that fails, install it from ollama.com and press Retry).

## Use it

<p align="center"><img src="docs/home.png" alt="Main screen" width="640"></p>

1. Paste or drop a video link, press **Browse…** to pick a local file, or paste multiple links (one per line) / a playlist URL to run a batch queue (capped at 10 items with confirmation; auto-upload off by default).
2. Optional: describe the **Moment Focus** you want (`"startups, practical tips"`), clip count, min/max duration, and AI strictness (**Min Score**).
3. Choose a **9:16 Framing** layout, **Editing Style**, **Color Grade**, zooms, keywords, and optional background music — the **Frame Preview** on the right updates live (toggle **Safe Zones** to verify Shorts/TikTok/Reels margins). Your Studio preferences are remembered across sessions.
4. Press **Make Clips** (`Ctrl+Enter` / `Cmd+Enter`) and follow the 5-stage pipeline.
5. Preview finished clips in the **Clips** inspector, see the AI score breakdown, edit title/description/tags, or expand **Edit Trim, Style & Captions** to nudge start/end, fix caption text, and re-render a single clip.
6. Open the **Transcript** tab to search spoken lines and create additional custom clips from any selected range.
7. Press **Upload Selected** (after connecting YouTube in **Settings**), **YouTube Studio**, or **Open Folder**.

Clips are saved in `Videos\ClipApp\<video title>\`, together with `upload_info.txt` and `clips.json`.

### Layouts

| Layout | Use it for |
|---|---|
| **Full Video** (Blurred or Solid Black fill) | podcasts, interviews, tutorials, any normal horizontal video |
| **Facecam** (Split 1/3 + 2/3) | streams with a facecam in a corner (pick the corner and width/height %) |
| **Center Crop** (Full-bleed 9:16) | talking-head videos, with automatic **Face Tracking** (YuNet + Haar fallback) or manual crop focus |
| **Zoom Focus** (Larger + Blur/Black) | talking-head videos where you want a larger centered frame |

### Editing styles

| Style | Look & feel |
|---|---|
| **Bold Impact** | Uppercase captions, heavy black outline, bright yellow active word & gold hook banner |
| **Neon Pill** | Dark caption pill backdrop, electric cyan active word with per-word pop |
| **Retention Red** | Vivid contrast grade, coral-red hook banner, lime-green active word with per-word pop |
| **Clean Editorial** | Natural mixed-case captions, thin outline, sky-blue highlight & dark slate hook pill |
| **Cinema Warm** | Moody film grade, warm ivory mixed-case captions, amber highlight |
| **Podcast Box** | Clean dark boxed captions with cyan active highlight |

### What the editing does

- Starts and ends on full sentences, with a short lead-in so no word is cut off
- Cuts dead air between sentences (can be turned off)
- Word-by-word captions with the active spoken word highlighted, plus orange emphasis on numbers, power words, and custom keywords
- Optional punch-in zooms, emphasis-word zooms, synthesized whoosh SFX, and background music mixing
- Standalone color grades (`Preset`, `None`, `Vivid`, `Cinema`, `B&W`)
- On-screen hook for the first 3 seconds, optional end call-to-action, and a thin top progress bar placed within Shorts/TikTok/Reels safe zones
- Voice clean-up and loudness levelled to the Shorts standard

### How clips are chosen

For Basic and above, the local AI reads the transcript in overlapping parts by line number (enforced via JSON schema) and scores each moment on **hook**, **payoff**, **standalone**, and **emotion**, weighted with loudness and visual scene cuts. A second AI pass writes the title, hook, description and tags for each clip. If the AI finds little or fails, ClipApp falls back to scoring the transcript by speech patterns and loudness, so you still get clips. **Lite** uses that scoring only.

The AI is strict, so you may get fewer clips than you asked for. That is intended.

## Good to know

- **Direct YouTube upload (optional):** Open **Settings → YouTube Account**, follow the built-in numbered Google Cloud Console guide (using **Desktop app** OAuth credentials and adding your email under **Test users**), connect your channel once, and upload or schedule staggered Shorts right from the **Clips** view.
- **Custom local AI models:** Open **Settings → Local Model Tier → Local AI Model (Ollama)** to switch from **Tier Default** to any model you have pulled locally in Ollama.
- **Hardware-accelerated video encoding:** Automatically uses `h264_nvenc`, `h264_qsv`, or `h264_amf` when available and verified at 1080×1920 (falling back to CPU `libx264` automatically, or you can toggle **Force CPU encoding** in Settings).
- **Local subtitle translation:** Choose **Translate Subtitles** in Studio (`English` via Whisper's built-in translate mode, or `Spanish`, `Hindi`, `French`, `Portuguese` via your local Ollama model with bundled `Noto Sans Devanagari` for Hindi; non-English translations use per-group caption highlights).
- **2-Speaker Split layout (opt-in):** Choose **2-Speaker Split** under **9:16 Framing** to stack side-by-side podcast speakers top/bottom per scene, automatically falling back to Center Crop or Zoom Focus on single-speaker or alternating-camera scenes.
- **Caching:** ClipApp caches downloaded links and transcripts locally (`%LOCALAPPDATA%\ClipApp\cache`) so re-trying different styles is fast, and auto-cleans cached files after your configured retention window (default 7 days).
- **Speed depends on your PC.** Transcribing runs on the CPU and can take about as long as the video itself on a basic laptop. Try a 5 to 10 minute video first.
- **Small AI models make mistakes.** Check clips and titles before publishing.
- **Only use content you own or have permission to use.** Downloading and re-uploading other people's videos can break the platform's rules and copyright law. You are responsible for what you process.

## Troubleshooting

| Problem | What to do |
|---|---|
| Windows or antivirus warns about the app | The `.exe` and installer are currently unsigned, so Windows SmartScreen (*"Windows protected your PC"*) or antivirus scanners may warn on first launch. Click **More info → Run anyway** after verifying the `SHA256` checksum from the release page (`Get-FileHash .\ClipApp-portable.zip -Algorithm SHA256`). |
| Window is blank | Install the [Microsoft Edge WebView2 runtime](https://developer.microsoft.com/microsoft-edge/webview2/). Most PCs already have it. |
| Download fails for a link | The downloader updates itself, so try again. Private, members-only and live videos can fail. |
| Setup stops with an error | Press **Retry**. For Ollama problems, install Ollama from ollama.com, then retry. |
| Clips look wrong with a facecam | Choose the **Facecam** layout and set the corner and width/height % right below it. |
| Something else | Open **Settings → Diagnostics…** (redacted preview before copying) and paste it into an [issue](../../issues), or attach `%LOCALAPPDATA%\ClipApp\logs\app.log`. |

### Removing models, cache, and settings

- **From inside the app:** Open **Settings** (`Ctrl+,` / `Cmd+,`) → **Delete Models & Reset…**. This removes Whisper speech models, downloaded tools, logs, and settings (and optionally ClipApp's Ollama AI models) without touching your exported clips in `Videos\ClipApp`.
- **Manually:** ClipApp stores speech models, downloader cache, logs, and `settings.json` in `%LOCALAPPDATA%\ClipApp`. Ollama stores its AI models in `%USERPROFILE%\.ollama\models`. Deleting those folders removes everything.

## Build from source

```
pip install -r requirements-dev.txt
python -m app --browser            # run in your browser
python -m app                      # run in a window
python -m app --cli <link> --tier lite
pytest -q tests
```

Development needs `ffmpeg` and `yt-dlp` on your PATH. To build the Windows `.exe` and installer locally, run `powershell -ExecutionPolicy Bypass -File build\build.ps1`.

## Copyright

Copyright (c) 2026 Kartik Sandhu.
All Rights Reserved.

This repository and its source code are proprietary.
No permission is granted to copy, modify, distribute,
reproduce, or commercially exploit this software
without prior written permission from the copyright owner.

## Credits and licenses

ClipApp bundles or downloads FFmpeg, yt-dlp, faster-whisper, Whisper models, Ollama and Qwen models, each under its own license. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

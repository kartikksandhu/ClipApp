# ClipApp

**Turn long videos into ready-to-post vertical clips, on your own PC.**
Paste a YouTube or Kick link (or pick a video file) and ClipApp finds the best moments, cuts them to 9:16, adds captions and a hook title, and writes a title, description and tags for each one.

No accounts, no subscription, no cloud. Your videos never leave your computer.

<p align="center">
  <img src="docs/example-clip.png" alt="Example clip made by ClipApp: hook title, highlighted captions, blurred background" width="260"><br>
  <sub>The editing style (demo footage): hook title, word-by-word captions, progress bar, blurred background.</sub>
</p>

> **Status: beta (v0.2).** It works, but it is young. Please report problems in [Issues](../../issues).
> Windows 10/11 (64-bit) only. Looking for the manual Docker + n8n setup that also uploads to YouTube automatically? See [the n8n version](https://github.com/YOUR-USERNAME/YOUR-N8N-REPO).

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

1. Paste a video link, or press **Browse** to pick a file.
2. Optional: describe the moments you want ("startups, practical tips").
3. Choose a **layout** and how many clips, then press **Make clips**.
4. Preview the clips. Each one has **Copy title / description / tags** buttons.
5. Press **Upload on YouTube Studio**, and paste the text in.

Clips are saved in `Videos\ClipApp\<video title>\`, together with `upload_info.txt` containing every title, hook, description and tag.

### Layouts

| Layout | Use it for |
|---|---|
| Full video (blurred background) | podcasts, interviews, tutorials, any normal horizontal video |
| Facecam on top + gameplay | streams with a facecam in a corner (choose the corner and size in *More options*) |
| Center crop | videos where the speaker stays in the middle |

### What the editing does

- Starts and ends on full sentences, with a short lead-in so no word is cut off
- Cuts dead air between sentences (can be turned off)
- Word-by-word captions with the spoken word highlighted
- On-screen hook for the first 3 seconds, optional end text, a thin progress bar
- Voice clean-up and loudness levelled to the Shorts standard

### How clips are chosen

For Basic and above, the local AI reads the transcript in overlapping parts and returns only moments it scores as strong: a hook in the first sentence, understandable without context, and a clear payoff. A second AI pass writes the title, hook, description and tags for each clip. The result is checked in code, snapped to real sentence boundaries and weighted by loudness. If the AI finds little or fails, ClipApp falls back to scoring the transcript by speech patterns and loudness, so you still get clips. **Lite** uses that scoring only.

The AI is strict, so you may get fewer clips than you asked for. That is intended.

## Good to know

- **It does not upload for you (yet).** You upload through YouTube Studio.
- **Speed depends on your PC.** Transcribing runs on the CPU and can take about as long as the video itself on a basic laptop. Try a 5 to 10 minute video first.
- **Small AI models make mistakes.** Check clips and titles before publishing.
- **Only use content you own or have permission to use.** Downloading and re-uploading other people's videos can break the platform's rules and copyright law. You are responsible for what you process.

## Troubleshooting

| Problem | What to do |
|---|---|
| Windows or antivirus warns about the app | The installer is not code-signed, and apps made with PyInstaller are sometimes flagged by mistake. Check the SHA256 hashes on the release page. |
| Window is blank | Install the [Microsoft Edge WebView2 runtime](https://developer.microsoft.com/microsoft-edge/webview2/). Most PCs already have it. |
| Download fails for a link | The downloader updates itself, so try again. Private, members-only and live videos can fail. |
| Setup stops with an error | Press **Retry**. For Ollama problems, install Ollama from ollama.com, then retry. |
| Clips look wrong with a facecam | Choose the *Facecam* layout and set the corner and size in *More options*. |
| Something else | Open an [issue](../../issues) and attach `%LOCALAPPDATA%\ClipApp\logs\errors.log`. |

Your settings and models live in `%LOCALAPPDATA%\ClipApp`. Uninstalling keeps them on purpose. Delete that folder to remove everything.

## Build from source

```
pip install -r requirements-dev.txt
python -m app --browser            # run in your browser
python -m app                      # run in a window
python -m app --cli <link> --tier lite
pytest -q tests
```

Development needs `ffmpeg` and `yt-dlp` on your PATH. To build the Windows installer, see [RELEASING.md](RELEASING.md).

## Credits and licenses

ClipApp is released under the [MIT License](LICENSE). It bundles or downloads FFmpeg, yt-dlp, faster-whisper, Whisper models, Ollama and Qwen models, each under its own license. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

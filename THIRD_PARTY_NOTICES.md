# Third-party software

ClipApp bundles or downloads the following. Check each license before you distribute the installer.

| Component | Use | License |
|---|---|---|
| FFmpeg (gyan.dev "release essentials" build) | video/audio processing | GPL v3 build (includes x264). If you distribute it you must provide the license and a way to get the source: https://ffmpeg.org/legal.html |
| yt-dlp | video downloading | The Unlicense |
| faster-whisper / CTranslate2 | speech-to-text | MIT |
| Whisper models (Systran/faster-whisper-*) | downloaded on first run | MIT |
| Ollama | runs the AI model (downloaded on first run, standard tiers only) | MIT |
| Qwen3.5 models | downloaded through Ollama | Apache 2.0 |
| Montserrat Bold font | subtitles and titles | SIL Open Font License 1.1 (assets/fonts/OFL.txt) |
| FastAPI, Uvicorn, pywebview, requests, NumPy | app runtime | MIT / BSD |

ClipApp downloads videos with yt-dlp. Users are responsible for only processing content they own or have permission to use, and for following the terms of the sites they download from.

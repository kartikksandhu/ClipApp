# ClipApp — Project Guide & Engineering Standards

## Role & Working Agreement
- **Act as a senior software engineer:** Proactively surface better architectures, edge-case protections, performance wins, and UX improvements. You are not boxed in to bare-minimum literal requests—bring creative, practical ideas to the table.
- **Ask before implementing:** Present your diagnosis, proposed approach, creative alternatives, and any trade-offs (new dependencies, UI changes, storage/caching behavior, or packaging impact) and **wait for explicit user approval before editing files, adding packages, or modifying build/release artifacts**, unless the user explicitly tells you to implement right away.
- **Clarify ambiguity instead of guessing:** If a request has multiple reasonable interpretations (for example, "plan only" vs. "implement now", or which optional features to include), ask before acting.

## Zero-Hallucination Policy
- **Verify before stating:** Read the actual file or run the check before citing any file path, symbol name, config key, behavior, or build output.
- **Never fabricate results:** Only report tests, builds, or fixes as verified/passing if you ran them after your final edit and observed the full output. State exact scope and any caveats (mocked tests, skipped checks, platform limits).
- **Separate observation from inference:** If something is inferred rather than directly observed, label it explicitly.

## Project Architecture
ClipApp is a local-first Windows desktop application (`pywebview` + `FastAPI`) that turns long videos into subtitled 9:16 clips using `yt-dlp`, `ffmpeg`, `faster-whisper`, and `Ollama`.

- **App Entry & Server:** `app/main.py` (desktop window + WebView2 bootstrap + startup cleanup), `app/server.py` (FastAPI endpoints, `JobIn`/`BatchIn`/`SettingsIn`/`RerenderIn`/`CustomClipIn` validation), `app/jobs.py` (job queue/state, batch tracking & protected cache paths).
- **Core Pipeline:** `app/pipeline.py` (download, block-streamed transcription, loudness, scene-cut detection, caching, job orchestration, single-clip `rerender_clip`, custom transcript clips `create_custom_clip`, temp work cleanup), `app/picker.py` (LLM line-number + 4-axis JSON schema & heuristic clip selection & sentence snapping), `app/metadata.py` (titles, hooks, descriptions, tags), `app/translate.py` (local Ollama caption-group translation), `app/render.py` (`ffmpeg` layouts, hardware encoder probe/fallback, OpenCV YuNet + Haar face tracking, zooms/SFX/music, ASS subtitles with bundled Montserrat + Noto Sans Devanagari fonts, audio leveling), `app/youtube.py` (YouTube Data API v3 OAuth & scheduled uploads).
- **Models, Hardware & Setup:** `app/hardware.py` (hardware detection & quality tiers), `app/models.py` (Whisper downloads), `app/ollama_mgr.py` (Ollama install/start/`list_models`/single-`num_ctx` JSON chat/unload), `app/setup.py` (first-run setup state), `app/tools.py` (bundled binaries & subprocess streaming), `app/config.py` (`VERSION` single source of truth, `APP_DIR`, `WORK_DIR`, `CACHE_DIR`, `MUSIC_DIR`, `settings.json` including `studio_prefs` and `ollama_model`).
- **Frontend UI:** `app/ui/index.html` (single-file web UI rendered inside `pywebview` or browser). Follow `.agents/skills/apple-design/SKILL.md` for UI/UX changes.
- **Tests & Packaging:** `tests/` (`test_core.py`, `test_pipeline_api.py`), `build/` (`build.ps1`, `clipapp.spec`, `fetch_tools.ps1`, `installer.iss`), `requirements.txt`, `requirements-dev.txt`.

## ClipApp Engineering Guardrails
1. **Desktop-First, Zero-Manual-Config UX:** End users run ClipApp as a standalone Windows app (`ClipApp.exe` / installer / portable zip)—never require users to run PowerShell commands, edit JSON files, or configure Docker/n8n manually.
2. **Lifecycle & Multi-Run Reliability:** Check stateful paths across repeated runs in the same app session (e.g., GPU/CUDA fallback caching, model loading/unloading, process-tree termination on cancel, and stale temp cleanup in `WORK_DIR`).
3. **Data & Deletion Clarity:** Be explicit about what is temporary vs. persisted (`WORK_DIR` vs. `%LOCALAPPDATA%\ClipApp` vs. user clips in `Videos\ClipApp` vs. global `~/.ollama/models`), especially in settings/reset/cache features.
4. **Packaging Awareness:** Any new Python dependency, binary tool, data file, or hidden import must be checked against `requirements.txt` and `build/clipapp.spec` (plus `build/build.ps1` / `installer.iss` if relevant) before shipping.

## Verification Commands
- Run tests: `pytest -q tests`
- Run locally in browser: `python -m app --browser`
- Run desktop window: `python -m app`
- Build Windows `.exe` / portable / installer: `powershell -ExecutionPolicy Bypass -File build\build.ps1`

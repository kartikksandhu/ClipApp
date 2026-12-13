# ClipApp Implementation Checklist

Revised from the original 11-item plan. Work top to bottom. Read `AGENTS.md` and `RULES.md` first, and finish each step (code, tests, README/AGENTS update) before starting the next. Numbers in brackets are the original plan items.

## Changes from the original plan

- **Cloud LLM option removed** [8]. It breaks RULE 1 (local only). If it is ever added, it needs a clear "your transcript is sent to a third party" warning and the key stored in the OS credential store, not `settings.json` (RULE 22).
- **Emoji captions deferred** [9]. libass does not render colour emoji reliably. Revisit later with PNG overlays.
- **Hardware encoding moved to last and made conditional** [5]. Benchmark first.
- **Batch and translation split into separate steps** [11].
- **Transcript-first clipping moved up** [10]. It shares groundwork with re-editing.

## Step 1: Quick wins

- [x] **YouTube OAuth guide in Settings** [1]. Numbered steps with a link to Google Cloud Console. Include the Test users warning (`Error 403: access_denied`) and use **Desktop app** credentials.
- [x] **Show AI score and breakdown** [2]. Save `ai_score`, `hook`, `payoff`, `standalone`, `emotion` per clip in `job.clips` and `clips.json`. Show a score badge on each clip tab and four small pills in the inspector.
- [x] **Remember last Studio preferences** [3]. Add `studio_prefs` to `DEFAULTS` and `SettingsIn`. Save when a job starts and restore in `boot()`. Reset must clear them.
- [x] **One source of truth for the version** [4]. `config.py` is the source, and `build/` reads it into `installer.iss`. Don't edit two files by hand.
- [x] **Faster tool downloads** [4]. Set `$ProgressPreference = 'SilentlyContinue'` at the top of `fetch_tools.ps1`.
- [x] **Safe Zones overlay** [9, part]. Toggle on the Frame Preview showing Shorts, TikTok and Reels title, description and button areas. Check the default hook and subtitle positions sit inside the safe area, and adjust the defaults if they don't.

**Done when:** `pytest -q tests` passes, prefs survive a restart, and Reset clears them.

## Step 2: Source retention, then re-edit and transcript clipping

Build the shared groundwork once, then both features.

- [x] **Groundwork:** store `src_path` and `transcript_cache_path` on `Job` and in `clips.json`. Keep word-level timestamps available after the job finishes.
- [x] **Retention rule:** the cleanup job must not delete the source or transcript of a job the user can still open. If a source is gone, the UI shows why (tooltip: "Source video was cleaned up. Re-download to edit.") instead of failing.
- [x] **Single-clip re-editor** [6]. `POST /api/jobs/{job_id}/clips/{idx}/rerender` with `start`, `end`, `hook`, `style`, `layout`, `color` and optional edited caption words. UI: start/end nudge (-1s/+1s), editable hook, caption-fix textarea, "Re-render clip". Only that `.mp4` changes and the player refreshes.
- [x] **Search & Clip** [10]. `GET /api/jobs/{job_id}/transcript` and a Transcript tab with search, click-to-select start/end, and "Create clip from selection" (`POST .../clips/custom`) that generates metadata and renders into the same folder.

**Done when:** re-rendering one clip leaves the others untouched, a custom clip appears in the list, and both fail gracefully when the source is missing.

## Step 3: Model picker (local only)

- [x] `list_models()` in `ollama_mgr.py` and `GET /api/ollama/models`. Settings shows a dropdown of locally pulled models, with "Tier Default" as the default (RULE 3).
- [x] If Ollama isn't running, show a clear message with next steps (RULE 18).
- [x] Keep one `num_ctx` for every Ollama call (RULE 11).

**Done when:** switching model changes the model used by both the picker and the metadata step.

## Step 4: Better face tracking

- [x] Replace Haar with `cv2.FaceDetectorYN` (YuNet) in `face_expr()`. Bundle `face_detection_yunet_2023mar.onnx` under `assets/models/` and add it to `build/clipapp.spec`.
- [x] **Pin the OpenCV version** to one that supports `FaceDetectorYN`, and test it in the packaged exe, not only in dev.
- [x] Keep Haar as the fallback if YuNet fails to load.
- [ ] Test with side profiles, glasses, low light, and no face at all. *(Low-light & no-face verified in automated tests; real human side-profile/glasses video test still needed.)*

**Done when:** tracking is smoother on side-profile footage than before, and a video with no face still renders.

## Step 5: Hardware encoding (only if it pays off)

- [x] **Benchmark first.** Render the same 45-second clip with `libx264` and each hardware encoder at 1080x1920. Keep going only if the whole render is meaningfully faster, since the blur, overlay and subtitle filters run on the CPU.
- [x] Add `_best_encoder()` with a cached probe at **1080x1920** (not a tiny frame): `h264_nvenc`, then `h264_qsv`, then `h264_amf`, then `libx264`.
- [x] Map quality per encoder (`-cq`, `-global_quality`, `-qp_i`/`-qp_p`) and check that file size and look stay close to the CRF output.
- [x] Fall back to `libx264` if a hardware encode fails at runtime.
- [x] Add a Settings override to force software encoding.
- [x] Mark GPU tests as skippable so the suite runs on any machine.

**Done when:** a benchmark shows the speedup, quality is visually comparable, and the app still renders on a machine with no GPU.

## Step 6: Batch / playlist queue

- [x] `POST /api/jobs/batch` with several URLs or a playlist (`yt-dlp --flat-playlist -J`).
- [x] **Safeguards:** show the video count and ask for confirmation, cap the playlist size (default 10), and default to no upload (RULE 4).
- [x] Jobs run one at a time and each one is cancellable (RULE 19). One failed video must not stop the queue.
- [x] Show queue position and per-video status in the UI.

**Done when:** a 3-video batch completes, a deliberately bad link is skipped with a clear error, and cancel works mid-queue.

## Step 7: Subtitle translation

- [ ] Add `translate_to` (Original plus a short language list) using the **local** model only.
- [ ] Translate caption groups, keeping group timing spans. Word-by-word highlight becomes per-group highlight for translated text, so state this in the UI.
- [ ] **Fonts:** bundle fonts that cover the supported scripts (for example Noto Sans Devanagari for Hindi). Montserrat does not cover them.
- [ ] For translation into English, prefer Whisper's built-in translate mode over the LLM.
- [ ] Warn the user that small models translate non-English languages poorly.

**Done when:** a Hindi or Spanish test clip shows correct glyphs and readable timing, and Original behaves exactly as before.

## Step 8: Two-speaker split layout (opt-in)

- [ ] Add `split2` to `build_layout()` and `JobIn`, **off by default**.
- [ ] Detect two stable left/right face positions **per scene**, not once for the whole video. Podcasts often cut between cameras.
- [ ] Fall back to `zoom` or `center` when only one face is found or detection is unstable.
- [ ] Test with side-by-side footage, alternating cameras, and one-person footage.

**Done when:** `split2` works on side-by-side footage and falls back cleanly on the other two.

## Added items (missing from the original plan)

- [ ] **Unsigned exe warnings:** document the Windows SmartScreen and antivirus prompts in the README, and decide whether to buy a code-signing certificate.
- [ ] **Cancel and crash recovery:** every job is cancellable, and job state survives an app crash or restart (RULE 19).
- [ ] **Copy diagnostics button:** one click copies app version, OS, ffmpeg and Ollama status, and the last log lines, with no secrets.
- [ ] **Clean-machine installer test:** install on a Windows machine without Python, ffmpeg or Docker and run a full job.
- [ ] **Docs:** update `README.md` and `AGENTS.md` in the same commit as each feature (RULE 28).

## Before every commit

- [ ] `pytest -q tests` passes, with real `ffmpeg` renders for anything touching `render.py`.
- [ ] Tested on a short video, with upload set to no.
- [ ] Defaults unchanged unless the step said to change them.
- [ ] No secrets, media, models or build output staged (RULE 25).
- [ ] One short commit subject line (RULE 26).

## Decisions needed from the owner

- Hardware encoding: only worth keeping if the Step 5 benchmark shows a real speedup.
- Code signing: buy a certificate, or ship unsigned with a README warning?
- Translation: which languages to support at launch, since each needs font and quality checks.
- Cloud LLM: stay local only (recommended), or add an opt-in later with the warnings above?

---
trigger: always_on
description: Prevent assumptions, hallucinations, and unverified claims across code, UI, builds, and releases.
---

# Zero Hallucination & Strict Verification

1. **Ground every claim in direct evidence:**
   - Never cite file paths, function/class names, settings keys, UI behavior, or git/release status from memory—read the relevant files or inspect tool output first.
   - Never invent plausible details to fill gaps. When explaining behavior, distinguish clearly between directly observed code and inferred behavior.

2. **Check packaging, runtime, and multi-run behavior:**
   - For ClipApp changes, verify how edits interact with:
     - Repeated pipeline runs within the same session (cached flags, Ollama unload/reload, whisper cleanup, process termination on cancel).
     - File cleanup vs. retention (`WORK_DIR`, `APP_DIR`, `output_dir`, and `Reset` behavior).
     - Windows packaging (`requirements.txt`, `build/clipapp.spec`, `build/build.ps1`, `dist/` vs. `Output/`).
   - Never assume a desktop build or release artifact (`ClipApp.exe`, `ClipApp-portable.zip`, `ClipApp-Setup.exe`) is up to date unless it was actually rebuilt and verified.

3. **Honest reporting:**
   - Only report tests, builds, or checks as passing if you ran them **after your final edit** and observed the full pass/fail counts without hidden failures or skipped critical assertions.
   - If a task is blocked, incomplete, or unverified at runtime (e.g., GUI/WebView2 or external OAuth not tested live), state that explicitly.

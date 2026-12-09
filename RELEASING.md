# Publishing ClipApp (maintainer guide)

## 1. Where should the code live?

**Recommended: a separate repository for the app** (for example `clipapp`), and keep your existing Docker + n8n repository as the "manual setup" version.

| | Separate repo (recommended) | Same repo as the n8n setup |
|---|---|---|
| Landing page | Clean README for people who just want to download an app | One README has to serve two different audiences |
| Releases | `v0.2.0` installers live on their own page | App installers mixed with n8n workflow versions |
| Issues | App bugs and n8n setup questions stay apart | Everything in one list |
| CI | One workflow, one purpose | Needs path filters |
| Effort | Create one new repo | Nothing new |

Link the two repos to each other. At the top of the old repo's README add:

> **Looking for a one-click Windows app instead?** See [ClipApp](https://github.com/YOUR-USERNAME/clipapp). This repository is the manual Docker + n8n version, which can also upload to YouTube automatically.

Also copy the improved `helper/app.py` and `video-to-clips-youtube-v2.json` into the old repo (for example the workflow into a `workflows/` folder), since that version has the same new prompts and editing.

If you prefer one repository anyway, use two top-level folders (`app/` for ClipApp and `docker-n8n/` for the manual setup), move the workflow file in `.github/workflows/build.yml` to build from the `app/` folder, and put a short "which one do I want?" table at the top of the root README.

## 2. Before the first public release

- [ ] **Test on a second PC**, ideally a weaker one with no Python or ffmpeg installed. Run one short video all the way through at the recommended level.
- [ ] Test all three layouts once, and one run with a Lite install.
- [ ] Replace `YOUR-USERNAME` and `YOUR-N8N-REPO` in `README.md` with your real GitHub names.
- [ ] Replace the screenshots in `docs/` with ones from your own PC (the supplied ones come from the app with a simulated PC profile and demo footage).
- [ ] Look at `LICENSE` (MIT is supplied) and change it if you want something else. Not legal advice.
- [ ] Read `THIRD_PARTY_NOTICES.md`. The bundled FFmpeg build is GPL, so the notices and `tools\FFMPEG-LICENSE.txt` must ship with the app (the installer does this) and you should link to where its source can be obtained.
- [ ] Update the version in `app/config.py`, `build/installer.iss` and `CHANGELOG.md`.

## 3. Put it on GitHub

1. Create an empty repository on github.com (name it `clipapp`, no README, no .gitignore, no license, since the project has them).
2. In PowerShell, inside the project folder:
   ```
   git init
   git add .
   git status
   git commit -m "ClipApp 0.2.0"
   git branch -M main
   git remote add origin https://github.com/YOUR-USERNAME/clipapp.git
   git push -u origin main
   ```
3. `git status` should not list `tools\*.exe`, `dist`, `Output` or `.venv`. The `.gitignore` already covers them.

## 4. Build the installer

**Option A: in the cloud (no tools on your PC).**
1. On GitHub open the **Actions** tab, choose **Build Windows installer**, then **Run workflow**.
2. When it finishes, download the `ClipApp-build` artifact. It contains `ClipApp-Setup.exe`, `ClipApp-portable.zip` and `SHA256SUMS.txt`.

**Option B: on your PC.** Install Python 3.11 (tick "Add to PATH") and Inno Setup 6, then:
```
powershell -ExecutionPolicy Bypass -File build\build.ps1
```
The installer is `Output\ClipApp-Setup.exe`. The portable folder is `dist\ClipApp`.

## 5. Publish a release

**Automatic:** push a version tag. The workflow builds everything and creates a **draft pre-release** with the files attached.
```
git tag v0.2.0
git push origin v0.2.0
```
Open **Releases**, review the draft, edit the notes (use the template below) and click **Publish**.

**Manual:** **Releases → Draft a new release**, create the tag `v0.2.0`, upload `ClipApp-Setup.exe`, `ClipApp-portable.zip` and `SHA256SUMS.txt`, tick **Set as a pre-release** for the first versions, and publish.

### Release notes template

```
## ClipApp 0.2.0 (beta)

Windows 10/11, 64-bit. Download ClipApp-Setup.exe and run it, or use ClipApp-portable.zip.

### What's new
(copy from CHANGELOG.md)

### Good to know
- Windows may say "Windows protected your PC" because the app is not code-signed yet. Click More info, then Run anyway.
- The first start downloads the models for your PC (about 80 MB to 7 GB).
- It does not upload to YouTube for you yet.
- Only use videos you own or have permission to use.

### Checksums (SHA256)
(paste SHA256SUMS.txt)
```

## 6. After publishing

- **Scan the files** at virustotal.com. PyInstaller apps often trigger a few false alarms. Mention it in the release notes if so, and report the false positives to the vendors.
- **Turn on Issues** (and Discussions if you like). The bug report template is already included.
- **Pin the release** in the repository sidebar, and add a short description and topics (`youtube-shorts`, `video-clipper`, `whisper`, `ollama`).
- **Keep yt-dlp working.** The app updates its downloader itself, but ship a new release if YouTube changes break the bundled copy.

## 7. Later: removing the warnings

- A **code-signing certificate** removes most SmartScreen warnings, but it costs money. SmartScreen reputation also builds up as more people install a signed app.
- To offer **automatic YouTube upload**, you need your own Google Cloud project that passes Google's OAuth verification and the YouTube API compliance audit, because unverified projects upload videos as private and share one small daily quota. Until then, keep the manual Studio upload.

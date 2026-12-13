"""YouTube Data API v3 OAuth sign-in and resumable scheduled Shorts uploads."""
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

_AUTH_LOCK = threading.Lock()
_AUTH_STATE = {
    "running": False,
    "error": "",
    "channel_title": "",
}
_UPLOAD_LOCK = threading.Lock()
_UPLOADS: dict[str, dict] = {}


def client_file() -> Path:
    return config.APP_DIR / "youtube_client.json"


def token_file() -> Path:
    return config.APP_DIR / "youtube_token.json"


def is_configured() -> bool:
    return client_file().is_file()


def save_client_config(client_id: str = "", client_secret: str = "", raw_json: str = "") -> None:
    """Save Google OAuth client credentials from either raw JSON or client ID/secret fields."""
    config.ensure_dirs()
    if raw_json and raw_json.strip():
        try:
            data = json.loads(raw_json)
        except Exception as exc:
            raise ValueError(f"Invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("Client secrets JSON must be an object.")
        if "installed" in data:
            cfg = data
            sec = cfg.get("installed") or {}
        elif "web" in data:
            raise ValueError(
                "This is a 'Web application' client_secrets.json (like n8n uses). "
                "Google blocks loopback Desktop sign-in on Web clients. "
                "In Google Cloud Console -> Clients/Credentials -> Create OAuth client ID, "
                "choose 'Desktop app' and import that JSON instead."
            )
        elif "client_id" in data and "client_secret" in data:
            sec = data
            cfg = {"installed": data}
        else:
            raise ValueError("JSON must include client_id and client_secret.")
        if not sec.get("client_id") or not sec.get("client_secret"):
            raise ValueError("Client secrets JSON is missing client_id or client_secret.")
    else:
        cid = (client_id or "").strip()
        csec = (client_secret or "").strip()
        if not cid or not csec:
            raise ValueError("Provide both Client ID and Client Secret (or paste/import client_secrets.json).")
        cfg = {
            "installed": {
                "client_id": cid,
                "client_secret": csec,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }
        }
    client_file().write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def get_credentials():
    """Load and refresh saved YouTube OAuth credentials if present."""
    tf = token_file()
    if not tf.is_file():
        return None
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_file(str(tf), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        tf.write_text(creds.to_json(), encoding="utf-8")
    return creds if (creds and creds.valid) else None


def _fetch_channel_title(creds) -> str:
    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        resp = yt.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items") or []
        if items:
            return str(items[0].get("snippet", {}).get("title") or "")
    except Exception:
        pass
    return ""


def status() -> dict:
    configured = is_configured()
    connected = False
    channel = _AUTH_STATE.get("channel_title", "")
    if token_file().is_file():
        try:
            creds = get_credentials()
            connected = bool(creds)
            if connected and not channel:
                channel = _fetch_channel_title(creds)
                _AUTH_STATE["channel_title"] = channel
        except Exception:
            connected = False
    if not connected:
        channel = ""
    with _AUTH_LOCK:
        return {
            "configured": configured,
            "connected": connected,
            "channel_title": channel,
            "auth_running": _AUTH_STATE["running"],
            "auth_error": _AUTH_STATE["error"],
        }


def _validate_desktop_client_file() -> None:
    try:
        data = json.loads(client_file().read_text(encoding="utf-8"))
    except Exception:
        return
    if isinstance(data, dict) and "web" in data and "installed" not in data:
        raise RuntimeError(
            "Saved OAuth credentials are for a 'Web application' client (not a Desktop app). "
            "In Google Cloud Console, create an OAuth client ID of type 'Desktop app' and re-import its JSON."
        )


def start_auth() -> bool:
    """Start the local loopback browser OAuth flow in the background."""
    if not is_configured():
        raise RuntimeError("Add your Google OAuth Client ID & Secret first.")
    _validate_desktop_client_file()
    with _AUTH_LOCK:
        if _AUTH_STATE["running"]:
            return False
        _AUTH_STATE.update(running=True, error="", channel_title="")

    def worker():
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
            flow = InstalledAppFlow.from_client_secrets_file(str(client_file()), SCOPES)
            creds = flow.run_local_server(port=0, open_browser=True, timeout_seconds=180)
            token_file().write_text(creds.to_json(), encoding="utf-8")
            title = _fetch_channel_title(creds)
            with _AUTH_LOCK:
                _AUTH_STATE.update(running=False, error="", channel_title=title)
        except Exception as exc:
            with _AUTH_LOCK:
                _AUTH_STATE.update(running=False, error=str(exc) or exc.__class__.__name__)

    threading.Thread(target=worker, daemon=True).start()
    return True


def disconnect() -> None:
    token_file().unlink(missing_ok=True)
    with _AUTH_LOCK:
        _AUTH_STATE.update(running=False, error="", channel_title="")


def clear_all() -> None:
    disconnect()
    client_file().unlink(missing_ok=True)


def upload_single(yt, file_path: str, title: str, description: str, tags: list[str],
                  privacy: str = "private", publish_at: str | None = None,
                  on_progress=lambda f: None) -> dict:
    """Upload one video file to YouTube with optional scheduled publishAt."""
    from googleapiclient.http import MediaFileUpload

    clean_privacy = privacy if privacy in ("private", "unlisted", "public") else "private"
    status_body: dict = {"privacyStatus": "private" if publish_at else clean_privacy}
    if publish_at:
        status_body["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": (title or "Highlight")[:100],
            "description": (description or "")[:5000],
            "tags": [t.strip() for t in tags if t and t.strip()][:30],
            "categoryId": "22",
        },
        "status": status_body,
    }
    media = MediaFileUpload(str(file_path), chunksize=4 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        st, resp = req.next_chunk()
        if st:
            on_progress(float(st.progress()))
    on_progress(1.0)
    vid = (resp or {}).get("id", "")
    return {"video_id": vid, "url": f"https://youtu.be/{vid}" if vid else "", "publish_at": publish_at or ""}


def start_upload(job, items: list[dict], first_publish_in_hours: float = 0.0,
                 schedule_gap_hours: float = 0.0) -> dict:
    """Start uploading selected clips for a finished job in the background."""
    creds = get_credentials()
    if not creds:
        raise RuntimeError("Connect your YouTube account in Settings first.")
    if not items:
        raise ValueError("Select at least one clip to upload.")

    uid = uuid.uuid4().hex[:10]
    task = {
        "id": uid,
        "job_id": job.id,
        "status": "running",
        "progress": 0.0,
        "message": f"Preparing to upload {len(items)} clip(s)...",
        "results": [],
        "error": "",
    }
    with _UPLOAD_LOCK:
        _UPLOADS[uid] = task

    use_schedule = schedule_gap_hours > 0 or first_publish_in_hours > 0
    base_utc = datetime.now(timezone.utc)

    def worker():
        try:
            from googleapiclient.discovery import build
            yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
            total = len(items)
            results = []
            for k, item in enumerate(items):
                idx = int(item["index"])
                clip = job.clips[idx]
                path = clip["path"]
                if not Path(path).is_file():
                    raise RuntimeError(f"Clip file not found: {path}")

                pub_at = None
                if use_schedule:
                    dt = base_utc + timedelta(hours=max(0.0, first_publish_in_hours) + k * max(0.0, schedule_gap_hours))
                    pub_at = dt.strftime("%Y-%m-%dT%H:%M:%SZ")

                title = (item.get("title") or clip.get("title") or f"Clip {idx + 1}").strip()
                desc = (item.get("description") or clip.get("description") or "").strip()
                raw_tags = item.get("tags") if item.get("tags") is not None else clip.get("tags", "")
                if isinstance(raw_tags, list):
                    tags = [str(t).strip() for t in raw_tags if str(t).strip()]
                else:
                    tags = [t.strip() for t in str(raw_tags).split(",") if t.strip()]
                privacy = str(item.get("privacy") or "private")

                with _UPLOAD_LOCK:
                    task["message"] = f"Uploading clip {k + 1} of {total}: {title[:40]}..."

                def on_prog(frac, k=k):
                    with _UPLOAD_LOCK:
                        task["progress"] = round((k + frac) / total, 4)

                res = upload_single(yt, path, title, desc, tags, privacy, pub_at, on_progress=on_prog)
                clip["youtube_id"] = res["video_id"]
                clip["youtube_url"] = res["url"]
                if pub_at:
                    clip["publish_at"] = pub_at
                results.append({"index": idx, "title": title, **res})
                with _UPLOAD_LOCK:
                    task["results"] = list(results)

            if job.folder:
                cf = Path(job.folder) / "clips.json"
                if cf.is_file():
                    cf.write_text(json.dumps(job.clips, indent=2), encoding="utf-8")

            with _UPLOAD_LOCK:
                task["status"] = "done"
                task["progress"] = 1.0
                task["message"] = f"Uploaded {len(results)} clip(s) to YouTube."
        except Exception as exc:
            with _UPLOAD_LOCK:
                task["status"] = "error"
                task["error"] = str(exc) or exc.__class__.__name__
                task["message"] = "YouTube upload failed"

    threading.Thread(target=worker, daemon=True).start()
    return dict(task)


def get_upload(upload_id: str) -> dict | None:
    with _UPLOAD_LOCK:
        t = _UPLOADS.get(upload_id)
        return dict(t) if t else None
